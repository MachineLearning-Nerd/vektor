//! Exact lexical definitions in one current Python file, independent of the search index.
use std::{
    fs::{File, Metadata},
    io::Read,
    path::{Path, PathBuf},
    sync::LazyLock,
};

use crate::state::hash_content;
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use tree_sitter::Node;

use super::{budget::TokenCounter, rendered};
use crate::{
    chunker::{Language, parse_ast},
    config::Config,
    discovery::{eligible_file, relative},
    secrets::SecretDetector,
};

const CHOICE_LIMIT: usize = 16;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Request {
    path: PathBuf,
    file: String,
    symbol: String,
    token_budget: Option<usize>,
    handle: Option<String>,
}

#[derive(Serialize)]
struct Choice<'a> {
    file: &'a str,
    qualified_name: String,
    kind: &'static str,
    lines: String,
    handle: String,
    #[serde(skip)]
    start: usize,
    #[serde(skip)]
    end: usize,
}

impl Request {
    pub(crate) fn resolve(&self, config: &Config) -> Result<Value, &'static str> {
        static NAME: LazyLock<Regex> = LazyLock::new(|| {
            Regex::new(r"^[\p{XID_Start}_]\p{XID_Continue}*(\.[\p{XID_Start}_]\p{XID_Continue}*)*$")
                .unwrap()
        });
        let budget = self.token_budget.unwrap_or(2000);
        if !(1..=32000).contains(&budget) {
            return Err("token_budget must be 1..32000");
        }
        if !self.path.is_absolute()
            || self.path.as_os_str().len() > 4096
            || !relative(&self.file)
            || !self.file.ends_with(".py")
        {
            return Err("expected absolute project path and relative .py file");
        }
        if self.symbol.len() > 256 || !NAME.is_match(&self.symbol) {
            return Err("expected a Python name or dotted name up to 256 bytes");
        }
        if self.handle.as_ref().is_some_and(|h| {
            h.len() != 64
                || !h
                    .bytes()
                    .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
        }) {
            return Err("expected a lowercase 64-digit hexadecimal handle");
        }
        let mut out = json!({
            "status":"unavailable", "context":[], "choices":[],
            "metadata":{"total_tokens":0,"tokenizer":rendered::TOKENIZER,"format":rendered::FORMAT}
        });
        let Some(root) = self.path.canonicalize().ok().filter(|p| p.is_dir()) else {
            return Ok(out);
        };
        let Some(text) = read_source(&root, &self.file, config) else {
            return Ok(out);
        };
        let Some(mut choices) = self.definitions(&root, &text) else {
            return Ok(out);
        };
        if let Some(handle) = &self.handle {
            choices.retain(|candidate| candidate.handle == *handle);
        }
        if choices.is_empty() {
            out["status"] = if self.handle.is_some() {
                json!("stale")
            } else {
                json!("not_found")
            };
            return Ok(out);
        }
        if choices.len() > 1 {
            out["status"] = json!("ambiguous");
            out["metadata"]["truncated"] = json!(choices.len() > CHOICE_LIMIT);
            choices.truncate(CHOICE_LIMIT);
        } else {
            let choice = &choices[0];
            let lines: Vec<_> = text
                .lines()
                .skip(choice.start - 1)
                .take(choice.end - choice.start + 1)
                .collect();
            if lines.len() != choice.end - choice.start + 1 || lines.iter().any(|s| s.len() > 4096)
            {
                return Ok(out);
            }
            let content = lines.join("\n");
            let packet = format!("{}:{}\n{content}", self.file, choice.lines);
            let count = TokenCounter::count_exact(&packet).map_err(|_| "tokenizer unavailable")?;
            if count > budget {
                out["status"] = json!("over_budget");
                out["metadata"]["required_tokens"] = json!(count);
            } else {
                out["status"] = json!("resolved");
                out["context"] =
                    json!([{"file":self.file, "lines":choice.lines, "content":content}]);
                out["metadata"]["total_tokens"] = json!(count);
            }
        }
        out["choices"] = json!(choices);
        Ok(out)
    }

    fn definitions<'a>(&'a self, root: &Path, text: &str) -> Option<Vec<Choice<'a>>> {
        let tree = parse_ast(text, Language::Python).ok()?;
        let node = tree.root_node();
        if node.has_error() {
            return None;
        }
        let snapshot = format!("{}\0{}\0{}", root.to_str()?, self.file, hash_content(text));
        let mut choices = Vec::new();
        let mut cursor = node.walk();
        let mut owners = Vec::new();
        let mut depth = 0;
        loop {
            let node = cursor.node();
            if let Some(kind) = declaration_kind(node) {
                let name = &text[node.child_by_field_name("name")?.byte_range()];
                let body = node.child_by_field_name("body")?;
                if body.start_byte() == body.end_byte() || owners.len() >= 32 {
                    return None;
                }
                owners.push(name);
                if self.symbol.rsplit('.').next()? == name {
                    let qualified_name = owners.join(".");
                    if !self.symbol.contains('.') || self.symbol == qualified_name {
                        if qualified_name.len() > 256 {
                            return None;
                        }
                        let (start, end) = declaration_range(node)?;
                        let lines = format!("{start}-{end}");
                        let handle =
                            hash_content(&format!("{snapshot}\0{qualified_name}\0{kind}\0{lines}"));
                        choices.push(Choice {
                            file: &self.file,
                            qualified_name,
                            kind,
                            lines,
                            handle,
                            start,
                            end,
                        });
                        if choices.len() > CHOICE_LIMIT {
                            break;
                        }
                    }
                }
            }
            if cursor.goto_first_child() {
                depth += 1;
                if depth > 512 {
                    return None;
                }
                continue;
            }
            loop {
                if declaration_kind(cursor.node()).is_some() {
                    owners.pop();
                }
                if cursor.goto_next_sibling() {
                    break;
                }
                if !cursor.goto_parent() {
                    return Some(choices);
                }
                depth -= 1;
            }
        }
        Some(choices)
    }
}

