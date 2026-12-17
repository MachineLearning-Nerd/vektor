//! Resolve reported Python locations against current files, not historical index rows.
mod calls;

use std::{
    collections::{BTreeSet, HashMap, HashSet},
    fs::File,
    io::Read,
    path::{Path, PathBuf},
    sync::LazyLock,
};

use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use super::{assembler::allows_context_path, budget::TokenCounter};
use crate::{
    chunker::{Language, parse_ast},
    config::Config,
    discovery::{discover_files, relative},
    secrets::SecretDetector,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Request {
    path: PathBuf,
    error_text: String,
    scope: Option<String>,
    token_budget: Option<usize>,
    max_files: Option<usize>,
    include_docs: Option<bool>,
    #[serde(default)]
    resolve_calls: bool,
}

#[derive(Debug, PartialEq, Eq, Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum Source {
    ReportedFrame,
    FailedTest,
    CommandTarget,
    InferredImport,
    InferredFixture,
    PytestConfig,
    TestDocumentation,
    CallSite,
    CallImport,
    CallReexport,
    CallDeclaration,
}

#[derive(Serialize)]
struct Evidence {
    file: String,
    source: Source,
    anchor_line: usize,
    lines: String,
    content: String,
}

type Gaps = BTreeSet<&'static str>;
type Response = Result<Value, &'static str>;

impl Request {
    pub(crate) fn explain(
        path: PathBuf,
        error_text: String,
        token_budget: Option<usize>,
        scope: Option<String>,
        max_files: Option<usize>,
    ) -> Self {
        Self {
            path,
            error_text,
            token_budget,
            scope,
            max_files,
            include_docs: None,
            resolve_calls: true,
        }
    }

    pub(crate) fn assemble(&self, config: &Config) -> Response {
        let budget = self.token_budget.unwrap_or(8000);
        let max_files = self.max_files.unwrap_or(10);
        if !(1..=32000).contains(&budget) || !(1..=16).contains(&max_files) {
            return Err("token_budget must be 1..32000 and max_files 1..16");
        }
        if self.error_text.len() > 65536 || self.error_text.trim().is_empty() {
            return Err("expected nonempty error_text up to 65536 bytes");
        }
        if self.scope.as_deref().is_some_and(|s| !relative(s)) {
            return Err("scope must be a workspace-relative file or directory");
        }
        if self.path.as_os_str().len() > 4096 {
            return Err("project path too long");
        }
        let root = self
            .path
            .canonicalize()
            .ok()
            .filter(|p| p.is_dir())
            .ok_or("path must be a project directory")?;
        let detector = SecretDetector::new();
        let mut gaps = Gaps::new();
        let refs = parse(&self.error_text, &mut gaps, self.resolve_calls);
        let mut files = HashMap::new();
        let mut anchors = Vec::new();
        if !refs.is_empty() {
            let discovered =
                discover_files(&root, config).map_err(|_| "file discovery incomplete")?;
            let read = |file: &str| -> Option<String> {
                if !relative(file)
                    || !allows_context_path(
                        file,
                        self.include_docs.unwrap_or(true),
                        self.scope.as_deref(),
                    )
                    || detector.should_skip_file(file)
                    || detector.contains_secret(file)
                {
                    return None;
                }
                let path = root.join(file);
                if discovered.binary_search(&path).is_err() || path.canonicalize().ok()? != path {
                    return None;
                }
                let limit = config.index.max_file_size_kb.min(512) * 1024;
                let mut text = String::new();
                File::open(path)
                    .ok()?
                    .take(limit + 1)
                    .read_to_string(&mut text)
                    .ok()?;
                (text.len() as u64 <= limit
                    && !text.contains('\0')
                    && !detector.contains_secret(&text))
                .then_some(text)
            };
            let mut inferred = Vec::new();
            let mut mismatched = HashSet::new();
            for reference in &refs {
                let file = reference.file;
                if mismatched.contains(file) {
                    continue;
                }
                if !files.contains_key(file) {
                    let Some(text) = read(file) else {
                        gaps.insert("reference_unavailable");
                        continue;
                    };
                    files.insert(file.to_owned(), text);
                }
                let text = &files[file];
                let line = match reference.target {
                    Target::Line(line, expected) => {
                        let Some(current) = text.lines().nth(line - 1) else {
                            gaps.insert("line_out_of_range");
                            continue;
                        };
                        if expected.is_some_and(|s| s != current.trim()) {
                            mismatched.insert(file);
                            gaps.insert("reported_source_mismatch");
                            continue;
                        }
                        line
                    }
                    Target::Test(name) => {
                        let Some(line) = test_line(text, file, name, &mut inferred) else {
                            gaps.insert("test_not_resolved");
                            continue;
                        };
                        line
                    }
                };
                anchors.push((file.to_owned(), line, reference.source));
            }
            anchors.retain(|(file, _, _)| !mismatched.contains(file.as_str()));
            if inferred.len() > 16 {
                gaps.insert("related_limit");
            }
            for (file, target, source) in inferred.into_iter().take(16) {
                if mismatched.contains(file.as_str()) {
                    continue;
                }
                if !files.contains_key(&file) {
                    let Some(text) = read(&file) else { continue };
                    files.insert(file.clone(), text);
                }
                let text = &files[&file];
                let line = match source {
                    Source::TestDocumentation => text
                        .lines()
                        .position(|s| {
                            s.trim().starts_with("pytest ")
                                && s.split_whitespace().any(|t| t == target)
                        })
                        .map(|i| i + 1),
                    Source::PytestConfig => {
                        text.lines().position(|s| s.trim() == target).map(|i| i + 1)
                    }
                    _ => definition(text, &target, source == Source::InferredFixture),
                };
                if let Some(line) = line {
                    anchors.push((file, line, source));
                }
            }
        }
        let route = self
            .resolve_calls
            .then(|| calls::resolve(self, &root, config, &refs, &files, &gaps));
        pack(&files, anchors, budget, max_files, gaps, route)
    }
}

