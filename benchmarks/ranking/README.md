# Where does retrieval lose the evidence?

This is an integration smoke test, **not a leaderboard or a release gate**. It
separates three questions: did the right file rank in the first 20, did a fixed
reader find the right lines, and what did a real Vektor MCP request deliver?
One familiar Python trace from Click checks the harness. Two Go traces from Gin
and one Python trace from pytest were locked separately before scoring. They
are now diagnostics, not a fresh tuning set. Keep languages separate and do
not pool these rows with the [eight-task graph replay](../graph/README.md).

## Measurements

Each cell containing a triplet is in **Vektor / BM25 / RepoMap** order.
"Rank" is the one-based position of the first target file on matched inputs.
"Reader" counts distinct unseen annotated lines, not tokens. Each task has
one target file, so ranks 1–20 earn file credit.

| Split / trace | Needed | Raw Vektor hits | Rank | Reader 2k | Reader 8k |
|---|---:|---:|---:|---:|---:|
| Dev · Click `08d24e63` | 81 | 17 | 26 / 24 / 5 | 0 / 0 / 0 | 0 / 0 / 0 |
| Go · Gin `035c3b77` | 26 | 4 | 12 / 1 / 3 | 0 / 14 / 14 | 20 / 20 / 20 |
| Go · Gin `0765b7d2` | 18 | 18 | 79 / 26 / 5 | 0 / 0 / 0 | 0 / 0 / 0 |
| Python · pytest `c727abdb` | unscored | · | · | · | · |

The two Go tasks expose different failures. On the first, Vektor's rank 12
lets the common reader reach 20 of 26 lines at 8k, but the native response
delivers none. On the second, **all 18 lines were somewhere in the candidate
pool, but the target file ranked 79th**. Even RepoMap at rank 5 and the same
reader missed the annotated lines. Try earlier file promotion and a better
line locator separately; this does not justify a default graph change.

| Trace | Native source 2k / 8k | With headers 2k / 8k | Live hits 2k / 8k | Strict replay hits 2k / 8k |
|---|---:|---:|---:|---:|
| Click `08d24e63` | 1,991 / 7,869 | 2,108 / 8,322 | 0 / 0 | 0 / 0 |
| Gin `035c3b77` | 1,865 / 7,812 | 1,914 / 7,918 | 0 / 0 | 0 / 0 |
| Gin `0765b7d2` | 2,000 / 8,000 | 2,039 / 8,124 | 0 / 0 | 0 / 0 |
| pytest `c727abdb` | unscored | · | · | · |

A source-only budget is not a client-rendered ceiling: the Click and second
Gin packets exceeded both ceilings after adding headers. Every strict replay
and common-reader packet stayed within its ceiling.

See [the rows](results.jsonl) for per-task precision, rank order, underfill,
exclusions and counts. A file hit is **not** evidence that a useful line was
read. No coding agent ran, no paid service was queried, and token counts are
not task costs. Commercial agents' published pass rates are not comparable.

## Protocol

