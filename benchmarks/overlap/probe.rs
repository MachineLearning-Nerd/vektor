// Research-only; insert as a child of context::rendered in a disposable checkout.
use super::{pack, source_lines};
use crate::{
    context::{
        budget::TokenCounter,
        dedup::Deduplicator,
        types::{ChunkSource, ContextChunk},
    },
    search::hybrid::HybridResult,
};
use std::collections::{BTreeMap, BTreeSet};

fn canon(c: &[ContextChunk]) -> String {
    c.iter()
        .map(|x| format!("{}:{}-{}\n{}", x.rel_path, x.lines.0, x.lines.1, x.content))
        .collect::<Vec<_>>()
        .join("\n\n")
}
fn cost(c: &[ContextChunk]) -> usize {
    TokenCounter::count_exact(&canon(c)).unwrap()
}
fn valid_direct(x: &ContextChunk) -> bool {
    x.source == ChunkSource::Search && !x.is_expanded
}
fn seen(c: &[ContextChunk], path: &str) -> BTreeSet<u64> {
    c.iter()
        .filter(|x| x.rel_path == path)
        .flat_map(|c| c.lines.0..=c.lines.1)
        .collect()
}

// Never use the union of pre-pack candidates as the source of coverage; subtraction
// is against what was actually emitted, checking shared physical lines for agreement.
fn residual(packet: &[ContextChunk], x: &ContextChunk) -> Option<ContextChunk> {
    if !valid_direct(x) {
        return None;
    }
    let lines = source_lines(x)?;
    let mut used = BTreeMap::<u64, &str>::new();
    for s in packet.iter().filter(|s| s.rel_path == x.rel_path) {
        if s.source == ChunkSource::Preview || s.last_modified != x.last_modified {
            return None;
        }
        let span = source_lines(s)?;
        for (idx, line) in span.into_iter().enumerate() {
            let n = s.lines.0 + idx as u64;
            if let Some(old) = used.insert(n, line) {
                if old != line {
                    return None;
                }
            }
        }
    }
    let mut any = false;
    let mut runs = Vec::new();
    let mut begin = None;
    for (idx, line) in lines.iter().enumerate() {
        match used.get(&(x.lines.0 + idx as u64)) {
            Some(old) => {
                if old != line {
                    return None;
                }
                any = true;
                if let Some(start) = begin.take() {
                    runs.push((start, idx));
                }
            }
            None => {
                begin.get_or_insert(idx);
            }
        }
    }
    if !any {
        return None;
    }
    if let Some(start) = begin {
        runs.push((start, lines.len()));
    }
    runs.retain(|(s, e)| lines[*s..*e].iter().any(|l| !l.trim().is_empty()));
    runs.sort_by_key(|(s, e)| (std::cmp::Reverse(e - s), *s));
    let (s, e) = *runs.first()?;
    let mut out = x.clone();
    out.lines = (x.lines.0 + s as u64, x.lines.0 + e as u64 - 1);
    out.content = lines[s..e].join("\n");
    out.reason = "diagnostic overlap residual; no independent ranking vote".into();
    Some(out)
}

fn append(
    packet: &[ContextChunk],
    candidate: Option<ContextChunk>,
    limit: usize,
    max_files: usize,
) -> Vec<ContextChunk> {
    if cost(packet) >= limit {
        return packet.to_vec();
    }
    let mut inputs = packet.to_vec();
    if let Some(x) = candidate {
        inputs.push(x)
    } else {
        return inputs;
    }
    let (out, n, _) = pack(inputs, limit, max_files).unwrap();
    // Fail closed: a repeated packing pass may only append, never alter stock.
    if !out.starts_with(packet) || n > limit || cost(&out) != n {
        return packet.to_vec();
    }
    out
}

