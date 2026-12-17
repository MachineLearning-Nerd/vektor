//! Test-only, scoped calibration of the offline ledger. No model or index.
use std::cell::RefCell;

use serde_json::{Map, Value, json};

use super::{
    assembler::ContextAssembler,
    types::{AssemblyConfig, BudgetMode, ContextChunk, ContextPackage},
};
use crate::{search::hybrid::HybridResult, state::hash_content, vector_store::VectorStore};

const SOURCE: &str = include_str!("../../benchmarks/stage_ledger/native.json");
const PIN: &str = "8e512b6e337e38b15c06357c49c0a8af86deb927837792a0c700656c300adca6";
const STRONG: &str = "src/strong.rs";
const WEAK: &str = "src/weak.rs";
const FLOOR: f32 = 0.6875;

#[derive(Default)]
struct Trace {
    capture: Value,
    branches: Vec<Value>,
}

tokio::task_local! {
    static TRACE: RefCell<Trace>;
}

fn record(f: impl FnOnce(&mut Trace)) {
    let _ = TRACE.try_with(|t| f(&mut t.borrow_mut()));
}

fn record_hits(t: &mut Trace, stage: &str, hits: &[HybridResult]) {
    let rows: Vec<_> = hits
        .iter()
        .map(|h| (&h.rel_path, h.start_line, h.end_line, &h.content))
        .collect();
    t.capture["stages"][stage] = json!({"count":hits.len(), "rows":rows});
}

pub(super) fn scoped(hits: &[HybridResult], before_scope: usize, full: bool, related: bool) {
    record(|t| {
        assert!(t.capture.is_null());
        t.capture = json!({
            "version": 1, "manifest_sha256": PIN, "full_index": full,
            "related": related, "excluded_count": before_scope - hits.len(), "stages": {}
        });
        record_hits(t, "scoped", hits);
    });
}

pub(super) fn admitted(hits: &[HybridResult]) {
    record(|t| record_hits(t, "admitted", hits));
}

pub(super) fn chunks(stage: &str, chunks: &[ContextChunk]) {
    record(|t| {
        let rows: Vec<_> = chunks
            .iter()
            .map(|c| (&c.rel_path, c.lines.0, c.lines.1, &c.content))
            .collect();
        t.capture["stages"][stage] = json!({"count":chunks.len(), "rows":rows});
    });
}

pub(super) fn threshold_rejected(hit: &HybridResult, floor: f32) {
    record(|t| {
        t.branches.push(json!([
            "ThresholdRejected",
            hit.rel_path,
            hit.start_line,
            hit.end_line,
            hit.relevance_score,
            floor
        ]))
    });
}

pub(super) fn rendered_prefix_clip(chunk: &ContextChunk, original_end: u64) {
    record(|t| {
        t.branches.push(json!([
            "RenderedPrefixClip",
            chunk.rel_path,
            chunk.lines.0,
            original_end,
            chunk.lines.1
        ]))
    });
}

fn hit(path: &str, body: &str, score: f32) -> HybridResult {
    HybridResult {
        is_preview: false,
        chunk_id: path.into(),
        rel_path: path.into(),
        start_line: 1,
        end_line: body.lines().count() as u64,
        content: body.into(),
        language: "rust".into(),
        symbol_name: None,
        symbol_type: None,
        relevance_score: score,
        semantic_score: Some(score),
        keyword_score: None,
        last_modified: 0,
    }
}

