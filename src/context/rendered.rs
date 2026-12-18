//! Opt-in canonical citation budget. Never used by the source-only allocator.

use std::{collections::HashSet, fmt::Write};

use crate::{
    context::{
        budget::TokenCounter,
        types::{ContextChunk, PackingLimits},
    },
    error::Result,
};

pub(super) const FORMAT: &str = "citation-lines-v1";
pub(super) const TOKENIZER: &str = "cl100k_base";

fn valid_path(path: &str) -> bool {
    !path.contains('\\')
        && !path.chars().any(char::is_control)
        && path.split('/').all(|part| !matches!(part, "" | "." | ".."))
        && path.as_bytes().get(1).is_none_or(|byte| *byte != b':')
}

fn append(out: &mut String, path: &str, start: u64, end: u64, content: &str) {
    if !out.is_empty() {
        out.push_str("\n\n");
    }
    write!(out, "{path}:{start}-{end}\n{content}").expect("writing to a String is infallible");
}

// The existing index stores a window of cited source with optional extra AST
// header lines in front. Keep the exact final number of cited lines, including
// empty final lines, and never let the header count as cited source.
fn source_lines(chunk: &ContextChunk) -> Option<Vec<&str>> {
    let expected = chunk.lines.1.checked_sub(chunk.lines.0)?.checked_add(1)?;
    let expected = usize::try_from(expected).ok()?;
    if chunk.lines.0 == 0 || !valid_path(&chunk.rel_path) {
        return None;
    }
    let mut lines = chunk.content.split('\n').collect::<Vec<_>>();
    let start = lines.len().checked_sub(expected)?;
    lines.drain(..start);
    for line in &mut lines {
        *line = line.strip_suffix('\r').unwrap_or(line);
    }
    Some(lines)
}