fn direct(path: &str, a: u64, b: u64, txt: &str, score: f32) -> ContextChunk {
    ContextChunk {
        chunk_id: format!("{path}:{a}:{b}"),
        content: txt.into(),
        rel_path: path.into(),
        lines: (a, b),
        symbol: None,
        symbol_type: None,
        language: "rust".into(),
        relevance_score: score,
        source: ChunkSource::Search,
        reason: "fixed ranked fixture".into(),
        is_expanded: false,
        last_modified: 42,
    }
}
fn as_hit(c: &ContextChunk) -> HybridResult {
    HybridResult {
        chunk_id: c.chunk_id.clone(),
        is_preview: false,
        rel_path: c.rel_path.clone(),
        start_line: c.lines.0,
        end_line: c.lines.1,
        symbol_name: c.symbol.clone(),
        symbol_type: c.symbol_type.clone(),
        language: c.language.clone(),
        content: c.content.clone(),
        relevance_score: c.relevance_score,
        semantic_score: Some(c.relevance_score),
        keyword_score: None,
        last_modified: c.last_modified,
    }
}

fn line(n: u64, dense: bool) -> String {
    // Mirror shape and numeric token widths for the same-cost reserve control.
    let s = match n {
        230 | 530 => "    if record.is_cached() {".to_owned(),
        231 => "        allow(record); }".to_owned(),
        531 => "        block(record); }".to_owned(),
        _ => format!("    visit({n});"),
    };
    if dense {
        format!("{s} // bounded local audit record for replay")
    } else {
        s
    }
}
fn window(a: u64, b: u64, score: f32, dense: bool) -> ContextChunk {
    direct(
        "src/policy.rs",
        a,
        b,
        &(a..=b)
            .map(|i| line(i, dense))
            .collect::<Vec<_>>()
            .join("\n"),
        score,
    )
}
fn correct(c: &[ContextChunk], dense: bool) {
    for x in c {
        let expected = (x.lines.0..=x.lines.1)
            .map(|n| line(n, dense))
            .collect::<Vec<_>>()
            .join("\n");
        assert_eq!(x.content, expected);
        assert_eq!(x.rel_path, "src/policy.rs");
    }
}

#[test]
fn overlap_profile() {
    for dense in [false, true] {
        for limit in [2000usize, 8000] {
            let inputs = [
                window(301, 360, 1.0, dense),
                window(1, 200, 0.9, dense),
                window(151, 350, 0.8, dense),
            ];
            let kept = Deduplicator::deduplicate(inputs.iter().map(as_hit).collect())
                .into_iter()
                .map(|h| h.chunk_id)
                .collect::<BTreeSet<_>>();
            let stock = pack(
                inputs
                    .iter()
                    .filter(|x| kept.contains(&x.chunk_id))
                    .cloned()
                    .collect(),
                limit,
                1,
            )
            .unwrap()
            .0;
            assert_eq!(kept.len(), 2);
            assert!(!kept.contains(&inputs[2].chunk_id));
            let mut res = stock.clone();
            for x in inputs.iter().filter(|x| !kept.contains(&x.chunk_id)) {
                res = append(&res, residual(&res, x), limit, 1);
            }
            // Both arms face exactly the same rendered budget first. If their costs
            // differ, compare at the smaller realized total and report both spends.
            let reserve = window(501, 600, 0.7, dense);
            let alt = append(&stock, Some(reserve.clone()), limit, 1);
            let raw = (cost(&res), cost(&alt));
            let cap = raw.0.min(raw.1);
            let res = append(&stock, residual(&stock, &inputs[2]), cap, 1);
            let alt = append(&stock, Some(reserve), cap, 1);
            for c in [&stock, &res, &alt] {
                assert!(c.starts_with(&stock));
                assert!(cost(c) <= limit);
                correct(c, dense);
            }
            let [b, r, a] = [&stock, &res, &alt].map(|cs| seen(cs, "src/policy.rs"));
            let spans = |cs: &[ContextChunk]| {
                cs.iter()
                    .map(|x| format!("{}-{}", x.lines.0, x.lines.1))
                    .collect::<Vec<_>>()
                    .join(",")
            };
            println!(
                "ROW dense={dense} budget={limit} stock={} res={} alt={} spans={}|{}|{} new={}:{}",
                cost(&stock),
                cost(&res),
                cost(&alt),
                spans(&stock),
                spans(&res),
                spans(&alt),
                r.difference(&b).count(),
                a.difference(&b).count()
            );
            assert_eq!(
                raw,
                (cost(&res), cost(&alt)),
                "uncapped costs must also agree for this matched fixture"
            );
            for (name, gold) in [
                ("hole", [230, 231]),
                ("reserve", [530, 531]),
                ("split", [230, 530]),
                ("prefix", [50, 51]),
            ] {
                let counts = [&b, &r, &a].map(|s| gold.iter().filter(|i| s.contains(*i)).count());
                let expected = if dense && limit == 2000 {
                    if name == "prefix" {
                        [2, 2, 2]
                    } else {
                        [0, 0, 0]
                    }
                } else {
                    match name {
                        "hole" => [0, 2, 0],
                        "reserve" => [0, 0, 2],
                        "split" => [0, 1, 1],
                        _ => [2, 2, 2],
                    }
                };
                assert_eq!(counts, expected);
                println!(
                    "GOLD dense={dense} budget={limit} name={name} stock={} res={} alt={}",
                    counts[0], counts[1], counts[2]
                );
            }
            assert_eq!(
                cost(&res),
                cost(&alt),
                "unmatched spends must not be considered comparable"
            );
            if limit == 8000 {
                assert_eq!(r.difference(&b).count(), 100);
                assert_eq!(a.difference(&b).count(), 100);
            }
        }
    }
}

