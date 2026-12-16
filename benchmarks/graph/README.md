# Matched retrieval pilot

Does a one-hop Python graph return more **new evidence** than Vektor's hybrid search? The pilot freezes the hybrid candidates before adding links. It does not change Vektor, run failing tests or ask a coding model to patch the project.

The original run used mean pooling. See the [matched CLS follow-up](pooling/README.md) for the same eight snapshots with BGE’s recommended pooling.

See the [controlled anchor and lexical-order ablation](anchor/README.md) for what changed when we kept the candidate pool fixed.

## Reproduce

Use Linux, Python 3.12, curl, GNU tar with zstd support and a fresh working directory **outside any indexed project**. The benchmark reads public snapshots as data. It does not run commands from a traceback or import task packages. It downloads the two benchmark inputs and eight source archives and checks [SHA256SUMS](SHA256SUMS). The first tokenizer use also downloads the cl100k vocabulary.

From the checkout that contains this pilot:

```bash
here="$PWD/benchmarks/graph"
work=$(mktemp -d)
python3 -m venv "$work/env"
. "$work/env/bin/activate"
python -m pip install duckdb==1.4.4 tiktoken==0.12.0
cd "$work"
python "$here/test_score.py"
python "$here/score.py" "$here/captures" replay.jsonl
python "$here/score.py" "$here/captures" replay64.jsonl --limit 64
```

Compare the per-task records with [results.jsonl](results.jsonl) and the [64-candidate sensitivity run](sensitivity64.jsonl), ignoring `materialize_ns` (a single SQLite build sample per snapshot, **not** a speed claim). On-demand and persisted arms must have identical destination order, cited line ranges, tokens and rendered packet SHA-256. Replaying a capture regenerates the delivered evidence from the base checkout rather than distributing source snippets.