pub(super) fn pack(
    chunks: Vec<ContextChunk>,
    limit: usize,
    max_files: usize,
) -> Result<(Vec<ContextChunk>, usize, PackingLimits)> {
    let mut packet = String::new();
    let mut packed = Vec::new();
    let mut files = HashSet::new();
    let mut tokens = 0;
    let mut prefix_tokens = 0;
    let mut limits = PackingLimits::default();
    if limit == 0 || max_files == 0 {
        return Ok((packed, 0, limits));
    }
    for mut chunk in chunks {
        if tokens >= limit {
            break;
        }
        let file_limited = !files.contains(chunk.rel_path.as_str()) && files.len() >= max_files;
        if file_limited && limits.files {
            continue;
        }
        let Some(lines) = source_lines(&chunk) else {
            continue;
        };
        if lines.iter().all(|line| line.trim().is_empty()) {
            continue;
        }
        if file_limited {
            limits.files = true;
            continue;
        }
        let n = lines.len();
        let old_len = packet.len();
        // cl100k's ordinary regex cannot span the *last* LF of the
        // separator and a non-whitespace path. Price both LFs with the
        // previous packet (its trailing spaces/punctuation can merge).
        let offset = if old_len == 0 || chunk.rel_path.starts_with(char::is_whitespace) {
            0
        } else {
            old_len + 2
        };
        let base = if offset == 0 { 0 } else { prefix_tokens };
        // A nonblank citation needs at least a path, start, hyphen, end,
        // newline and source. The numeric fields are separate regex pieces.
        if limit.saturating_sub(base) < 64 {
            let fixed =
                TokenCounter::count_exact(&format!("{}:{}-", chunk.rel_path, chunk.lines.0))?;
            let end_digits = chunk.lines.0.ilog10() as usize / 3 + 1;
            if base + fixed + end_digits + 2 > limit {
                limits.tokens = true;
                continue;
            }
        }
        let mut count = |len: usize| -> Result<usize> {
            packet.truncate(old_len);
            let end = chunk.lines.0 + len as u64 - 1;
            append(
                &mut packet,
                &chunk.rel_path,
                chunk.lines.0,
                end,
                &lines[..len].join("\n"),
            );
            Ok(base + TokenCounter::count_exact(&packet[offset..])?)
        };

        // BPE token counts are not monotone at every boundary. This bounded
        // search may leave space unused, but only accepts a measured fit.
        let keep = if count(n)? <= limit {
            n
        } else {
            let (mut lo, mut hi) = (0, n - 1);
            while lo < hi {
                let mid = (lo + hi).div_ceil(2);
                if count(mid)? <= limit {
                    lo = mid;
                } else {
                    hi = mid - 1;
                }
            }
            lo
        };
        if keep == 0 || lines[..keep].iter().all(|line| line.trim().is_empty()) {
            limits.tokens = true;
            packet.truncate(old_len);
            continue;
        }
        tokens = count(keep)?;
        packet.push_str("\n\n");
        prefix_tokens = base + TokenCounter::count_exact(&packet[offset..])?;
        packet.truncate(packet.len() - 2);
        debug_assert!(tokens <= limit, "only a measured fit may be returned");
        chunk.content = lines[..keep].join("\n");
        if keep < n {
            limits.tokens = true;
            #[cfg(test)]
            let original_end = chunk.lines.1;
            chunk.lines.1 = chunk.lines.0 + keep as u64 - 1;
            #[cfg(test)]
            super::stage_trace::rendered_prefix_clip(&chunk, original_end);
            chunk
                .reason
                .push_str("; trimmed to complete lines for the rendered token budget");
        }
        files.insert(chunk.rel_path.clone());
        packed.push(chunk);
    }

    // Fail closed if a future tokenizer change invalidates this split.
    if !packet.is_empty() && TokenCounter::count_exact(&packet)? != tokens {
        return Err(crate::error::VektorError::Embedding(
            "rendered token count mismatch".into(),
        ));
    }
    Ok((packed, tokens, limits))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::context::types::ChunkSource;

    fn chunk(path: &str, start: u64, end: u64, content: &str) -> ContextChunk {
        ContextChunk {
            chunk_id: format!("{path}:{start}"),
            content: content.to_string(),
            rel_path: path.to_string(),
            lines: (start, end),
            symbol: None,
            symbol_type: None,
            language: "python".to_string(),
            relevance_score: 1.0,
            source: ChunkSource::Search,
            reason: String::new(),
            is_expanded: false,
            last_modified: 0,
        }
    }

    // Independent wire reconstruction rather than calling the implementation's
    // append helper. Rust ordinary encoding matches the Python evaluator.
    fn count(chunks: &[ContextChunk]) -> usize {
        let packet = chunks
            .iter()
            .map(|c| format!("{}:{}-{}\n{}", c.rel_path, c.lines.0, c.lines.1, c.content))
            .collect::<Vec<_>>()
            .join("\n\n");
        tiktoken_rs::cl100k_base()
            .unwrap()
            .encode_ordinary(&packet)
            .len()
    }

    #[test]
    fn strict_uses_one_encoding_with_separators_unicode_crlf_and_final_blank() {
        let a = chunk(
            "src/ભાષા.py",
            99,
            101,
            "duplicated header\r\nσωμα\r\nરામ\r\n",
        );
        let b = chunk("src/second.py", 8, 9, "def hello():\n    return '你好'");
        let (packed, tokens, _) = pack(vec![a, b], 100, 2).unwrap();
        assert_eq!(packed.len(), 2);
        assert_eq!(packed[0].lines, (99, 101));
        assert_eq!(packed[0].content, "σωμα\nરામ\n");
        assert_eq!(tokens, count(&packed));
    }

    #[test]
    fn strict_large_single_line_never_becomes_a_partial_line_or_blocks_next() {
        let huge = chunk("src/large.py", 1, 1, &" x".repeat(40_000));
        let small = chunk("src/small.py", 20, 20, "def safe(): pass");
        let (packed, tokens, _) = pack(vec![huge, small.clone()], 30, 1).unwrap();
        assert_eq!(packed, vec![small]);
        assert_eq!(tokens, count(&packed));
    }

    #[test]
    fn strict_reprices_the_end_line_and_uses_only_retained_lines() {
        let top = chunk(
            "src/top.py",
            9_999,
            10_001,
            &format!("alpha\n{}\nomega", " x".repeat(200)),
        );
        let first = chunk("src/top.py", 9_999, 9_999, "alpha");
        let limit = count(&[first]);
        let (packed, tokens, _) = pack(vec![top], limit, 1).unwrap();
        assert_eq!(packed.len(), 1);
        assert_eq!(packed[0].lines, (9_999, 9_999));
        assert_eq!(packed[0].content, "alpha");
        assert_eq!(tokens, limit);
        assert_eq!(tokens, count(&packed));
    }

    #[test]
    fn strict_counts_2k_and_8k_edges_exactly() {
        for limit in [2_000, 8_000] {
            let no_content = chunk("src/r.py", 1, 1, "");
            let line = chunk("src/r.py", 1, 1, &" x".repeat(limit - count(&[no_content])));
            assert_eq!(count(std::slice::from_ref(&line)), limit);
            let (exact, tokens, _) = pack(vec![line.clone()], limit, 1).unwrap();
            assert_eq!(exact, vec![line.clone()]);
            assert_eq!(tokens, limit);
            let (too_small, tokens, _) = pack(vec![line], limit - 1, 1).unwrap();
            assert!(too_small.is_empty());
            assert_eq!(tokens, 0);
        }
    }

    #[test]
    fn strict_rejects_ambiguous_headers_and_malformed_or_tiny_windows() {
        let invalid = [
            chunk("../outside.py", 1, 1, "source"),
            chunk("/absolute.rs", 1, 1, "source"),
            chunk("C:/absolute.rs", 1, 1, "source"),
            chunk("src/fake\nline.py", 1, 1, "source"),
            chunk("src/fake\rline.py", 1, 1, "source"),
            chunk("src/fake\u{1b}line.py", 1, 1, "source"),
            chunk("src/reversed.py", 2, 1, "source"),
            chunk("src/impossible.py", 1, 5, "source"),
            chunk("src/no_line_zero.py", 0, 1, "source\nsource"),
        ];
        let (packed, tokens, _) = pack(invalid.to_vec(), 4_000, 10).unwrap();
        assert!(packed.is_empty());
        assert_eq!(tokens, 0);
        let (tiny, tokens, _) = pack(vec![chunk("src/f.py", 1, 1, "source")], 1, 1).unwrap();
        assert!(tiny.is_empty());
        assert_eq!(tokens, 0);
    }

    #[test]
    fn cl100k_separator_and_header_bound_match_whole_packet() {
        // This tests the tokenizer contract that makes cached-prefix pricing
        // possible, including tails that merge with one or both LFs.
        for tail in [
            "x", ";\n", "\t \n\n", "!!!", "\r\n  ", "🙏", "\u{a0}", "\u{200b}",
        ] {
            let prefix = format!("a:1-1\n{tail}\n\n");
            let prefix_count = TokenCounter::count_exact(&prefix).unwrap();
            for path in ["src/a.rs", "૧.py", "中/🙂", "a---", "42", ".git.ignore"] {
                for start in [1u64, 999, 1_000, 999_999, u64::MAX - 2] {
                    let header = TokenCounter::count_exact(&format!("{path}:{start}-")).unwrap();
                    for body in ["a", "\n  3", "!!", "\tગુજરાતી"] {
                        let suffix = format!("{path}:{start}-{}\n{body}", start + 1);
                        let all = TokenCounter::count_exact(&format!("{prefix}{suffix}")).unwrap();
                        assert_eq!(
                            all,
                            prefix_count + TokenCounter::count_exact(&suffix).unwrap()
                        );
                        assert!(all >= prefix_count + header + start.ilog10() as usize / 3 + 3);
                    }
                }
            }
        }
    }

    #[test]
    fn early_rejection_does_not_block_a_shorter_header_or_change_gap_reason() {
        let first = chunk("a", 1, 1, "line!");
        let small = chunk("b", 1, 1, "z");
        let cost = count(&[first.clone(), small.clone()]);
        let huge_path = chunk(
            &format!("{}long.py", "word/".repeat(100)),
            999_999,
            999_999,
            "x",
        );
        let (packed, tokens, excluded) =
            pack(vec![first.clone(), huge_path, small.clone()], cost, 2).unwrap();
        assert_eq!(packed, [first, small]);
        assert_eq!(tokens, cost);
        assert!(excluded.tokens);
    }

    #[test]
    fn mixed_paths_always_match_exact_whole_packet_when_trimmed() {
        let candidates = vec![
            chunk("a", 1, 1, "x!"),
            chunk(" \u{a0} spaced", 99, 100, "a\nb"),
            chunk("દ/test.py", 999, 1000, "😃\n...\nℤ"),
            chunk("z.py", 7, 8, "t\n\n"),
        ];
        for limit in 1..80 {
            let (packed, tokens, _) = pack(candidates.clone(), limit, 4).unwrap();
            let full = packed
                .iter()
                .map(|c| format!("{}:{}-{}\n{}", c.rel_path, c.lines.0, c.lines.1, c.content))
                .collect::<Vec<_>>()
                .join("\n\n");
            assert_eq!(tokens, TokenCounter::count_exact(&full).unwrap());
            assert!(tokens <= limit);
        }
    }
}
