//! Single-call lexical evidence, not a Python interpreter or module loader.
use super::{
    Evidence, Gaps, Reference, Request, Source, Target, allows_context_path, named, tokens,
};
use crate::{
    chunker::{Language, parse_ast},
    config::Config,
    context::symbol::{declaration_range, read_source},
    discovery::relative,
};
use serde_json::{Value, json};
use std::{
    collections::{HashMap, HashSet},
    io::ErrorKind,
    path::Path,
};
use tree_sitter::{Node, Tree};

type Check<T> = Result<T, &'static str>;
pub(super) type Route = Check<Vec<Evidence>>;
const UNSUPPORTED: &str = "unsupported";
const AMBIGUOUS: &str = "ambiguous";
const STALE: &str = "source_mismatch";
const UNAVAILABLE: &str = "unavailable";

fn parse(text: &str) -> Check<Tree> {
    let tree = parse_ast(text, Language::Python).map_err(|_| UNSUPPORTED)?;
    if tree.root_node().has_error() {
        return Err(UNSUPPORTED);
    }
    Ok(tree)
}

// Explicit depth bound and a cursor rather than recursive calls on untrusted source.
fn walk<'a>(root: Node<'a>, mut visit: impl FnMut(Node<'a>) -> Check<()>) -> Check<()> {
    let mut cursor = root.walk();
    let mut depth = 0;
    loop {
        visit(cursor.node())?;
        if cursor.goto_first_child() {
            depth += 1;
            if depth > 256 {
                return Err(UNSUPPORTED);
            }
            continue;
        }
        while !cursor.goto_next_sibling() {
            if !cursor.goto_parent() {
                return Ok(());
            }
            depth -= 1;
        }
    }
}

fn field<'a>(node: Node<'a>, key: &str) -> Check<Node<'a>> {
    node.child_by_field_name(key).ok_or(UNSUPPORTED)
}

fn one_call<'a>(root: Node<'a>, text: &str, target: &Target<'_>) -> Check<Node<'a>> {
    let (body, line) = match *target {
        Target::Line(line, _) => (root, Some(line)),
        Target::Test(name) => {
            let (parent, symbol) = if let Some((class, method)) = name.split_once("::") {
                let class = named(root, text, "class_definition", class).ok_or(AMBIGUOUS)?;
                (field(class, "body")?, method)
            } else {
                (root, name)
            };
            let test = named(parent, text, "function_definition", symbol).ok_or(AMBIGUOUS)?;
            (field(test, "body")?, None)
        }
    };
    let mut found = None;
    walk(body, |node| {
        if line.is_none()
            && matches!(
                node.kind(),
                "function_definition" | "class_definition" | "lambda"
            )
        {
            return Err(UNSUPPORTED);
        }
        if node.kind() == "call"
            && line
                .is_none_or(|n| node.start_position().row < n && n <= node.end_position().row + 1)
            && found.replace(node).is_some()
        {
            return Err(AMBIGUOUS);
        }
        Ok(())
    })?;
    let call = found.ok_or(UNSUPPORTED)?;
    if line.is_some_and(|n| call.start_position().row + 1 != n) {
        return Err(UNSUPPORTED);
    }
    Ok(call)
}

enum Binding<'a> {
    Import {
        statement: Node<'a>,
        module: String,
        via_package: bool,
        symbol: String,
    },
    Declaration(Node<'a>),
}