#[derive(PartialEq)]
struct Reference<'a> {
    file: &'a str,
    target: Target<'a>,
    caller: Option<&'a str>,
    source: Source,
}

#[derive(PartialEq)]
enum Target<'a> {
    Line(usize, Option<&'a str>),
    Test(&'a str),
}

fn parse<'a>(text: &'a str, gaps: &mut Gaps, with_caller: bool) -> Vec<Reference<'a>> {
    static FRAME: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
        r#"^(?:File "([^"]+\.py)", line ([0-9]+)(?:, in .*)?|([A-Za-z0-9_./-]+\.py):([0-9]+)(?::.*)?)$"#
    ).unwrap()
    });
    static TEST: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
        r"^(?:(FAILED|ERROR) |(?:python(?:3)? -m )?pytest (?:-(?:q|x|v|vv) )*)([a-zA-Z0-9_./-]+\.py)::([a-zA-Z_]\w*(?:::[a-zA-Z_]\w*)?)(?:\[[^]]*\])?(?: - .*)?$"
    ).unwrap()
    });
    let mut refs = Vec::new();
    let mut lines = text.lines().peekable();
    while let Some(raw) = lines.next() {
        let s = raw.trim();
        let r = if let Some(m) = FRAME.captures(s) {
            let traceback = m.get(1).is_some();
            let idx = if traceback { 1 } else { 3 };
            let Ok(line) = m[idx + 1].parse::<usize>() else {
                gaps.insert("invalid_line");
                continue;
            };
            if line == 0 {
                gaps.insert("invalid_line");
                continue;
            }
            let expected = lines
                .peek()
                .filter(|_| traceback || s.contains(": in "))
                .and_then(|l| {
                    if with_caller && let Some(witness) = l.trim_start().strip_prefix('>') {
                        return Some(witness.trim());
                    }
                    l.starts_with("    ").then(|| l.trim())
                })
                .filter(|l| !l.is_empty() && !l.starts_with(['^', '~']) && !l.starts_with("E "));
            Reference {
                file: m.get(idx).unwrap().as_str(),
                target: Target::Line(line, expected),
                caller: if with_caller {
                    m.get(idx + 1).and_then(|n| {
                        s[n.end()..].strip_prefix(if traceback { ", in " } else { ": in " })
                    })
                } else {
                    None
                },
                source: Source::ReportedFrame,
            }
        } else if let Some(m) = TEST.captures(s) {
            Reference {
                file: m.get(2).unwrap().as_str(),
                target: Target::Test(m.get(3).unwrap().as_str()),
                caller: None,
                source: if m.get(1).is_some() {
                    Source::FailedTest
                } else {
                    Source::CommandTarget
                },
            }
        } else {
            continue;
        };
        if !refs.contains(&r) {
            if refs.len() >= 16 {
                gaps.insert("reference_limit");
                break;
            }
            refs.push(r);
        }
    }
    refs.sort_by_key(|r| r.source as u8);
    if refs.is_empty() {
        gaps.insert("no_supported_reference");
    }
    refs
}

