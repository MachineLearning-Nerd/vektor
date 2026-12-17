# Traceback call links: development checks

**Keep this opt-in.** The candidate adds evidence in some isolated frames,
but abstains on every unmodified ARB report. A simple import reader finds
more declarations on some slices but also links two shadowed names incorrectly.
No coding agent ran, no issue was repaired, and no default change is justified.

All arms use identical static Python trees, inputs and cumulative **2,000**
and **8,000** rendered-token caps. The packets were identical between caps.
Numbers below are **complete target** counts, not percentages of bugs fixed.

| Separate cohort | N | Stock | Literal + #27 | Opt-in | Opt-in target lines / target total |
|---|---:|---:|---:|---:|---:|
| SWE masked callee, original line numbers | 16 | 0 | 1 | 2 | 101 / 148 |
| Same 16, unique-line realignment diagnostic | 16 | 0 | 7 | 6 | 295 / 561 |
| Additional source-confirmed static imports | 6 | 0 | 6 | 3 | 138 / 157 |
| ARB original failure excerpts, additional Click | 20 | 0 | 0 | 0 | 0 / 798 |
| ARB familiar probes, six Click + one pytest | 7 | 0 | 0 | 0 | 0 / 470 |
| Authored positive controls | 4 | 0 | 3 | 4 | 12 / 12 |
| Authored negative controls: **false links** | 16 | 0 | 2 | 0 | n/a |

[Results](results.json) include per-arm calls, distinct returned lines, file
hits, status counts, rendered tokens, transport counts and context digests.
For example the 16 original-line probes cost 283 / 1,522 / 1,763 cited
tokens respectively across the cohort. More recall here also costs more.
No default response differed, no baseline evidence was displaced, and
no invalid citations, scope failures, timeouts or cap violations were
detected across 170 paired checks (including repeated inputs and caps).

## What this measures

* **Stock** is get_context_for_error on Vektor 16d78df. **Literal** adds at
  most one resolve_python_symbol call to that same response. Its local
  CPython AST reader sees the current file at the one reported frame, looks
  for one call and an unconditional top-level import, and checks root/src or
  package-relative paths. It is not given grader paths. It does not resolve
  re-exports or protect against shadowing. **Opt-in** uses resolve_calls on
  the candidate. Its default-off structured response must equal stock.
* **Masked-callee traceback localization** is an artificial task based on
  pre-existing SWE-bench test issue reports. Only one normalized caller frame
  and its originally reported source line reach the tool, not the next frame,
  solution patch or tests. Selection in query.py prefers bare calls whose
  visible text contains the next frame's function name across files. This
  enriches the sample for plausible links. Paths are mapped to repo-relative
  package names. The strict oracle requires both lines to match the pre-fix
  source in the corresponding named functions. Targets include decorators.
  Only four pairs matched exactly; ten caller lines drifted, and two more
  had a moved hidden line. Unverifiable cases remain in the 16, with no line
  target or completion credit. One opt-in and one literal link matched a
  uniquely moved hidden frame; neither earns strict credit. Strict wins
  were Django and Pylint. The second row independently realigns a moved line
  only when the exact text occurs uniquely in a same-named function, yielding
  13 gradeable pairs. This is an offline diagnostic, not a product feature.
* **Additional static imports** are separate, not runtime-dispatch labels.
  After freezing the candidate, 59 other reports across the four SWE dev
  repositories supplied 100 distinct caller-file probes (five unavailable).
  Require source text at the reported line in the named function, one direct
  call there and a matching repo-local from-import. Seven issues matched;
  one duplicated the original Pylint call text. The remaining six in Django
  and xarray were fixed before running. fresh.json stores grader metadata;
  fresh.py reconstructs the caller from issue text, checks the source hash
  and grades the top-level declaration. The import-based eligibility rule
  favors the literal reader. Do not pool these six with runtime pairs.
* **Native** uses all 27 Python Agent Retrieval Bench v2 failure excerpts
  unchanged, not commands, and targets the supplied root-cause spans, not
  necessarily the next call. Exclude target lines explicitly cited or whose
  stripped text appears in the report. Targets stay grader-side. No ARB
  result here is an official benchmark score. Controls are synthetic.
* Reported SWE anchors do not count toward retrieved lines. Cumulative caps
  count cl100k_base over file:range, newline and source, with two newlines
  between citations. Wire request/reply counts, including envelopes, are
  separate. Costs for the literal arm include both calls but not local AST
  processing. Responses are checked against the source, including call-path
  spans. Never infer latency or client billing from these totals.

## Reproduce

Use Python 3.12, GNU tar with zstd, curl, duckdb==1.4.4 and tiktoken==0.12.0.
Build the stock and candidate debug binaries separately with Cargo locked.
Set STOCK and CANDIDATE to their absolute paths. Set MODELS and
LD_LIBRARY_PATH per the [symbol harness](../symbol/README.md) (pinned BGE
small and matching ONNX runtime). No indexing or model inference is needed.
From the checkout root, in a fresh environment with assertions enabled:

```bash
set -eu
export REPO="$PWD"
h="$REPO/benchmarks/traceback"
cd "$(mktemp -d)"
cp "$h"/{panel,native,fresh}.json .
export ARB="$PWD/arb.tar.zst"
curl -fsSL -o test.parquet https://huggingface.co/datasets/SWE-bench/SWE-bench/resolve/c6fe717fd7a4c3ac1daa4055a4fd082c6a1d28a2/data/test-00000-of-00001.parquet
curl -fsSL -o "$ARB" https://huggingface.co/datasets/eyuansu71/agent_retrieval_bench/resolve/5901e1ee3aff048290db72edf9c63bc498b79ea3/releases/v2_trace2code/agent_retrieval_bench_v2_trace2code.tar.zst
python "$h/fetch.py" dev
python "$h/fetch.py" fresh
python "$h/native.py" fetch
for split in dev fresh native control; do
  python "$h/bench_trace.py" "$STOCK" "$CANDIDATE" "$split" "$split.jsonl"
done
python "$h/summary.py" *.jsonl > replay.json
```

The harness reads pinned archives as data only. It retains regular Python
files and ignore files under the safe path and size rules in fetch.py,
not full working checkouts. Archive and universe digests are pinned. Never
execute downloaded code. The separate 24 reserved SWE tasks are not scored;
the 24 existing ContextBench IDs and base commits are excluded. Binary
hashes and transport counts can vary with builds, paths and timings.
Compare status, context digest, evidence and budget counts.