#[test]
fn bad_inputs_and_union() {
    let p = direct("src/a.rs", 1, 2, "x\r\ny", 1.0);
    let p2 = direct("src/a.rs", 5, 6, "🙂\u{2028}z\n", 1.0);
    let full = direct("src/a.rs", 1, 7, "x\ny\n α \n β \n🙂\u{2028}z\n\nz", 0.9);
    let pack0 = pack(vec![p.clone(), p2.clone()], 2000, 2).unwrap().0;
    let x = residual(&pack0, &full).unwrap();
    assert_eq!(x.lines, (3, 4));
    assert_eq!(x.content, " α \n β ");
    let packet = append(&pack0, Some(x.clone()), 2000, 2);
    assert!(packet.starts_with(&pack0));
    assert_eq!(residual(&packet, &full).unwrap().lines, (7, 7));
    let cap = cost(&pack0);
    assert_eq!(append(&pack0, Some(x), cap, 2), pack0);
    let mut p3 = full.clone();
    p3.content = "short".into();
    assert!(residual(&pack0, &p3).is_none());
    p3 = full.clone();
    p3.content = p3.content.replacen("x", "bad", 1);
    assert!(residual(&pack0, &p3).is_none());
    p3 = full.clone();
    p3.last_modified += 1;
    assert!(residual(&pack0, &p3).is_none());
    p3 = full.clone();
    p3.rel_path = "src/b.rs".into();
    assert!(residual(&pack0, &p3).is_none());
    p3 = full.clone();
    p3.source = ChunkSource::Preview;
    assert!(residual(&pack0, &p3).is_none());
    p3 = full.clone();
    p3.is_expanded = true;
    assert!(residual(&pack0, &p3).is_none());
    assert!(residual(&pack0, &p).is_none());
    let no = direct("src/a.rs", 2, 2, "y", 1.0);
    assert!(residual(&pack0, &no).is_none());
    let blank = direct("src/a.rs", 2, 3, "y\n  ", 0.7);
    assert!(residual(&pack0, &blank).is_none());
    let invalid = direct("../oops", 1, 2, "x\ny", 0.7);
    assert!(residual(&pack0, &invalid).is_none());
    assert!(!seen(&packet, "src/absent.rs").contains(&1));
}
