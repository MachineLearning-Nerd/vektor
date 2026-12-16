# Does BGE CLS pooling change the evidence Vektor returns?

**Only one of eight tasks gained new lines from hybrid search at 8k, and that gain disappeared when we considered 64 candidates.** Neither pooling method found a new annotated line at 2k with hybrid alone. The reason to use CLS here is the [model's pooling contract](https://huggingface.co/BAAI/bge-small-en-v1.5/blob/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a/1_Pooling/config.json), not a general retrieval win.

We compared the [original mean-pooled captures](../captures/) with [fresh CLS captures](captures/) using the same eight Python snapshots, queries, BGE weights, tokenizer, prefixes, source eligibility, candidate limits and rendered-token accounting. The wide MCP response supplies candidates to an offline packer. These are **not** direct 2k or 8k client responses. Exact symbols and links are experimental additions to the same hybrid pool, not changes to production ranking.

## New annotated line recall

Each entry shows **mean → CLS**. Percentages average the task recalls equally. Parentheses count **pooled lines hit**, not percentages. We excluded seven lines already present in the input, leaving 476 Click lines and 106 ContextBench lines. On-demand and stored links had identical scores, spans and packet hashes in every comparison.

| Tasks | Candidate cap | Token cap | Hybrid | + Exact | + Exact and links |
|---|---:|---:|---:|---:|---:|
| ARB: 6 Click | 32 | 2,000 | 0% → 0% (0 → 0) | 3.79% → 4.04% (15 → 16) | 4.55% → 18.41% (18 → 82) |
| ARB: 6 Click | 32 | 8,000 | 0% → 3.06% (0 → 29) | 14.90% → 17.96% (59 → 88) | 27.51% → 27.51% (118 → 118) |
| ARB: 6 Click | 64 | 8,000 | 3.06% → 3.06% (29 → 29) | 14.90% → 17.96% (59 → 88) | 27.51% → 30.56% (118 → 147) |
| ContextBench: Flask + Requests | 32 or 64 | 2,000 | 0% → 0% (0 → 0) | 15.38% → 15.38% (12 → 12) | 15.38% → 15.38% (12 → 12) |
| ContextBench: Flask + Requests | 32 or 64 | 8,000 | 5.97% → 5.97% (8 → 8) | 21.35% → 21.35% (20 → 20) | 21.35% → 21.35% (20 → 20) |

The 64-candidate replay was exploratory. Its 2k line scores were unchanged from 32 candidates. Across all eight tasks at 8k, hybrid recall moved from **1.49% to 3.79%** with 32 candidates (8 → 37 of 582 lines), but tied at **3.79%** with 64. Equal caps did not guarantee equal delivered lengths: hybrid averaged 7,032 → 7,227 rendered tokens at 32 candidates and 7,997 → 7,995 at 64.

- [Click 27801f38](captures/27801f382096eabc8e450072.json) accounts for the entire 29-line hybrid gain. At 32 candidates, adding links displaced all 29 from the CLS packet despite reaching both target files. At 64, the linked CLS packet recovered them.
- At 2k, the linked packet found 59 more lines of a class preamble on [399f735b](captures/399f735b329d5c11913ac4ab.json) and five more on [461a1aaf](captures/461a1aafd27445f29ef24020.json). But it reached fewer Click target files: 4/7 → 2/7. It lost file credit on 08d24e63 and 27801f38, where neither linked 2k packet found annotated lines. File coverage and evidence coverage are different.
- In both ContextBench tasks, every arm's **line hit count** stayed the same. All eight hybrid candidate lists changed. Single runs can reorder tied results, so these changes cannot all be attributed to pooling alone.

These are custom retrieval measurements, not official benchmark scores. Six tasks come from one project. No coding agent, paid service, end-to-end patch test or default Jina comparison ran here.

## Replay

Follow the [original setup and scoring rules](../README.md#reproduce) to set `here` to the absolute `benchmarks/graph` path and enter the isolated work directory. Use Python 3.12, DuckDB 1.4.4 and tiktoken 0.12.0. No model inference is needed to replay either arm.

```bash
python "$here/test_score.py"
python "$here/score.py" "$here/captures" mean.jsonl
python "$here/score.py" "$here/pooling/captures" cls.jsonl
python "$here/score.py" "$here/captures" mean64.jsonl --limit 64
python "$here/score.py" "$here/pooling/captures" cls64.jsonl --limit 64
```

Compare against the per-task records: [mean 32](../results.jsonl), [CLS 32](results.jsonl), [mean 64](../sensitivity64.jsonl), [CLS 64](sensitivity64.jsonl). Ignore only `materialize_ns`, an individual SQLite build timing. Each JSONL row records the ordered ranges, rendered tokens, packet hashes, new line hits and file hits. The `gained` and `evicted` fields compare an arm to hybrid **within** that pooling run, not mean to CLS.

## Capture provenance

- **Mean:** the original [57cc016](https://github.com/MachineLearning-Nerd/vektor/tree/57cc01640a39edd8df9c188d7a05770a959fa43f) captures, not a second live mean run. The [change to 2ad07fe](https://github.com/MachineLearning-Nerd/vektor/compare/57cc01640a39edd8df9c188d7a05770a959fa43f...2ad07fe4d746f8950056a6c6bb4064c6df9ef088) added the pilot and docs, not runtime changes.
- **CLS:** the runtime code in [2482721](https://github.com/MachineLearning-Nerd/vektor/tree/248272185df1d9e32328f35daa8cf372f015f3b2), built locally before the final test-only edits. Linux CPU, ONNX Runtime 1.24.2, Rust 1.91.0 debug profile with debug symbols disabled, two Rayon threads, 16 MiB Rust worker stack. Capture binary SHA-256: `a31262882d82719bf47a87a3e6ed206217c741f314e7cee76406eea93d823cbc`. This identifies the measured binary, not a promise of a bit-identical rebuild.
- **Model and sources:** [BGE small en v1.5 at 5c38ec7](https://huggingface.co/BAAI/bge-small-en-v1.5/tree/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a) with no added query or document prefix. [capture.py](../capture.py) pins the ONNX and tokenizer hashes and the [ARB](https://huggingface.co/datasets/eyuansu71/agent_retrieval_bench/tree/5901e1ee3aff048290db72edf9c63bc498b79ea3/releases/v2_trace2code) and [ContextBench](https://huggingface.co/datasets/Contextbench/ContextBench/tree/c2855792b006af41c67202d33883fb9d46362853/data) revisions. [SHA256SUMS](../SHA256SUMS) pins the two datasets and eight archives. Both runs indexed 9,695 embeddings with zero failed files and the same single skipped certificate.

To regenerate the CLS captures rather than replay them, follow the [original live capture steps](../README.md#reproduce), substituting the CLS revision above for the old checkout and `CARGO_PROFILE_DEV_DEBUG=0 cargo build --locked --bin vektor` for the build command. Keep fresh indexes and output directories for each arm. Use the same [scorer](../score.py) and input checksums.
