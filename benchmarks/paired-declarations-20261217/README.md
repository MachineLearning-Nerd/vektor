# Paired declaration coverage: native context packets at 2k and 8k

A is Vektor main `25ea2f5a367eda15e0d10a36c5e2ea70b6ba3e77`. B is that same code with only [PR #44](https://github.com/MachineLearning-Nerd/vektor/pull/44) (`aea8b1a360b3bf2faf73954e1e43703931926f85`) applied. No other draft or evaluation options were added to either engine. Benchmark-only report; does not change serving defaults.

## Result

**Predeclared quality gate: NOT MET.** The 10/10 result in the earlier exact-name keyword test does not establish general retrieval quality. This run asks whether a native hybrid context packet includes source lines that answer a question, independently of knowing symbol names.

| Tokens | Task slice | Macro line recall % (A → B) | Macro line precision % (A → B) | Per-repo recall change (pp) |
|---:|---|---:|---:|---|
| 2000 | declaration | 27.23 → 51.17 | 1.12 → 2.12 | V +0.00, G +51.82, R +20.00 |
| 2000 | ordinary | 84.03 → 84.03 | 3.25 → 3.26 | V +0.00, G +0.00, R +0.00 |
| 8000 | declaration | 37.23 → 83.33 | 0.55 → 1.13 | V +22.73, G +51.82, R +63.75 |
| 8000 | ordinary | 95.83 → 95.83 | 1.07 → 1.02 | V +0.00, G +0.00, R +0.00 |

| Across all three clean indexes | A | B | Change |
|---|---:|---:|---:|
| chunks | 199.00 | 214.00 | +7.54% |
| embeddings | 199.00 | 214.00 | +7.54% |
| disk_bytes | 667,668.00 | 699,986.00 | +4.84% |
| cold_s | 56.84 | 56.49 | -0.60% |

| Tokens | Cache condition | A warm p95 (ms) | B warm p95 (ms) | Change |
|---:|---|---:|---:|---:|
| 2000 | warm_bypass | 565.15 | 521.28 | -7.76% |
| 2000 | warm_cache | 453.13 | 523.80 | +15.60% |
| 8000 | warm_bypass | 775.83 | 748.10 | -3.57% |
| 8000 | warm_cache | 725.70 | 803.43 | +10.71% |

- **Where the gain stopped:** targeted gold lines recovered rose from 14 to 27 of 53 at 2k (Go and Requests improved, Vektor was flat), and from 20 to 45 at 8k (all three improved). The six ordinary questions stayed at 40/49 and 46/49 respectively. No question lost previously recovered gold lines. The predeclared quality gate required gains in all three repos at **both** budgets.
- **Abstention:** all three no-answer controls returned nonempty packets on both arms at both budgets. More excerpts are not evidence that an answer exists.
- **Source and budget validation:** 30 first responses per arm. Zero out-of-range or wrong-file citations, interior source mismatches, budget overruns, or token-count mismatches. Both arms trimmed whitespace at the boundaries of some excerpts: 318 spans before, 321 after. Those were counted as correct physical lines but **not byte-identical spans**. No canonical packet changed between repetitions within an arm.
- Wider coverage should improve targeted recall on **all three** projects at both budgets, lose no more than 2 percentage points on ordinary precision/recall, introduce no wrong paths/citations/budget overruns or new nonempty no-answer packets, cost no more than +10% index rows/size, and no more than +20% clean indexing or warmed p95. See [summary.json](summary.json) for the gates, each repo, and cache/latency conditions.

## What was measured

A reviewer froze 15 authored natural-language questions, source files, physical gold spans and gates before either build was scored. Each repo has two nonliteral declaration questions, two ordinary source questions, and one no-answer question. Ten unmodified files from Vektor’s Rust context, Go’s httptest package, and Requests’ transport code form **small module slices**, not full checkouts or a blinded held-out corpus. The earlier 10 literal probes were not scored. Gold is a small answer-bearing line set; other lines may also be useful. Path, answer lines and labels were never sent to retrieval; only project root, prompt, rendered budget and cache mode.

Every request goes through the built CLI’s MCP stdio `get_context_for_prompt` with rendered budget and otherwise default retrieval. The line metric deduplicates displayed file:line coordinates per packet, computes per-question recall/precision, then means within each project and across projects. Empty positive packets score zero. Canonical citation headers and bodies are independently recounted with cl100k_base. Both sides had fresh project indexes using local CPU BGE-small-en-v1.5 CLS, identical official tokenizer/ONNX bytes. In each project, arm order was alternated for indexing and queries were interleaved by round. The index counters are actual chunk and newly embedded text counts; bytes are logical regular-file sizes immediately after indexing, excluding model files. All inputs indexed with zero reported failures. One first default pass plus two warmed default and two explicitly bypassed passes produce 300 packets including repeats. Reported p95 is nearest rank across the 15 per-question medians of two repetitions per cache condition/budget per arm. This sample and single clean index per slice are noisy timing measurements, not a production SLA. CPU affinity 0–1 (2 Linux logical CPUs). Not an all-repo, hosted, or coding-agent success benchmark.

## Reproduce

1. Use local Git checkouts containing the commits in [frozen.json](frozen.json). **Metadata erratum:** the frozen Go commit suffix was copied incorrectly; the correct Go go1.22.0 commit is `a10e42f219abb9c5bc4e7d86d9464700a42c7d57`. All three independently pinned Git **blob** IDs and the bytes scored match the correct commit. The manifest is preserved unmodified (SHA-256 `b7879371f7086b8b021cbc8d8698601e9a3daf9224c9a0d64b798b77414622c9`); [stage.py](stage.py) explicitly corrects the commit and verifies the original blob IDs before writing. No third-party source is included in this report.
2. Build the two Vektor trees, one from the exact base, one in an isolated worktree at that base with only all changes from #44 applied. Use the same Rust 1.91.0 toolchain, `Cargo.lock`, CPU, and build configuration for both. The recorded run used native default-feature CLI builds relinked with identical cached Cargo dependency fingerprints. The two measured binary SHA-256 values were A `31f25328f8fb485a08659ad7c5386731a833991842a7c1c1f9c0163af78fc730`, B `453c8e758760c4281ee0cbe13de15b421a896b2b4851e515c86d4bfb34207ef6`. Binary hashes from another machine/build profile need not match.
3. On Linux, set `VEKTOR_BENCH_WORK` to a fresh scratch directory, `VEKTOR_BENCH_A` and `VEKTOR_BENCH_B` to the executables, `VEKTOR_BENCH_ORT` to your local ONNX Runtime 1.24 library directory, and `VEKTOR_BENCH_MODELS` to the Vektor-style models directory containing **BAAI--bge-small-en-v1.5**. Python 3.11+ with tiktoken 0.12.0 and a local prepopulated `TIKTOKEN_CACHE_DIR` for cl100k_base is required. No provider key is used. The replay verifies the four input classes (frozen manifest, model, tokenizer, source blobs). Do not edit scorers or prompts after looking at results.
4. From this directory, run:

```bash
python3 stage.py "$VEKTOR_BENCH_WORK" --V "$VEKTOR_GIT" --G "$GO_GIT" --R "$REQUESTS_GIT"
taskset -c 0,1 python3 run.py index
taskset -c 0,1 python3 run.py query
python3 score.py "$VEKTOR_BENCH_WORK"
```

[Cases](cases.csv), [timings](timings.csv), and [full summary](summary.json) report the measured outputs; raw third-party snippets, model files, and platform binaries are excluded. The runner emits full first responses only to its local work directory so strict citation verification can be independently repeated.