To regenerate the captures instead, build [Vektor 57cc016](https://github.com/MachineLearning-Nerd/vektor/tree/57cc01640a39edd8df9c188d7a05770a959fa43f) with `cargo build --locked --bin vektor`. The recorded run used a debug build, ONNX Runtime 1.24.2 on CPU, [BGE small en v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5/tree/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a) (384 dimensions, 512-token embedding limit), a 16 MiB Rust worker stack and two Rayon threads. Use a clean shell without custom `VEKTOR__*` settings. The capture script checks both model hashes before indexing.

```bash
model=https://huggingface.co/BAAI/bge-small-en-v1.5/resolve/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a
mkdir -p models/BAAI--bge-small-en-v1.5/onnx
for file in tokenizer.json onnx/model.onnx; do
  curl -fLsS "$model/$file" -o "models/BAAI--bge-small-en-v1.5/$file"
done
RAYON_NUM_THREADS=2 python "$here/capture.py" /path/to/vektor ./models fresh
python "$here/score.py" fresh fresh.jsonl
```

**Why not the default embedder?** An initial CPU run with Jina v2 Base Code on the historical Requests checkout was killed by SIGKILL during indexing after about 14 minutes, before the 20-minute subprocess timeout. Memory pressure is possible but unconfirmed. The Click preflight was stopped by the operator. Neither produced a scored packet. All reported arms use BGE with the same full source archives and default chunking, not a mixture of models. These numbers do not measure Jina retrieval.

Each snapshot gets a separate temporary checkout and index. Regeneration may change tied retrieval ranks. [capture.py](capture.py) retains only paths, ranks as ordered ranges, index counters and query hashes. The exact replay path uses those frozen candidates.

## Cohort and scoring

We chose two compact Python projects in [ContextBench Verified](https://huggingface.co/datasets/Contextbench/ContextBench/tree/c2855792b006af41c67202d33883fb9d46362853/data): the empty blueprint name issue in Flask and the GET content-length issue in Requests. We also took the first six Click trace IDs in lexical order in [Agent Retrieval Bench v2 trace2code](https://huggingface.co/datasets/eyuansu71/agent_retrieval_bench/tree/5901e1ee3aff048290db72edf9c63bc498b79ea3/releases/v2_trace2code). These are positive examples, not representative of all repositories, languages, or unanswerable queries.

- **Inputs:** only the problem statement (ContextBench) or the query object serialized as sorted JSON (ARB). No gold, patch or test patch enters the index or ranking. Source files come from the pinned base commits, not the shortened ARB chunk corpus.
- **Hybrid:** one live `get_context_for_prompt` via MCP per snapshot. Related paths on, cache bypassed, 16 files, minimum relevance 0, 32,000 candidate tokens. This is an intentionally wide candidate pool, not a default client response. The SQLite file manifest determines which paths the AST may read. Each result is re-fetched as whole lines from source before charging the delivered budget.
- **Exact control:** add up to eight query identifiers with a unique Python definition, in first-mention order. Definitions are capped at 64 lines. This lexical control can reach beyond the MCP candidate pool.
- **One hop:** use the first eight interleaved hybrid and exact candidates as seeds. Follow up to eight distinct destinations from `from` imports and calls whose simple name has a unique definition across the eligible Python files. These are guesses, not a type checker. Syntax errors are listed in `unparsed`. An on-demand lookup scans the seed file's AST. A stored lookup reads the same ordered relation from a freshly built SQLite file. Materialization cost excludes AST parsing shared by the exact and link arms.
- **Common packer:** round-robin hybrid, exact and link lists when present. Consider up to 32 candidates and 16 files, suppress overlapping lines, and fit complete line prefixes. Count the entire `path:start-end\ncontent` packet joined by two newlines using cl100k_base. Caps are exactly 2,000 and 8,000 tokens, not ceilings for JSON or a whole agent conversation. A 32-candidate limit can leave space unused, especially at 8k. This is a matched ceiling, not equal delivered lengths or CPU work. After seeing the first underfilled case, we also replayed all packets at 64 candidates with unchanged seeds and link limits. That sensitivity check is exploratory.
- **Custom line recall:** union the one-based inclusive gold ranges, including blank lines. Use the declared coordinates on the base source, not the supplied gold text. Four of five ContextBench excerpts differed from their source slices even after trimming both ends; we did not move the ranges to improve a match. Subtract explicit frame lines, matching runs of at least three stripped lines, and individual stripped matches of at least 20 characters from the trace or problem. This heuristic can over-mask common lines or miss short paraphrases. Seven annotated lines were already shown. Count only delivered new gold lines, divide by needed lines per task, then average tasks equally. Gained and evicted lines use the hybrid packet as reference. For ARB, a root-cause file counts only when the packet adds a nonblank line not detected as supplied. File credit is looser than useful line coverage.

These are not official ARB BCY or ContextBench byte-coverage scores. No paid model call or end-to-end patch evaluation was run. Report the six Click tasks separately from the two ContextBench tasks: Click dominates any pooled average. The experiment cannot establish coding-agent success, latency gains or a production graph-storage benefit.

## Reading the results

On the main 32-candidate run, the six Click traces had 476 new annotated lines and seven task/file targets. The two ContextBench tasks had 106 new lines. The following are **pooled counts**, not the task averages in the project README. The last column is mean rendered tokens across all eight tasks.

| Budget | Variant | Click lines | Click files | ContextBench lines | Mean tokens |
|---|---|---:|---:|---:|---:|
| 2,000 | Hybrid | 0/476 | 0/7 | 0/106 | 1,996.0 |
| 2,000 | Exact | 15/476 | 1/7 | 12/106 | 1,996.0 |
| 2,000 | On demand / stored | 18/476 | 4/7 | 12/106 | 1,995.9 |
| 8,000 | Hybrid | 0/476 | 1/7 | 8/106 | 7,031.6 |
| 8,000 | Exact | 59/476 | 2/7 | 20/106 | 7,001.1 |
| 8,000 | On demand / stored | 118/476 | 6/7 | 20/106 | 7,369.5 |

The incremental gain over exact at 2k was three lines on `461a1aaf…`; at 8k it was 59 lines on `399f735b…`. On `08d24e63…`, both link variants reached the right file but missed all 81 annotated lines. In the 64-candidate replay, the hybrid arm found 29 lines on `27801f38…` that all three augmented arms missed. Inspect the [captures](captures/) to separate candidate retrieval from ranking and truncation.

All eight BGE indexing runs succeeded (9,695 embeddings, no failed files). Vektor excluded one certificate file. The Python parser could not parse one historical vendored module in Requests, which remained eligible for hybrid retrieval. SQLite files took 84–200 KiB each. Storage did not change evidence quality because the relation and ordering were deliberately identical. We did not measure a production latency crossover.

## Code and data

The benchmark scripts are part of Vektor's [MIT-licensed source](../../LICENSE). The dataset and project archives remain with their respective publishers under their own terms. This directory records identifiers, paths, candidate and delivered ranges, counts, hashes and measurements, not source excerpts, issue text, traces, patches or a copy of the gold annotations. See the [ARB data terms](https://huggingface.co/datasets/eyuansu71/agent_retrieval_bench/blob/5901e1ee3aff048290db72edf9c63bc498b79ea3/DATA_LICENSE.md) and [ContextBench card](https://huggingface.co/datasets/Contextbench/ContextBench).