type Candidate = (String, String, Source);

fn named<'a>(
    parent: tree_sitter::Node<'a>,
    text: &str,
    kind: &str,
    name: &str,
) -> Option<tree_sitter::Node<'a>> {
    let mut cursor = parent.walk();
    let mut matches = parent.named_children(&mut cursor).filter_map(|node| {
        let def = if node.kind() == "decorated_definition" {
            node.child_by_field_name("definition")?
        } else {
            node
        };
        (def.kind() == kind && &text[def.child_by_field_name("name")?.byte_range()] == name)
            .then_some(def)
    });
    let first = matches.next()?;
    matches.next().is_none().then_some(first)
}

fn definition(text: &str, name: &str, fixture: bool) -> Option<usize> {
    let tree = parse_ast(text, Language::Python).ok()?;
    let def = named(tree.root_node(), text, "function_definition", name)?;
    if fixture {
        let parent = def.parent()?;
        if parent.kind() != "decorated_definition"
            || !text[parent.start_byte()..def.start_byte()]
                .lines()
                .any(|s| {
                    matches!(
                        s.trim(),
                        "@pytest.fixture" | "@pytest.fixture()" | "@fixture" | "@fixture()"
                    )
                })
        {
            return None;
        }
    }
    Some(def.start_position().row + 1)
}

fn called_names<'a>(body: tree_sitter::Node<'_>, text: &'a str) -> HashSet<&'a str> {
    let mut names = HashSet::new();
    let mut cursor = body.walk();
    loop {
        let node = cursor.node();
        if node.kind() == "call"
            && let Some(function) = node.child_by_field_name("function")
            && function.kind() == "identifier"
        {
            names.insert(&text[function.byte_range()]);
        }
        if cursor.goto_first_child() {
            continue;
        }
        while !cursor.goto_next_sibling() {
            if !cursor.goto_parent() {
                return names;
            }
        }
    }
}

fn test_line(text: &str, file: &str, name: &str, related: &mut Vec<Candidate>) -> Option<usize> {
    static FROM: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^from ([A-Za-z_][\w.]*) import ([a-zA-Z_]\w*)$").unwrap());
    let tree = parse_ast(text, Language::Python).ok()?;
    let root = tree.root_node();
    let (parent, symbol) = if let Some((class, symbol)) = name.split_once("::") {
        (
            named(root, text, "class_definition", class)?.child_by_field_name("body")?,
            symbol,
        )
    } else {
        (root, name)
    };
    let def = named(parent, text, "function_definition", symbol)?;
    if def.has_error() {
        return None;
    }
    let calls = called_names(def.child_by_field_name("body")?, text);
    for node in root
        .named_children(&mut root.walk())
        .filter(|n| n.kind() == "import_from_statement")
        .take(16)
    {
        if let Some(m) = FROM.captures(&text[node.byte_range()])
            && calls.contains(&m[2])
        {
            related.push((
                format!("{}.py", m[1].replace('.', "/")),
                m[2].to_owned(),
                Source::InferredImport,
            ));
        }
    }
    let args = def.child_by_field_name("parameters")?;
    let conftest = Path::new(file).with_file_name("conftest.py");
    for arg in args
        .named_children(&mut args.walk())
        .filter(|n| n.kind() == "identifier")
        .take(8)
    {
        let name = &text[arg.byte_range()];
        if name != "self" {
            related.push((
                conftest.to_str()?.to_owned(),
                name.to_owned(),
                Source::InferredFixture,
            ));
        }
    }
    related.push(("pytest.ini".into(), "[pytest]".into(), Source::PytestConfig));
    related.push((
        "README.md".into(),
        format!("{file}::{name}"),
        Source::TestDocumentation,
    ));
    Some(def.start_position().row + 1)
}

