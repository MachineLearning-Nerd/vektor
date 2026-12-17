# Unknown file: where retrieval lost the evidence

**Do not ship this fusion rule.** Whole-file BM25 put all **23/23** touched
in-package files in its first 20, but at 8k the reader showed source from
only **15/23**, recovering **49/136** changed lines. This is not a universal
100% file score. Three Requests snapshots have only 14 files each. A file
on the list is neither a file read nor the right line in that file.

The primary comparison holds the reader and first fitting direct hybrid
hit fixed. Switching from hybrid file order to whole-file BM25 + best
semantic hit per file lost eight Flask lines and gained one Pylint line
at 8k. It changed no other task's hit count. At 2k it only lost the eight
Flask lines. Relative to stock, fusion won one and lost five of the ten
line-scored cases at 8k. [Protocol](PROTOCOL.md) · [per-task scores](scores.csv)

## What was measured

Twelve distinct pre-fix Python **package** snapshots, three each from Flask,
Requests, Seaborn and Pylint. The issue text included no explicit Python file
or useful traceback; some issues named APIs or modules. This development
panel is a small, bounded convenience sample, not all of SWE-bench.
The separate 23 reserved ContextBench cases remain unscored.

All 12 count for files. Flask 4935 and Seaborn 2853 were insertions only:
there were no replaced lines to retrieve. For the other ten we scored a
**localization proxy**, not correctness: 258 removed/replaced old lines
minus 115 outside the staged scope (14 files in Requests 2678), six blanks,
and one already supplied by the issue. We did not reward neighboring lines
for pure insertions. A useful caller can score zero. Line recall and
precision average tasks within project, then projects equally. Precision
uses distinct nonblank lines read. Pooled hits weight larger patches more.

| Arm | 2k recall · hits/136 | 8k recall · hits/136 | File candidates @20 /23 | Touched files read 2k · 8k /23 | 8k precision |
|---|---:|---:|---:|---:|---:|
| Native Vektor | 20.21% · 11 | **49.41% · 72** | n/a | 13 · 18 | 1.123% |
| ripgrep + reader | 0.28% · 1 | 19.85% · 40 | 20 | 10 · 13 | 0.734% |
| Codanna symbols + reader | 11.93% · 18 | 18.37% · 38 | 19 | 11 · 13 | 1.020% |
| Whole-file BM25 + reader | 17.99% · 11 | 36.52% · 49 | 23 | 14 · 15 | 0.904% |
| Dense files + reader | 16.67% · 9 | 38.79% · 57 | 21 | 11 · 15 | 1.548% |
| Hybrid order + reader | 19.98% · 18 | 35.66% · 54 | 22 | 13 · 16 | 1.188% |
| Fixed fusion + reader | 17.71% · 10 | 34.43% · 47 | 21 | 11 · 15 | 0.832% |
| Regions first + reader | 17.71% · 10 | 30.06% · 35 | 23 | 14 · 18 | 0.903% |
| Stock + spare-budget append | 20.21% · 11 | 49.41% · 72 | n/a | 13 · 18 | 1.117% |

At 8k the primary contrast was **−1.23 percentage points**, not the required
+5. Only one of four projects improved, not three. Omitting one project
at a time moves the contrast from −3.03 to +1.39 points. Precision,
2k recall and file recall@20 also fell. The additive control preserved
stock evidence but added 328 visible tokens across 12 tasks for zero
extra target lines. No promotion, dispatch rule, or storage change.

The candidate columns use *pre-read file order*. The direct hybrid rescue
is a separate path into the packet. For stock and append, first5/first20
in the CSV are **delivered** order, not their internal rank pools.
Codanna used pinned lexical search_symbols, not its semantic search.
The shared Python reader is not Codanna's own reading policy. This is
not a tool ranking, a paid comparison or a coding-agent success test.

## Costs and checks

Totals over 12 tasks. **Visible** = displayed directory + cited packet,
counted independently. **Wire** = local MCP JSON-RPC requests/responses
and CLI argv/stdout, including large internal search replies. These are
not billable LLM tokens; the 2k/8k caps do **not** apply to wire traffic.
The batch reader makes individual #27 calls for complete declarations
and local file reads for ranges. It is not a single new MCP endpoint.