// Require a single unconditional module-level binding. Keep the scan conservative:
// another binding even in an inner scope is enough to abstain.
fn binding<'a>(root: Node<'a>, text: &'a str, callee: &str) -> Check<Binding<'a>> {
    let (base, member) = callee
        .split_once('.')
        .map_or((callee, None), |(base, member)| (base, Some(member)));
    let mut found = None;
    let mut accepted = Vec::new();
    for statement in root.named_children(&mut root.walk()) {
        if matches!(
            statement.kind(),
            "import_from_statement" | "import_statement"
        ) {
            for name in statement.children_by_field_name("name", &mut statement.walk()) {
                let (origin, local) = if name.kind() == "aliased_import" {
                    (field(name, "name")?, field(name, "alias")?)
                } else {
                    (name, name)
                };
                let imported = &text[origin.byte_range()];
                let visible = &text[local.byte_range()];
                let (module, symbol, via_package) = if statement.kind() == "import_statement" {
                    let Some(symbol) = callee
                        .strip_prefix(visible)
                        .and_then(|s| s.strip_prefix('.'))
                    else {
                        continue;
                    };
                    (imported.to_owned(), symbol, false)
                } else {
                    if visible != base {
                        continue;
                    }
                    let module = &text[field(statement, "module_name")?.byte_range()];
                    if let Some(member) = member {
                        let sep = if module.ends_with('.') { "" } else { "." };
                        (format!("{module}{sep}{imported}"), member, true)
                    } else {
                        (module.to_owned(), imported, false)
                    }
                };
                if symbol.contains('.') || found.is_some() {
                    return Err(AMBIGUOUS);
                }
                accepted.extend([local.start_byte(), origin.start_byte()]);
                if let Some(module) = statement.child_by_field_name("module_name") {
                    accepted.push(module.start_byte());
                }
                found = Some(Binding::Import {
                    statement,
                    module,
                    via_package,
                    symbol: symbol.to_owned(),
                });
            }
        } else if member.is_none() {
            let def = statement
                .child_by_field_name("definition")
                .unwrap_or(statement);
            if matches!(def.kind(), "function_definition" | "class_definition") {
                let name = field(def, "name")?;
                if &text[name.byte_range()] == base {
                    if found.is_some() {
                        return Err(AMBIGUOUS);
                    }
                    accepted.push(name.start_byte());
                    found = Some(Binding::Declaration(def));
                }
            }
        }
    }
    let found = found.ok_or(UNSUPPORTED)?;
    let declared_body = match &found {
        Binding::Declaration(def) if def.kind() == "function_definition" => {
            Some(field(*def, "body")?.byte_range())
        }
        _ => None,
    };
    walk(root, |node| {
        if node.kind() == "wildcard_import" {
            return Err(AMBIGUOUS);
        }
        if node.kind() != "identifier" {
            return Ok(());
        }
        let id = &text[node.byte_range()];
        let parent = node.parent().ok_or(UNSUPPORTED)?;
        // Keyword labels aren't reads or bindings, even if they are named like
        // the imported symbol or a Python builtin.
        if parent.kind() == "keyword_argument" && field(parent, "name")? == node {
            return Ok(());
        }
        // A self attribute is not a write to a module name. A function's
        // own body is not executed at definition time. Do not relax checks
        // for module globals, arbitrary receivers, or any use of the binding.
        let unsafe_use = match id {
            "exec" | "eval" => !declared_body
                .as_ref()
                .is_some_and(|r| r.contains(&node.start_byte())),
            "__dict__" => parent
                .child_by_field_name("object")
                .is_none_or(|obj| &text[obj.byte_range()] != "self"),
            "setattr" | "delattr" => parent
                .child_by_field_name("arguments")
                .and_then(|args| args.named_child(0))
                .is_none_or(|arg| &text[arg.byte_range()] != "self"),
            // A function named patch is not itself a patch operation.
            "patch" => parent.kind() != "function_definition" || field(parent, "name")? != node,
            "globals" | "locals" | "vars" | "monkeypatch" | "__getattr__" => true,
            _ => false,
        };
        if !id.is_ascii() || unsafe_use {
            return Err(UNSUPPORTED);
        }
        if id == base && !accepted.contains(&node.start_byte()) {
            // Recognize plain reads, never assume an unfamiliar use is harmless.
            let mut reference =
                if parent.kind() == "attribute" && field(parent, "attribute")? == node {
                    parent
                } else {
                    node
                };
            while let Some(p) = reference.parent()
                && p.kind() == "attribute"
                && field(p, "object")? == reference
            {
                reference = p;
            }
            let attribute_call = reference.parent().is_some_and(|p| {
                p.kind() == "call" && p.child_by_field_name("function") == Some(reference)
            });
            if !attribute_call {
                return Err(AMBIGUOUS);
            }
        }
        Ok(())
    })?;
    Ok(found)
}