1. **Freeze inputs.** Use the [ARB v2 trace2code release](https://huggingface.co/datasets/eyuansu71/agent_retrieval_bench/tree/5901e1ee3aff048290db72edf9c63bc498b79ea3/releases/v2_trace2code),
   sorted query JSON and public source archives at the four exact base commits.
   No gold labels or solution/test patches enter the query or ranking.
   Command strings and test output in the query are inert text. Base tests
   are searchable. Do not run task commands or import task code. [live.py](live.py) uses a fresh home,
   index and local CPU ONNX model per task, verifies model hashes and checks
   the eligible SQLite file manifest. If secret-filter skips cannot all be
   accounted for by whole-file exclusions, abort rather than compare against
   unfiltered chunks. One fresh stdio server per budget calls
   `get_context_for_prompt` with cache bypass and otherwise default retrieval
   (10 files, relevance 0.5, docs and related on). The ordered raw candidate
   ranges must agree across both budgets; disagreement aborts the run.
2. **Observe, don't replace retrieval.** Only a build with `ranking-trace` and
   an explicit `trace_candidates: true` request returns
   `metadata.ranked_spans` on the full-index path, after scope/docs filtering,
   before assembly, deduplication or the output file cap. These unscoped
   requests ask for up to 2,560 candidates. Each triple is
   `[relative_path, first_line, last_line]`; in the saved captures the first
   field indexes the sorted `eligible` path list, starting at zero. This data
   can disclose paths. Use local benchmark builds only, never production
   endpoints or private repositories. No rank logging or captured source text.
3. **Rank files.** Deduplicate by first appearance. Report ARB target-file
   Recall@20, without padding or dropping missing targets. Use the pinned
   [BM25 and Aider-style RepoMap](https://github.com/eyuansu62/agent-retrieval-bench/tree/9e4d68937f29d5967afd62f4f6a24c1478298133/src/agent_retrieval_bench)
   rankers, **not** the Aider application. RepoMap gets only query and task
   type, with default weights 0.65 / 0.25 / 0.10 and symbol-reference cap 80.
   Two protocols are reported:
   - `matched` (primary): all rankers start from the same Vektor-eligible
     base files. Rebuild the upstream file and symbol chunks without the
     release's 8,000-character clipping. Internal tokenization, native chunking,
     filtering, RepoMap's 20,000-character content-token prefix and compute
     budgets still differ. This is a custom paired-input comparison.
   - `released_arms` (sensitivity only): upstream rankers see the released,
     possibly shortened chunks restricted to shared paths. Vektor still
     searches the full eligible snapshot, then filters its ranked list to
     shared paths. Searchable text and pre-ranking populations differ.
     Neither protocol reproduces an official ARB leaderboard.
4. **Use one reader per protocol.** Compute BM25 on disjoint 24-line windows
   across *all* input paths once, so a given file gets the same windows for
   every arm. Visit the best window of each of the top 20 files in rank
   order, then each runner-up. The shared [packer](../graph/score.py)
   deduplicates lines, admits at most 16 files and fits complete source line
   prefixes. These are custom **ranker + reader** rows, not native responses.
5. **Check actual delivery separately.** Vektor counts source joined by LF.
   We also count each `path:start-end\ncontent` joined by two LFs with
   `cl100k_base`, including any partial last line. This is a specific
   client rendering, not the JSON transport, diagnostics or the full agent
   prompt. An overrun is flagged, never silently cropped. Verify cited text
   against the pinned base and charge only complete lines as evidence.
   `strict_replay` separately repacks complete live spans at 2,000 or 8,000
   tokens with the common packer. That derivative is **not** live compliance.
6. **Score unseen lines.** Union one-based inclusive annotations (including
   blanks). Remove explicit frame lines, matched runs of three or more stripped
   lines and individual stripped matches of at least 20 characters already in
   the failure excerpt. This heuristic can over-mask boilerplate and miss
   paraphrases. Count distinct remaining hits over unseen annotations (recall)
   and over unseen delivered lines (precision; zero for empty output).
   Candidate hits use cited raw ranges, not the actual packet or rank-limited
   reader. An ordinary high hit count here may just reflect a very deep pool.

## Reproduce

Use Linux, Python 3.12, curl, GNU tar and zstd. Start at this checkout.
The evaluator imports the pinned upstream Python rankers; verify the source
archive **before** importing it. The scripts fetch the public dataset and base
archives, checking [these hashes](SHA256SUMS) plus [the graph pilot's](../graph/SHA256SUMS).
The first tiktoken call downloads the cl100k vocabulary.

```bash
set -eu
here="$PWD/benchmarks/ranking"
work=$(mktemp -d)
python3 -m venv "$work/env"
. "$work/env/bin/activate"
python -m pip install duckdb==1.4.4 tiktoken==0.12.0
cd "$work"
rev=9e4d68937f29d5967afd62f4f6a24c1478298133
curl -fLsS "https://codeload.github.com/eyuansu62/agent-retrieval-bench/tar.gz/$rev" -o arb-src.tgz
echo '1c17677c886464efe6e804db8c59a16574b27cb43ead0112beaf5f6901f1d018  arb-src.tgz' | sha256sum -c -
mkdir arb
tar -xzf arb-src.tgz -C arb --strip-components=1
export PYTHONPATH="$work/arb/src" PYTHONHASHSEED=0
python "$here/test_evaluate.py"
binary=6b26fad1d7142480f8cfd00fb83fdb67f7feb3c1ad7a71f56232689400f43de0
for split in dev heldout-go; do
  python "$here/evaluate.py" "$here/captures" "$split" --space bge-mean --binary-sha256 "$binary"
done > replay.jsonl
cmp replay.jsonl "$here/results.jsonl"
```

The frozen captures contain counters, path/range order, model and executable
identity, checksums and, for noncanonical slices, exact character counts
(`wire`). Replay checks query, build, model and upstream source identity,
reconstructs the actual packets and strict replays, verifies hashes and token
counts, then re-runs the reference rankers. Development capture and the two
Gin captures predated the compact format or its final wire validation. Their
recorded binary and embedding space were attached using the running executable;
the second Gin trace's packet lengths were recovered from the pinned source and
verified against the original rendered hashes and counts. No query or score was
changed. The initial Gin validation rejected an exact slice ending on a blank
line; a regression test covers the corrected validation.

The first pytest run reached MCP after indexing, but the response was not
parseable as JSON. The previous collector did not record the child exit
status, so the cause is unknown. New diagnostics retain the method, requested
budget, response length and exit status, never raw output. On the single
retry with the same binary and snapshot, the index and mean-vector metadata
checks passed, but the first `tools/call` (2,000 tokens) returned **zero
characters**, with Python subprocess status **−6 (SIGABRT on Linux)**.
No 8k request followed. The index timeout was 3,600 s; each MCP reply had a
240 s readiness wait and normal shutdown a 30 s limit. This was EOF, not a
timeout. Both attempts used `RUST_MIN_STACK=16777216` (16 MiB for Rust
workers, not a main-thread stack guarantee). Stderr was discarded and the
temporary index cleaned up. Unlike the [earlier Jina indexing
SIGKILL](../graph/README.md) (shell 137), this was a SIGABRT during an MCP
request. Neither cause nor memory pressure is established. The pytest task
remains unscored, not zero. Only three of four locked tasks produced a score.

### Re-index instead of replay

The frozen Linux CPU run used base `2ad07fe` plus this trace feature,
a dev build, ONNX Runtime 1.24.2, two Rayon threads, 16 MiB Rust worker stack
and **mean-pooled** BGE small en v1.5, not Jina or CLS. Rebuilding can change
binary hashes and ties. The current build on top of `6957f6b` uses **CLS**.
This is a new run, not a way to reproduce the historical mean model. Capture checks the declared
pooling profile against `vector_meta.json` on each new index. Keep directories
separate and never mix hashes or pooling profiles. A separate two-file
CLS smoke on this branch verified both real MCP budgets,
including exact first-file lines and rendered packet hashes. This checks the
new capture path, not CLS quality on the archived tasks. Build from the repository root with
`cargo build --locked --bin vektor --features ranking-trace`, then in the
work directory above:

```bash
exe=/absolute/path/to/target/debug/vektor
space=bge-cls  # current build, not the historical mean run
model=https://huggingface.co/BAAI/bge-small-en-v1.5/resolve/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a
mkdir -p models/BAAI--bge-small-en-v1.5/onnx
for file in tokenizer.json onnx/model.onnx; do
  curl -fLsS "$model/$file" -o "models/BAAI--bge-small-en-v1.5/$file"
done
binary=$(sha256sum "$exe" | cut -d' ' -f1)
mkdir fresh
for split in dev heldout-go heldout-python; do
  python "$here/live.py" "$exe" ./models fresh "$split" --space "$space"
  python "$here/evaluate.py" fresh "$split" --space "$space" --binary-sha256 "$binary" > "fresh/$split.jsonl"
done
```

## Next holdout (not run)

[holdout.json](holdout.json) locks 24 **issue** tasks from six other Python
repositories in ContextBench Verified. The allowlist excludes Click, Gin,
pytest, Requests and Flask. Within each listed repository sort
`original_inst_id` ascending, exclude problem statements matching the
case-insensitive safety regex, then take the first four distinct base commits.
The ID list is fixed. Do not replace failures, tune on these cases, or combine
them with trace tasks. Freeze the new candidate and comparator builds first.
Use only the problem statement for retrieval; score identical base snapshots,
eligibility, reader, encoder and rendered budgets. Report failures as zeros,
per-repository paired changes and the mean across repositories. A proposed
promotion threshold is +5 percentage points at 8k unseen-line recall,
no decline in 2k recall, precision or file Recall@20, and zero invalid citations
or scope leaks. Check latency and memory separately. This is a small gate,
not a significance claim; an independent same-agent, controlled-cost repair
test would still be needed.

The scripts are [MIT-licensed](../../LICENSE). Public datasets and snapshots
remain subject to their own [ARB data terms](https://huggingface.co/datasets/eyuansu71/agent_retrieval_bench/blob/5901e1ee3aff048290db72edf9c63bc498b79ea3/DATA_LICENSE.md),
[ContextBench card](https://huggingface.co/datasets/Contextbench/ContextBench)
and project licenses. This folder redistributes no source excerpts or traces
from the tasks.