| Arm | Visible 2k · 8k | Wire 2k · 8k | CLI/RPC calls 2k · 8k | Local ranges 2k · 8k |
|---|---:|---:|---:|---:|
| Native | 23,946 · 91,395 | 71,344 · 250,731 | 12 · 12 | 0 · 0 |
| ripgrep | 23,320 · 71,267 | 40,207 · 135,701 | 35 · 58 | 46 · 83 |
| Codanna | 23,003 · 67,421 | 150,919 · 242,693 | 42 · 74 | 39 · 80 |
| BM25 | 22,927 · 75,766 | 29,139 · 147,253 | 26 · 45 | 44 · 70 |
| Dense | 22,666 · 61,894 | 739,904 · 822,126 | 41 · 70 | 43 · 77 |
| Hybrid | 23,085 · 63,569 | 798,848 · 882,798 | 32 · 64 | 50 · 88 |
| Fusion | 23,125 · 69,151 | 1,507,574 · 1,599,440 | 44 · 75 | 45 · 91 |
| Regions | 22,883 · 66,170 | 32,746 · 122,184 | 25 · 50 | 41 · 76 |
| Append | 23,946 · 91,723 | 71,344 · 252,138 | 12 · 14 | 0 · 0 |

Search replies include snippets and redundant serialized fields. Returning
**references** internally merits testing; lower wire cost alone would
not establish better localization. Timing in the CSV is modeled from
components under shared CPU load, not independently timed warm p95.

* 695 staged file instances, 9,096 chunks. Zero failed files or secret
  skips in completed scans. A compute interruption required resuming two
  incomplete indexes; every staged file hash and indexed state was checked.
* The discarded v1 blind run had 55/2,020 citations ending one line too
  late in local range arms. A trailing LF is not an extra source line.
  No patches were scored. New tests cover empty files, blank final lines,
  CRLF, bare CR, Unicode separators and no terminal newline. All arms were
  captured again from the same immutable inputs under the v2 freeze.
* v2: 216/216 outcomes, 2,020 valid coordinates, no over-budget packet
  or unresolved selected declaration. Audited native bytes (including
  mixed indentation), exact range bodies, logged directory costs,
  24/24 protected pairs and 24/24 preserved stock packets.
  Live checks verify against the staged snapshots, not concurrent edits.
* **Next test:** on new package-disjoint development tasks, keep the stock
  candidates fixed. Separate failures where a file was never shortlisted,
  never opened, the target fell outside the chosen range, or the packer
  evicted it. Test a compact within-file reader against stock and a
  matched non-fused reader. Do not tune on these 12 or open the reserves.

## Reproduce

The checked-in [receipts](records/) contain only IDs, ranks, source
coordinates, hashes and counts, not issue text, package bodies or patches.
Use a fresh copy of this checkout, Python 3.12, tiktoken 0.12.0, DuckDB
1.4.4 and curl. Work in a trusted empty staging area, never an arbitrary
checkout: this fixture driver is not a live repository reader. It downloads
the pinned archives and extracts bounded Python source as data only.

```bash
cd benchmarks/discovery
unset DEVELOP
sha256sum --check freeze.sha256
python -m unittest
export PARQUET="$PWD/test.parquet"
curl -fL https://huggingface.co/datasets/SWE-bench/SWE-bench/resolve/c6fe717fd7a4c3ac1daa4055a4fd082c6a1d28a2/data/test-00000-of-00001.parquet -o "$PARQUET"
python stage.py
cp -r records runs     # only when runs does not exist
sha256sum --check captures.sha256
python audit.py
python score.py reproduced.csv
cmp scores.csv reproduced.csv
```

For a fresh live capture, use a **second** clean copy without runs, set
PARQUET as above, install ripgrep 15.2.0 and point STOCK at a separate
`cargo build --locked --bin vektor` from
[16d78df](https://github.com/MachineLearning-Nerd/vektor/tree/16d78dfbc12370c2ba6ec9d28b7a17a618dbe0c8).
Use the [BGE CLS assets](../symbol/README.md) and verified official
[Codanna 0.18.0 Linux x64 release](https://github.com/bartolli/codanna/releases/tag/v0.18.0)
(archive SHA256 c9c88a2ffc4f7dda6acea9eb6296304d60109abfc82caf5a8856598bb1062a4f).
The helper checks the unpacked executable. Use local absolute paths.

```bash
export STOCK=/path/to/vektor CODANNA=/path/to/codanna
export MODELS=/path/to/models LD_LIBRARY_PATH=/path/to/onnxruntime/lib
unset DEVELOP
sha256sum --check freeze.sha256
python stage.py index
python run.py
sha256sum runs/*.json > local-captures.sha256  # freeze before scoring
python audit.py
python score.py local.csv
```

Live runs may differ in timing, rank ties, absolute path token costs
and binary identity. The printed gains_repos compares against hybrid;
tasks_up/tasks_down compare against native stock.