fn module_file(root: &Path, caller: &str, module: &str) -> Check<String> {
    let name = module.trim_start_matches('.');
    if name.is_empty()
        || name.len() > 256
        || name.split('.').count() > 12
        || name
            .split('.')
            .any(|s| s.is_empty() || !s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_'))
    {
        return Err(UNSUPPORTED);
    }
    let dots = module.len() - name.len();
    let present = |file: &str| {
        if !relative(file) {
            return Err(UNSUPPORTED);
        }
        match root.join(file).symlink_metadata() {
            Ok(meta) if meta.is_symlink() => Err(UNAVAILABLE),
            Ok(_) => Ok(true),
            Err(e) if e.kind() == ErrorKind::NotFound => Ok(false),
            Err(_) => Err(UNAVAILABLE),
        }
    };
    let mut stem = String::new();
    if dots > 0 {
        let mut parts = caller.split('/').collect::<Vec<_>>();
        if dots >= parts.len() - usize::from(caller.starts_with("src/")) {
            return Err(UNSUPPORTED);
        }
        parts.truncate(parts.len() - dots);
        stem = format!("{}/", parts.join("/"));
    } else {
        // An ignored duplicate still makes the package ambiguous. Check the
        // root first so that root/shop.py cannot hide src/shop/payments.py.
        let head = name.split('.').next().ok_or(UNSUPPORTED)?;
        let local = present(head)? || present(&format!("{head}.py"))?;
        if present("src")?
            && (present(&format!("src/{head}"))? || present(&format!("src/{head}.py"))?)
        {
            if local {
                return Err(AMBIGUOUS);
            }
            stem = "src/".into();
        }
    }
    let mut parts = name.split('.').peekable();
    while let Some(part) = parts.next() {
        stem.push_str(part);
        let module = format!("{stem}.py");
        if present(&module)? {
            if parts.peek().is_some() || present(&stem)? {
                return Err(AMBIGUOUS);
            }
            return Ok(module);
        }
        if !present(&stem)? {
            return Err(UNAVAILABLE);
        }
        stem.push('/');
    }
    Ok(format!("{stem}__init__.py"))
}

fn evidence(file: &str, text: &str, source: Source, node: Node<'_>) -> Check<Evidence> {
    let (start, end) = if source == Source::CallDeclaration {
        declaration_range(node).ok_or(UNSUPPORTED)?
    } else {
        (node.start_position().row + 1, node.end_position().row + 1)
    };
    let lines: Vec<_> = text.lines().skip(start - 1).take(end - start + 1).collect();
    if lines.len() != end - start + 1 || lines.iter().any(|s| s.len() > 4096) {
        return Err(UNAVAILABLE);
    }
    Ok(Evidence {
        file: file.to_owned(),
        source,
        anchor_line: start,
        lines: format!("{start}-{end}"),
        content: lines.join("\n"),
    })
}

pub(super) fn resolve(
    req: &Request,
    root: &Path,
    config: &Config,
    refs: &[Reference<'_>],
    files: &HashMap<String, String>,
    gaps: &Gaps,
) -> Route {
    if gaps.contains("reported_source_mismatch") || gaps.contains("line_out_of_range") {
        return Err(STALE);
    }
    if !gaps.is_empty() {
        return Err(UNAVAILABLE);
    }
    let mut frames = refs.iter().filter(|r| r.source == Source::ReportedFrame);
    let mut tests = refs.iter().filter(|r| r.source == Source::FailedTest);
    let frame = frames.next();
    let test = tests.next();
    let target = frame.or(test).ok_or(UNSUPPORTED)?;
    if frames.next().is_some() || tests.next().is_some() {
        return Err(AMBIGUOUS);
    }
    let read = |file: &str| -> Check<String> {
        if !allows_context_path(file, req.include_docs.unwrap_or(true), req.scope.as_deref()) {
            return Err(UNAVAILABLE);
        }
        let text = read_source(root, file, config).ok_or(UNAVAILABLE)?;
        if files.get(file).is_some_and(|old| old != &text) {
            return Err(STALE);
        }
        Ok(text)
    };
    let mut file = target.file.to_owned();
    let mut text = read(&file)?;
    let tree = parse(&text)?;
    let call = one_call(tree.root_node(), &text, &target.target)?;
    if let Some(expected) = target.caller {
        let mut owner = call;
        while !matches!(
            owner.kind(),
            "function_definition" | "class_definition" | "module"
        ) {
            owner = owner.parent().ok_or(UNSUPPORTED)?;
        }
        let name = owner
            .child_by_field_name("name")
            .map_or("<module>", |n| &text[n.byte_range()]);
        if name != expected {
            return Err(STALE);
        }
    }
    if let (Some(_), Some(test)) = (frame, test)
        && (test.file != target.file || one_call(tree.root_node(), &text, &test.target)? != call)
    {
        return Err(AMBIGUOUS);
    }
    let function = field(call, "function")?;
    let mut callee = text[function.byte_range()].to_owned();
    if !matches!(function.kind(), "identifier" | "attribute") || callee.len() > 256 {
        return Err(UNSUPPORTED);
    }
    let mut path = vec![evidence(&file, &text, Source::CallSite, call)?];
    let mut snapshots = Vec::new();
    for hop in 0..=2 {
        let module = if hop == 0 { None } else { Some(parse(&text)?) };
        let node = module.as_ref().unwrap_or(&tree).root_node();
        match binding(node, &text, &callee)? {
            Binding::Declaration(def) if hop != 0 => {
                if field(def, "body")?.byte_range().is_empty() {
                    return Err(UNSUPPORTED);
                }
                path.push(evidence(&file, &text, Source::CallDeclaration, def)?);
                snapshots.push((file, text));
                for (file, text) in snapshots {
                    if read(&file)? != text {
                        return Err(STALE);
                    }
                }
                return Ok(path);
            }
            Binding::Import {
                statement,
                module,
                via_package,
                symbol,
            } if hop < 2 => {
                if hop == 0 && statement.end_byte() > call.start_byte() {
                    return Err(AMBIGUOUS);
                }
                let source = if hop == 0 {
                    Source::CallImport
                } else {
                    Source::CallReexport
                };
                path.push(evidence(&file, &text, source, statement)?);
                let next = module_file(root, &file, &module)?;
                if via_package {
                    // "from pkg import x; x.f()" may refer to a value exported by
                    // pkg, not its x.py. Admit only a verified empty initializer.
                    let parent = next
                        .strip_suffix("/__init__.py")
                        .unwrap_or(&next)
                        .rsplit_once('/')
                        .ok_or(UNSUPPORTED)?
                        .0;
                    let init = format!("{parent}/__init__.py");
                    let source = read(&init)?;
                    if !source.trim().is_empty() {
                        return Err(AMBIGUOUS);
                    }
                    snapshots.push((init, source));
                }
                if path.iter().any(|p| p.file == next) {
                    return Err(AMBIGUOUS);
                }
                callee = symbol;
                snapshots.push((file, text));
                file = next;
                text = read(&file)?;
            }
            _ => return Err(UNSUPPORTED),
        }
    }
    Err(UNSUPPORTED)
}

// Atomic append: never remove or narrow a stock snippet to fit a new route.
pub(super) fn append(
    route: Vec<Evidence>,
    context: &mut Vec<Evidence>,
    metadata: &mut Value,
    max_files: usize,
    budget: usize,
) -> Check<()> {
    let files = context
        .iter()
        .chain(&route)
        .map(|e| &e.file)
        .collect::<HashSet<_>>()
        .len();
    if files > max_files {
        return Err("file_limit");
    }
    let path: Vec<_> = route
        .iter()
        .map(|e| json!({"source":e.source,"file":e.file,"lines":e.lines}))
        .collect();
    let before = context.len();
    for e in route {
        let end = e.anchor_line + e.content.split('\n').count() - 1;
        if !context.iter().any(|old| {
            old.file == e.file
                && old.lines.split_once('-').is_some_and(|(a, b)| {
                    a.parse::<usize>().is_ok_and(|a| a <= e.anchor_line)
                        && b.parse::<usize>().is_ok_and(|b| end <= b)
                })
        }) {
            context.push(e);
        }
    }
    match tokens(context) {
        Ok(count) if count <= budget => {
            metadata["tokens_used"] = json!(count);
            metadata["files_included"] = json!(files);
            metadata["call_path"] = json!(path);
            Ok(())
        }
        result => {
            context.truncate(before);
            Err(result.err().unwrap_or("over_budget"))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs::{create_dir_all, write};

    fn run(req: &Request) -> Value {
        req.assemble(&Config::default()).unwrap()
    }

    fn fixture() -> (tempfile::TempDir, Request) {
        let dir = tempfile::tempdir().unwrap();
        create_dir_all(dir.path().join("src/shop")).unwrap();
        write(dir.path().join("test_pay.py"), "from shop import purchase as pay\n\nclass Billing:\n    def test_due(self):\n        assert pay(7) == 7\n").unwrap();
        write(
            dir.path().join("src/shop/__init__.py"),
            "from .core import charge as purchase\n",
        )
        .unwrap();
        write(dir.path().join("src/shop/core.py"), "@traced\r\ndef charge(n):\r\n    return n + 1  # ગુજરાતી\r\n    # omit this comment\r\n").unwrap();
        let req = Request::explain(
            dir.path().to_owned(),
            "File \"test_pay.py\", line 5, in test_due\n    assert pay(7) == 7\nE PRIVATE_SENTINEL"
                .into(),
            None,
            None,
            None,
        );
        (dir, req)
    }

    #[test]
    fn aliased_reexport_is_complete_or_no_new_lines() {
        let (_dir, mut req) = fixture();
        req.resolve_calls = false;
        let stock = run(&req);
        assert!(stock["metadata"].get("call_resolution").is_none());
        req.resolve_calls = true;
        let response = run(&req);
        assert!(!response.to_string().contains("PRIVATE_SENTINEL"));
        assert_eq!(response["metadata"]["call_resolution"], "linked");
        assert_eq!(response["metadata"]["call_path"][0]["lines"], "5-5");
        assert_eq!(response["context"][0], stock["context"][0]);
        assert_eq!(response["context"][1]["source"], "call_import");
        assert_eq!(response["context"][2]["source"], "call_reexport");
        assert_eq!(response["context"][3]["lines"], "1-3");
        assert_eq!(
            response["context"][3]["content"],
            "@traced\ndef charge(n):\n    return n + 1  # ગુજરાતી"
        );
        let packet = response["context"]
            .as_array()
            .unwrap()
            .iter()
            .map(|e| {
                format!(
                    "{}:{}\n{}",
                    e["file"].as_str().unwrap(),
                    e["lines"].as_str().unwrap(),
                    e["content"].as_str().unwrap()
                )
            })
            .collect::<Vec<_>>()
            .join("\n\n");
        let count = tiktoken_rs::cl100k_base()
            .unwrap()
            .encode_ordinary(&packet)
            .len();
        req.token_budget = Some(count);
        assert_eq!(run(&req)["metadata"]["tokens_used"], count);
        req.token_budget = Some(count - 1);
        let short = run(&req);
        assert_eq!(short["metadata"]["call_resolution"], "over_budget");
        assert_eq!(short["context"], stock["context"]);
        assert!(short["metadata"].get("call_path").is_none());
        req.token_budget = None;
        req.max_files = Some(2);
        assert_eq!(run(&req)["metadata"]["call_resolution"], "file_limit");
    }

    #[test]
    fn frame_and_failed_node_must_agree() {
        let (_dir, mut req) = fixture();
        let frame = req.error_text.clone();
        for text in [
            "FAILED test_pay.py::Billing::test_due".to_owned(),
            format!("{frame}\nFAILED test_pay.py::Billing::test_due"),
        ] {
            req.error_text = text;
            assert_eq!(run(&req)["metadata"]["call_resolution"], "linked");
        }
        for text in [
            frame.replace("in test_due", "in stale"),
            frame.replace("pay(7)", "pay(6)"),
            "test_pay.py:5: in test_due\n>       assert pay(6) == 7".into(),
            "FAILED test_pay.py::missing".into(),
            "pytest test_pay.py::Billing::test_due".into(),
            format!("{frame}\nFAILED test_pay.py::missing"),
        ] {
            req.error_text = text;
            assert!(run(&req)["metadata"].get("call_path").is_none());
        }
    }

    #[test]
    fn ordinary_labels_and_unrelated_methods_are_not_bindings() {
        let (dir, mut req) = fixture();
        let caller = dir.path().join("test_pay.py");
        req.error_text = "test_pay.py:3".into();
        let text = "from shop import purchase as pay\n\npay(7)\nclass Other:\n    def patch(self): self.pay(pay=1, locals=False)\n";
        write(&caller, text).unwrap();
        assert_eq!(run(&req)["metadata"]["call_resolution"], "linked");
        for change in [
            "patch('shop.purchase')",
            "setattr(shop, 'purchase', fake)",
            "globals()['pay'] = fake",
        ] {
            write(&caller, format!("{text}{change}\n")).unwrap();
            assert!(run(&req)["metadata"].get("call_path").is_none());
        }
    }

    #[test]
    fn module_aliases_recheck_current_source() {
        let (dir, mut req) = fixture();
        req.error_text = "test_pay.py:3".into();
        for callee in [
            "import shop.core as svc\n\nsvc.charge(7)",
            "from shop.core import charge as run\n\nrun(7)",
            "import shop.core\n\nshop.core.charge(7)",
        ] {
            write(dir.path().join("test_pay.py"), callee).unwrap();
            assert_eq!(
                run(&req)["metadata"]["call_resolution"],
                "linked",
                "{callee}"
            );
        }
        write(
            dir.path().join("src/shop/core.py"),
            "def charge(n): return n\n",
        )
        .unwrap();
        assert_eq!(
            run(&req)["context"][1]["content"],
            "def charge(n): return n"
        );
        write(dir.path().join("shop.py"), "").unwrap();
        assert_eq!(run(&req)["metadata"]["call_resolution"], "ambiguous");
    }

    #[test]
    fn from_package_requires_empty_initializer_and_unique_submodule() {
        let (dir, mut req) = fixture();
        let path = dir.path();
        req.error_text = "test_pay.py:2".into();
        write(
            path.join("test_pay.py"),
            "from shop import core as api\napi.charge(1)",
        )
        .unwrap();
        let init = path.join("src/shop/__init__.py");
        write(&init, "core = fake").unwrap();
        assert_eq!(run(&req)["metadata"]["call_resolution"], "ambiguous");
        write(&init, "").unwrap();
        assert_eq!(run(&req)["metadata"]["call_resolution"], "linked");
        create_dir_all(path.join("shop")).unwrap();
        write(path.join("shop/__init__.py"), "").unwrap();
        assert_eq!(run(&req)["metadata"]["call_resolution"], "ambiguous");
    }

    #[test]
    fn reject_shadowing_multiple_calls_and_untrusted_imports() {
        let (dir, mut req) = fixture();
        req.error_text = "FAILED test_pay.py::test_due".into();
        for source in [
            "import shop as pay\ndef test_due(): pay.purchase = fake; pay.purchase(1)",
            "from shop import purchase as pay\ndef test_due(pay): pay(1)",
            "from shop import purchase as pay\ndef test_due(): pay = fake; pay(1)",
            "from shop import purchase as pay\ndef test_due(): pay(1); pay(2)",
            "from shop import purchase as pay\ndef test_due(): pay(other())",
            "from shop import purchase as pay\ndef test_due(): globals()['pay'] = fake; pay(1)",
            "from shop import purchase as pay\nfrom util import *\ndef test_due(): pay(1)",
            "from shop import purchase as pay\nfrom other import pay\ndef test_due(): pay(1)",
            "if debug:\n    from shop import purchase as pay\ndef test_due(): pay(1)",
            "from shop import purchase as pay\ndef test_due():\n    def inner(): pay(1)",
            "from shop import purchase as pay\ndef test_due(): pay(1)\ndef test_due(): pay(1)",
        ] {
            write(dir.path().join("test_pay.py"), source).unwrap();
            assert!(run(&req)["metadata"].get("call_path").is_none(), "{source}");
        }
    }

    #[test]
    fn reject_ineligible_ambiguous_or_deep_targets() {
        let (dir, mut req) = fixture();
        let path = dir.path();
        req.scope = Some("test_pay.py".into());
        assert_eq!(run(&req)["metadata"]["call_resolution"], "unavailable");
        req.scope = None;
        write(path.join(".gitignore"), "src/shop/core.py\n").unwrap();
        assert_eq!(run(&req)["metadata"]["call_resolution"], "unavailable");
        write(path.join(".gitignore"), "").unwrap();
        write(path.join("src/shop/target.py"), "def charge(n): return n").unwrap();
        for source in [
            "def charge(n): return n\n# -----BEGIN PRIVATE KEY-----",
            "from .target import charge",
            "def charge(n): return n\ndef charge(n): return n",
            "def charge(n): return n\ncharge = fake",
            "def charge(n): return n\nif False: charge = fake",
            "def charge(n): return n\n\0",
            "def charge(n):",
            "def other(n): return n",
        ] {
            write(path.join("src/shop/core.py"), source).unwrap();
            assert!(run(&req)["metadata"].get("call_path").is_none(), "{source}");
        }
        #[cfg(unix)]
        {
            let link = path.join("src/shop/core.py");
            std::fs::remove_file(&link).unwrap();
            std::os::unix::fs::symlink("target.py", link).unwrap();
            assert_eq!(run(&req)["metadata"]["call_resolution"], "unavailable");
        }
    }
}