fn declaration_kind(node: Node<'_>) -> Option<&'static str> {
    match node.kind() {
        "class_definition" => Some("class"),
        "function_definition" => Some("function"),
        _ => None,
    }
}

pub(super) fn declaration_range(node: Node<'_>) -> Option<(usize, usize)> {
    let span = node
        .parent()
        .filter(|p| p.kind() == "decorated_definition")
        .unwrap_or(node);
    Some((span.start_position().row + 1, end_line(node)?))
}

// A trailing standalone comment can be inside a Tree-sitter block but is not a statement.
fn end_line(mut node: Node<'_>) -> Option<usize> {
    while node.child_count() > 0 {
        let mut child = node.child(node.child_count() as u32 - 1)?;
        while child.kind() == "comment" {
            child = child.prev_sibling()?;
        }
        node = child;
    }
    Some(node.end_position().row + 1)
}

fn same_version(a: &Metadata, b: &Metadata) -> bool {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if a.dev() != b.dev() || a.ino() != b.ino() {
            return false;
        }
    }
    a.is_file()
        && b.is_file()
        && a.len() == b.len()
        && a.modified().is_ok_and(|m| b.modified().ok() == Some(m))
}

pub(super) fn read_source(root: &Path, file: &str, config: &Config) -> Option<String> {
    let detector = SecretDetector::new();
    let path = root.join(file);
    if detector.should_skip_file(file)
        || detector.contains_secret(file)
        || !eligible_file(root, &path)
        || path.canonicalize().ok()? != path
    {
        return None;
    }
    let limit = config.index.max_file_size_kb.min(512) * 1024;
    let before = path.symlink_metadata().ok()?;
    if !before.is_file() || before.len() > limit {
        return None;
    }
    let source = File::open(&path).ok()?;
    if !same_version(&before, &source.metadata().ok()?) {
        return None;
    }
    let mut text = String::new();
    source.take(limit + 1).read_to_string(&mut text).ok()?;
    if text.len() as u64 != before.len()
        || !same_version(&before, &path.symlink_metadata().ok()?)
        || path.canonicalize().ok()? != path
        || text.contains('\0')
        || detector.contains_secret(&text)
    {
        return None;
    }
    Some(text)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    fn fixture(source: &str, name: &str) -> (tempfile::TempDir, Request) {
        let dir = tempfile::tempdir().unwrap();
        fs::write(dir.path().join("shop.py"), source).unwrap();
        let req = Request {
            path: dir.path().to_owned(),
            file: "shop.py".into(),
            symbol: name.into(),
            token_budget: None,
            handle: None,
        };
        (dir, req)
    }

    fn run(req: &Request) -> Value {
        req.resolve(&Config::default()).unwrap()
    }

    #[test]
    fn identical_methods_are_distinct_and_a_choice_is_not_authority_to_read_another_file() {
        let text = "class Order:\n    def save(self): return 1\nclass Invoice:\n    def save(self): return 1\n";
        let (dir, mut req) = fixture(text, "save");
        let response = run(&req);
        assert_eq!(response["status"], "ambiguous");
        assert_eq!(response["context"], json!([]));
        let choices = response["choices"].as_array().unwrap();
        assert_eq!(choices.len(), 2);
        assert_ne!(choices[0]["handle"], choices[1]["handle"]);
        assert_eq!(choices[1]["qualified_name"], "Invoice.save");
        req.handle = Some(choices[1]["handle"].as_str().unwrap().to_owned());
        let exact = run(&req);
        assert_eq!(exact["context"][0]["lines"], "4-4");
        req.symbol = "Order.save".into();
        assert_eq!(run(&req)["status"], "stale");
        req.symbol = "Invoice.save".into();
        assert_eq!(run(&req), exact);
        let other = tempfile::tempdir().unwrap();
        fs::write(other.path().join("shop.py"), text).unwrap();
        req.path = other.path().to_owned();
        assert_eq!(run(&req)["status"], "stale");
        req.path = dir.path().to_owned();
        let path = dir.path().join("shop.py");
        fs::write(&path, format!("# changed\n{text}")).unwrap();
        assert_eq!(run(&req)["status"], "stale");
        fs::write(&path, text).unwrap();
        let new = dir.path().join("other.py");
        fs::rename(&path, &new).unwrap();
        assert_eq!(run(&req)["status"], "unavailable");
        req.file = "other.py".into();
        assert_eq!(run(&req)["status"], "stale");
        fs::remove_file(new).unwrap();
        assert_eq!(run(&req)["status"], "unavailable");
    }

    #[test]
    fn dotted_nested_decorated_async_and_exact_budget() {
        let text = "class Cart:\r\n    class Row:\r\n        @cache(\r\n            1)\r\n        async def café(self):\r\n            return 'ર'  # keep\r\n            # after\r\n        def other(self): return 2\r\n";
        let (_dir, mut req) = fixture(text, "Row.café");
        assert_eq!(run(&req)["status"], "not_found");
        req.symbol = "Cart.Row.café".into();
        let expected = "        @cache(\n            1)\n        async def café(self):\n            return 'ર'  # keep";
        let cost = TokenCounter::count_exact(&format!("shop.py:3-6\n{expected}")).unwrap();
        req.token_budget = Some(cost - 1);
        let short = run(&req);
        assert_eq!(short["status"], "over_budget");
        assert_eq!(short["context"], json!([]));
        assert_eq!(short["metadata"]["total_tokens"], 0);
        assert_eq!(short["metadata"]["required_tokens"], cost);
        req.token_budget = Some(cost);
        let result = run(&req);
        assert_eq!(result["status"], "resolved");
        assert_eq!(result["metadata"]["total_tokens"], cost);
        assert_eq!(result["context"][0]["lines"], "3-6");
        assert_eq!(result["context"][0]["content"], expected);
    }

    #[test]
    fn bounded_choices_never_turn_ambiguity_into_a_unique_answer() {
        let (_dir, req) = fixture(&"def save(): return 1\n".repeat(18), "save");
        let result = run(&req);
        assert_eq!(result["status"], "ambiguous");
        assert_eq!(result["metadata"]["truncated"], true);
        assert_eq!(result["choices"].as_array().unwrap().len(), CHOICE_LIMIT);
        assert_eq!(result["context"], json!([]));
    }

    #[test]
    fn secret_ignored_generated_and_incomplete_files_return_no_code() {
        let text = "def pick(): return 1\n";
        let (dir, mut req) = fixture(text, "pick");
        let root = dir.path();
        fs::create_dir(root.join("src")).unwrap();
        fs::create_dir(root.join("build")).unwrap();
        fs::write(root.join("src/.gitignore"), "skip.py\n").unwrap();
        for (file, source) in [
            ("src/skip.py", text),
            ("build/out.py", text),
            (".env.private.py", text),
            (
                "key.py",
                "# -----BEGIN PRIVATE KEY-----\ndef pick(): pass\n",
            ),
            ("bad.py", "def pick(: \n"),
            ("empty.py", "def pick():\n"),
            ("nul.py", "def pick(): return 1\n# \0"),
        ] {
            fs::write(root.join(file), source).unwrap();
            req.file = file.into();
            let out = run(&req);
            assert_eq!(out["status"], "unavailable", "{file}");
            assert_eq!(out["choices"], json!([]));
            assert_eq!(out["context"], json!([]));
        }
        req.file = "shop.py".into();
        let mut config = Config::default();
        config.index.max_file_size_kb = 0;
        assert_eq!(req.resolve(&config).unwrap()["status"], "unavailable");
        fs::write(root.join(".gitignore"), "shop.py\n").unwrap();
        assert_eq!(run(&req)["status"], "unavailable");
    }

    #[cfg(unix)]
    #[test]
    fn symlink_file_and_directory_are_unavailable() {
        use std::os::unix::fs::symlink;
        let (dir, mut req) = fixture("def add(): return 2\n", "add");
        symlink("shop.py", dir.path().join("link.py")).unwrap();
        symlink(".", dir.path().join("nested")).unwrap();
        for file in ["link.py", "nested/shop.py"] {
            req.file = file.into();
            assert_eq!(run(&req)["status"], "unavailable");
        }
    }

    #[test]
    fn reject_unknown_fields_bad_handles_and_unsafe_paths() {
        let (dir, mut req) = fixture("def pick(): return 1\n", "pick");
        for name in ["", "a.b()", "a..b", "a/b", "a:b", "a ", "1a"] {
            req.symbol = name.into();
            assert!(req.resolve(&Config::default()).is_err());
        }
        req.symbol = "pick".into();
        for file in [
            "/shop.py",
            "../shop.py",
            "x\\shop.py",
            "./shop.py",
            "x//shop.py",
            "shop.pyi",
        ] {
            req.file = file.into();
            assert!(req.resolve(&Config::default()).is_err());
        }
        req.file = "shop.py".into();
        req.handle = Some("bad".into());
        assert!(req.resolve(&Config::default()).is_err());
        assert!(
            serde_json::from_value::<Request>(json!({
                "path":dir.path(),"file":"shop.py","symbol":"pick","extra":true
            }))
            .is_err()
        );
    }

    #[test]
    fn overloads_are_lexical_declarations_not_guesses_about_runtime_binding() {
        let text = "from typing import overload\n@overload\ndef parse(x: int) -> int: ...\ndef parse(x): return x\n";
        let (_dir, mut req) = fixture(text, "parse");
        let options = run(&req);
        assert_eq!(options["status"], "ambiguous");
        assert_eq!(options["choices"][0]["lines"], "2-3");
        assert_eq!(options["choices"][1]["lines"], "4-4");
        req.handle = Some(options["choices"][0]["handle"].as_str().unwrap().to_owned());
        assert_eq!(
            run(&req)["context"][0]["content"],
            "@overload\ndef parse(x: int) -> int: ..."
        );
    }
}