fn tokens(context: &[Evidence]) -> Result<usize, &'static str> {
    let rendered = context
        .iter()
        .map(|e| format!("{}:{}\n{}", e.file, e.lines, e.content))
        .collect::<Vec<_>>()
        .join("\n\n");
    TokenCounter::count_exact(&rendered).map_err(|_| "token counter unavailable")
}

fn pack(
    files: &HashMap<String, String>,
    anchors: Vec<(String, usize, Source)>,
    budget: usize,
    max_files: usize,
    mut gaps: Gaps,
    route: Option<calls::Route>,
) -> Response {
    let mut context = Vec::new();
    let mut selected = HashSet::new();
    let mut seen = HashSet::new();
    let mut test_included = false;
    for (file, line, source) in anchors {
        if matches!(
            source,
            Source::InferredImport
                | Source::InferredFixture
                | Source::PytestConfig
                | Source::TestDocumentation
        ) && !test_included
        {
            continue;
        }
        if !seen.insert((file.clone(), line)) {
            continue;
        }
        if selected.len() == max_files && !selected.contains(&file) {
            gaps.insert("file_limit");
            continue;
        }
        let content = files[&file].lines().nth(line - 1).unwrap();
        if content.len() > 4096 || content.trim().is_empty() {
            gaps.insert("unusable_anchor");
            continue;
        }
        context.push(Evidence {
            file: file.clone(),
            source,
            anchor_line: line,
            lines: format!("{line}-{line}"),
            content: content.to_owned(),
        });
        if tokens(&context)? > budget {
            context.pop();
            gaps.insert("token_limit");
        } else {
            test_included |= matches!(source, Source::FailedTest | Source::CommandTarget);
            selected.insert(file);
        }
    }
    // Keep all affordable anchors before widening any one snippet.
    for i in 0..context.len() {
        let item = &context[i];
        let anchor = item.anchor_line;
        let start = anchor.saturating_sub(2).max(1);
        let lines: Vec<_> = files[&item.file]
            .lines()
            .skip(start - 1)
            .take(anchor + 3 - start)
            .collect();
        let end = start + lines.len() - 1;
        if lines.iter().any(|s| s.len() > 4096)
            || context.iter().enumerate().any(|(j, x)| {
                j != i && x.file == item.file && (start..=end).contains(&x.anchor_line)
            })
        {
            continue;
        }
        let old = std::mem::replace(&mut context[i].content, lines.join("\n"));
        context[i].lines = format!("{start}-{end}");
        if tokens(&context)? > budget {
            context[i].content = old;
            context[i].lines = format!("{anchor}-{anchor}");
        }
    }
    let mut metadata = json!({
        "source":"current_workspace", "revision_verified":false,
        "token_budget":budget,"tokens_used":tokens(&context)?, "files_included":selected.len(),
        "missing_context_warnings":gaps
    });
    if let Some(route) = route {
        let status =
            route.and_then(|r| calls::append(r, &mut context, &mut metadata, max_files, budget));
        metadata["call_resolution"] = json!(status.err().unwrap_or("linked"));
    }
    Ok(json!({"context":context, "metadata":metadata}))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs::write;

    fn request(root: &Path, text: &str) -> Request {
        Request {
            path: root.into(),
            error_text: text.into(),
            scope: None,
            token_budget: None,
            max_files: None,
            include_docs: None,
            resolve_calls: false,
        }
    }

    #[test]
    fn failed_node_resolves_exact_method_and_only_direct_links() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        write(root.join("test_pay.py"),"from pay import charge\nfrom fake import unused\nclass Wrong:\n    def test_due(self): pass\nclass Billing:\n    def test_due(self, clock):\n        assert charge(clock) # unused()\n").unwrap();
        write(root.join("pay.py"), "def charge(now): return 7\n").unwrap();
        write(root.join("fake.py"), "def unused(): pass\n").unwrap();
        write(
            root.join("conftest.py"),
            "@pytest.fixture\ndef clock(): return 123\n",
        )
        .unwrap();
        write(root.join("pytest.ini"), "[pytest]\naddopts = -q\n").unwrap();
        write(
            root.join("README.md"),
            "pytest -q test_pay.py::Billing::test_due\n",
        )
        .unwrap();
        let mut req = request(
            root,
            "FAILED test_pay.py::Billing::test_due[private-value] - assert 7",
        );
        let cfg = Config::default();
        let r = req.assemble(&cfg).unwrap();
        assert_eq!(r["context"][0]["anchor_line"], 6);
        let sources = r["context"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x["source"].as_str().unwrap())
            .collect::<Vec<_>>();
        assert_eq!(
            sources,
            [
                "failed_test",
                "inferred_import",
                "inferred_fixture",
                "pytest_config",
                "test_documentation"
            ]
        );
        assert!(!r.to_string().contains("private-value"));
        req.include_docs = Some(false);
        assert_eq!(
            req.assemble(&cfg).unwrap()["context"]
                .as_array()
                .unwrap()
                .len(),
            4
        );
        req.max_files = Some(1);
        req.error_text = "python -m pytest -q test_pay.py::Billing::test_due".into();
        let r = req.assemble(&cfg).unwrap();
        assert_eq!(r["context"][0]["source"], "command_target");
        assert_eq!(r["context"].as_array().unwrap().len(), 1);
        req.error_text = "FAILED test_pay.py::Unknown::test_due".into();
        assert_eq!(req.assemble(&cfg).unwrap()["context"], json!([]));
    }

    #[test]
    fn count_final_citations_and_separators_not_unicode_bytes() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        write(root.join("a.py"), "x = 'ગુજરાતી'\r\n").unwrap();
        write(root.join("b.py"), "y = 'α'\n").unwrap();
        let mut req = request(root, "a.py:1\nb.py:1\na.py:1");
        let rendered = "a.py:1-1\nx = 'ગુજરાતી'\n\nb.py:1-1\ny = 'α'";
        let count = tiktoken_rs::cl100k_base()
            .unwrap()
            .encode_ordinary(rendered)
            .len();
        req.token_budget = Some(count);
        let r = req.assemble(&Config::default()).unwrap();
        assert_eq!(r["context"].as_array().unwrap().len(), 2);
        assert_eq!(r["metadata"]["tokens_used"], count);
        req.token_budget = Some(count - 1);
        assert_eq!(
            req.assemble(&Config::default()).unwrap()["context"]
                .as_array()
                .unwrap()
                .len(),
            1
        );
        req.token_budget = Some(1);
        assert_eq!(
            req.assemble(&Config::default()).unwrap()["context"],
            json!([])
        );
    }

    #[test]
    fn reject_unavailable_stale_and_out_of_scope_references() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        write(root.join("a.py"), "return True\n").unwrap();
        write(root.join("b.py"), "x=1\n").unwrap();
        write(root.join(".gitignore"), "b.py\n").unwrap();
        write(root.join(".env.py"), "x=2\n").unwrap();
        write(root.join("c.py"), "x=3\n# -----BEGIN PRIVATE KEY-----\n").unwrap();
        let cfg = Config::default();
        for frame in ["File \"a.py\", line 1, in f", "a.py:1: in f"] {
            let req = request(root, &format!("{frame}\n    return False\na.py:1"));
            let r = req.assemble(&cfg).unwrap();
            assert_eq!(r["context"], json!([]));
            assert!(
                r["metadata"]
                    .to_string()
                    .contains("reported_source_mismatch")
            );
        }
        for text in [
            "x/a.py:1",
            "b.py:1",
            "a.py:2",
            "a.py:0",
            "c.py:1",
            ".env.py:1",
            "/a.py:1",
            "../a.py:1",
            "a.py:18446744073709551616",
            "pytest; touch BAD",
        ] {
            assert_eq!(
                request(root, text).assemble(&cfg).unwrap()["context"],
                json!([]),
                "{text}"
            );
        }
        let mut req = request(root, "a.py:1");
        req.scope = Some("a".into());
        assert_eq!(req.assemble(&cfg).unwrap()["context"], json!([]));
        req.scope = Some("../a.py".into());
        assert!(req.assemble(&cfg).is_err());
        assert!(
            request(&root.join("a.py"), "a.py:1")
                .assemble(&cfg)
                .is_err()
        );
        assert!(request(root, &"a".repeat(65537)).assemble(&cfg).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn ignores_symlinks_even_when_the_target_is_eligible() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        write(root.join("a.py"), "x=0\n").unwrap();
        std::os::unix::fs::symlink(root.join("a.py"), root.join("link.py")).unwrap();
        let r = request(root, "link.py:1")
            .assemble(&Config::default())
            .unwrap();
        assert_eq!(r["context"], json!([]));
    }
}
