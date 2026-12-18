use std::{fs, path::Path};

use crate::{chunker::chunk_file, config::Config, text_index::TextIndex};

pub fn run() {
    let cases = [
        (
            "rs",
            "GapReason",
            "pub enum GapReason { Unmatched, Sparse }",
            "pub fn keep() {}",
        ),
        (
            "py",
            "SPECTRUM_LIMIT",
            "SPECTRUM_LIMIT: int = 12",
            "def keep():\n    return 1",
        ),
        (
            "more.py",
            "YARD_LIMIT",
            "YARD_LIMIT = 3",
            "def keep():\n    return 1",
        ),
        (
            "go",
            "Service",
            "type Service struct{ Radius int }",
            "func keep() {}",
        ),
        (
            "more.go",
            "Signal",
            "type Signal interface{ Send() }",
            "func keep() {}",
        ),
        (
            "ts",
            "DevicePulse",
            "export interface DevicePulse { receipt: string }",
            "function keep() {}",
        ),
        (
            "more.ts",
            "TokenScope",
            "export type TokenScope = number | string;",
            "function keep() {}",
        ),
        (
            "tsx",
            "DeviceChip",
            "export const DeviceChip = () => <svg />;",
            "function keep() {}",
        ),
        (
            "js",
            "mapMeter",
            "export const mapMeter = n => n * 10;",
            "function keep() {}",
        ),
        (
            "jsx",
            "DeviceCard",
            "export const DeviceCard = function () { return <main />; };",
            "function keep() {}",
        ),
    ];
    let tmp = tempfile::tempdir().unwrap();
    let mut config = Config::default();
    config.index.data_dir = tmp.path().join("index").to_string_lossy().into_owned();
    let mut index = TextIndex::new(tmp.path(), &config).unwrap();
    for (ext, _, declaration, keep) in cases {
        let prefix = if ext.ends_with("go") {
            "package sample\n"
        } else {
            ""
        };
        for (group, body) in [
            ("mixed", format!("{declaration}\n{keep}")),
            ("alone", declaration.to_owned()),
            ("keep", keep.to_owned()),
        ] {
            let path = format!("fixtures/{group}.{ext}");
            let chunks = chunk_file(Path::new(&path), &format!("{prefix}{body}\n"), &config);
            if group == "mixed" {
                index.add_chunks(&chunks).unwrap();
            }
            for c in &chunks {
                println!(
                    "control {path} {} {} {} {}",
                    c.start_line, c.end_line, c.id, c.content_hash
                );
            }
        }
    }
    index.commit().unwrap();
    for (ext, name, declaration, _) in cases {
        let hits = index.search(name, 10).unwrap();
        let line = if ext.ends_with("go") { 2 } else { 1 };
        let found = hits.len() == 1
            && hits[0].rel_path == format!("fixtures/mixed.{ext}")
            && hits[0].symbol_name.as_deref() == Some(name)
            && hits[0].content == declaration
            && hits[0].start_line == line
            && hits[0].end_line == line;
        println!("named {ext} {name} {found}");
    }
    assert_eq!(index.search("keep", 10).unwrap().len(), 10);
    assert!(index.search("UnsupportedSymbol", 10).unwrap().is_empty());

    let src = std::env::var_os("DECLARATION_CORPUS").unwrap();
    let mut paths = Vec::new();
    collect_rust(Path::new(&src), &mut paths);
    paths.sort();
    assert_eq!(paths.len(), 43);
    let project = tempfile::tempdir().unwrap();
    let mut rust = TextIndex::new(project.path(), &config).unwrap();
    for path in paths {
        let rel = Path::new("src").join(path.strip_prefix(&src).unwrap());
        let chunks = chunk_file(&rel, &fs::read_to_string(&path).unwrap(), &config);
        rust.add_chunks(&chunks).unwrap();
        for c in &chunks {
            println!(
                "rust {} {} {} {:?} {:?} {} {}",
                c.rel_path,
                c.start_line,
                c.end_line,
                c.symbol_name,
                c.symbol_type,
                c.id,
                c.content_hash
            );
        }
    }
    rust.commit().unwrap();
    for query in [
        "GapReason",
        "BudgetMode",
        "ChunkSource",
        "VektorError",
        "IndexPhase",
        "detect_language",
    ] {
        let hits = rust.search(query, 10).unwrap();
        let first = &hits[0];
        println!(
            "first {query} {} {} {} {:?}",
            first.rel_path, first.start_line, first.end_line, first.symbol_name
        );
    }
}

fn collect_rust(root: &Path, paths: &mut Vec<std::path::PathBuf>) {
    for entry in fs::read_dir(root).unwrap() {
        let entry = entry.unwrap();
        let kind = entry.file_type().unwrap();
        if kind.is_dir() {
            collect_rust(&entry.path(), paths);
        } else if kind.is_file() && entry.path().extension().is_some_and(|e| e == "rs") {
            paths.push(entry.path());
        }
    }
}