pub(crate) async fn controls(serialize: impl Fn(&ContextPackage) -> Value) {
    assert_eq!(hash_content(SOURCE), PIN);
    let source: Value = serde_json::from_str(SOURCE).unwrap();
    let strong = source["files"][STRONG].as_str().unwrap();
    let weak = source["files"][WEAK].as_str().unwrap();
    let first = strong.split_once('\n').unwrap().0;
    let encoder = tiktoken_rs::cl100k_base().unwrap();
    let cost = |s: &str| encoder.encode_ordinary(s).len();
    let tight = cost(&format!("src/strong.rs:1-1\n{first}"));
    assert!(tight < cost(&format!("src/strong.rs:1-2\n{strong}")));
    let assembler = ContextAssembler::with_now_and_status(123, "full");
    let mut receipts = Map::new();

    for (name, include_weak, floor, limit) in [
        ("equal", true, FLOOR, 2000),
        ("reject", true, 1.0, 2000),
        ("full", false, FLOOR, 2000),
        ("clip", false, FLOOR, tight),
    ] {
        let config = AssemblyConfig {
            token_budget: limit,
            budget_mode: BudgetMode::Rendered,
            max_files: 2,
            include_related: false,
            min_relevance: floor,
            deduplicate: true,
            include_docs: false,
            scope: Some("src".to_string()),
        };
        let mut hits = vec![hit(STRONG, strong, 1.0)];
        if include_weak {
            hits.push(hit(WEAK, weak, FLOOR));
            hits.push(hit("outside/ignored.rs", "excluded", 10.0));
        }

        let run = || assembler.assemble::<VectorStore>(hits.clone(), &config, None);
        assert!(TRACE.try_with(|_| ()).is_err());
        let off = run().await.unwrap();
        let (on, trace) = TRACE
            .scope(RefCell::default(), async {
                let result = run().await.unwrap();
                (result, TRACE.with(RefCell::take))
            })
            .await;
        assert!(TRACE.try_with(|_| ()).is_err());
        assert_eq!(off, on);
        let wire = serialize(&on);
        let wire_json = serde_json::to_string(&wire).unwrap();
        assert_eq!(serde_json::to_string(&serialize(&off)).unwrap(), wire_json);

        let expected = match name {
            "equal" => json!([[STRONG, 1, 2, strong], [WEAK, 1, 1, weak]]),
            "clip" => json!([[STRONG, 1, 1, first]]),
            _ => json!([[STRONG, 1, 2, strong]]),
        };
        let branches = match name {
            "reject" => json!([["ThresholdRejected", WEAK, 1, 1, FLOOR, 1.0]]),
            "clip" => json!([["RenderedPrefixClip", STRONG, 1, 2, 1]]),
            _ => json!([]),
        };
        assert_eq!(trace.branches, branches.as_array().unwrap().as_slice());
        let stages = &trace.capture["stages"];
        assert_eq!(trace.capture["excluded_count"], usize::from(include_weak));
        let all = json!([[STRONG, 1, 2, strong], [WEAK, 1, 1, weak]]);
        let direct = json!([[STRONG, 1, 2, strong]]);
        let admitted = if name == "equal" { &all } else { &direct };
        for (stage, rows) in [
            ("scoped", if include_weak { &all } else { &direct }),
            ("admitted", admitted),
            ("prepack", admitted),
            ("emitted", &expected),
        ] {
            assert_eq!(stages[stage]["rows"], *rows);
            assert_eq!(stages[stage]["count"], rows.as_array().unwrap().len());
        }
        let mut packet = Vec::new();
        let rows = expected.as_array().unwrap();
        assert_eq!(wire["context"].as_array().unwrap().len(), rows.len());
        for (chunk, row) in wire["context"].as_array().unwrap().iter().zip(rows) {
            assert_eq!(chunk["file"], row[0]);
            assert_eq!(chunk["lines"], format!("{}-{}", row[1], row[2]));
            assert_eq!(chunk["content"], row[3]);
            packet.push(format!(
                "{}:{}-{}\n{}",
                row[0].as_str().unwrap(),
                row[1],
                row[2],
                row[3].as_str().unwrap()
            ));
        }
        let tokens = cost(&packet.join("\n\n"));
        assert!(tokens <= limit);
        assert_eq!(wire["metadata"]["rendered_budget"]["total_tokens"], tokens);
        receipts.insert(
            name.into(),
            json!({
                "trace":trace.capture,
                "branches":trace.branches,
                "response_sha256":hash_content(&wire_json),
                "rendered_tokens": tokens,
                "limit":limit
            }),
        );
    }
    println!("\nVEKTOR_STAGE_V1 {}", Value::Object(receipts));
}
