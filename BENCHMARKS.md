# Benchmarks

- [Live ranking and packet audit](benchmarks/ranking/README.md): real MCP delivery,
  matched-source BM25 and Aider-style RepoMap, and replayable line-level scores.
- [Graph pilot](benchmarks/graph/README.md): hybrid, exact symbols and one-hop links.
- The launch baseline below measures keyword retrieval on a small Rust fixture.

## v0.4.0 launch baseline

| Field | Value |
|---|---|
| Date | 2026-06-06 |
| Source commit | `841a109` |
| Command | `PROTOC=/tmp/vektor-protoc/protoc-35.0/bin/protoc cargo bench --bench retrieval_quality` |
| Fixture | `benches/fixtures/tokio_20_queries.json` |
| Query count | 20 |
| Corpus | Checked-in Tokio fixture, 13 Rust files |
| Retrieval path | Vektor `TextIndex` BM25 over fixture chunks |
| Backend/model | Keyword-only benchmark; no embedding model, ONNX runtime, OpenAI API, or network access |
| Index config | `chunk_max_lines=80`, `chunk_overlap_pct=25`, `doc_chunk_max_lines=40`, `max_file_size_kb=1024` |
| Rust | `rustc 1.91.0 (f8297e351 2025-10-28)` |
| Cargo | `cargo 1.91.0 (ea2d97820 2025-10-10)` |
| Host | `aarch64-apple-darwin` |
| OS | `Darwin 25.4.0 arm64` |

| Metric | Baseline |
|---|---:|
| Precision@5 | 0.200 |
| Recall@5 | 1.000 |
| MRR | 0.975 |
| Elapsed | 80 ms |

## How to read these scores

Each of the 20 [fixture queries](benches/fixtures/tokio_20_queries.json) labels
one relevant file. The [scorer](src/benchmark.rs) deduplicates hits by path,
keeps up to five files and divides the number of relevant hits by five.
**Precision@5 therefore tops out at 0.200 on this fixture.** Recall@5 of
1.000 means every labeled file appeared in the top five. MRR averages the
reciprocal rank of the first relevant result, counting a miss as zero.

This benchmark does not measure semantic or hybrid retrieval, coverage of
multi-file tasks, or whether the final snippets help an agent complete a task.
The recorded elapsed time is for this fixture and host, not per-query latency.

## Reproduction

Run from the repository root with [build prerequisites](README.md#quickstart-from-source)
installed and `protoc` on your `PATH`. The command in the table records the
original host's compiler path; you do not need that directory.

```bash
cargo bench --locked --bench retrieval_quality
```

Expected report shape:

```text
# Vektor retrieval benchmark

- Queries: 20
- Precision@5: 0.200
- Recall@5: 1.000
- MRR: 0.975
```

## PR delta policy

Benchmark deltas are informational for `v0.4.0`. CI may publish the delta in a
pull-request comment or workflow summary, but benchmark movement does not block
PRs until a later release defines calibrated regression thresholds.
