# Issue discovery: development protocol v2

**Question.** When the issue names no Python file, does an independent whole-file
lexical lane plus best-per-file dense evidence improve localization over the same
reader given hybrid results? Is the gain really the retriever, or just the reader?

**Inputs.** Base Vektor 16d78dfbc12370c2ba6ec9d28b7a17a618dbe0c8, BGE-small-en-v1.5
ONNX CLS v1 (model and tokenizer pinned by ../symbol/bench.py).
[Official SWE-bench test split](https://huggingface.co/datasets/SWE-bench/SWE-bench/tree/c6fe717fd7a4c3ac1daa4055a4fd082c6a1d28a2)
SHA256 d4f5a245c75319fa8240c540674958c4d491e82edf274b144d43836bdcbc4567.
12 issues, three per bounded Python package, selected before reading patches.
Reject prior IDs and bases, the 24 locked ContextBench inputs including the
23 untouched cases, security topics, explicit .py filenames, traceback markers,
FAILED/pytest exception prefixes and blob/tree links. Keep 60–3000 characters.
Within each package take the first three by SHA256("vektor-unknown-v1:"+id).
Named APIs or module hints are allowed; this is **not** a no-identifier test.
No task code is executed. Index only .py implementation files under the
project package or src/package; omit test, vendor and bundled dependency trees.
Match archive commit and bytes, staged tree, full index status, every indexed
path+hash, and Codanna's corresponding copied input tree. No cross-task search.
This is a small, non-random convenience panel, not a leaderboard.

**Arms.** Inputs are unmodified issue text, no change metadata. Two model lanes
use search_code, top 64 hits, with the first occurrence per file. Common reader
features use deterministic token splitting, doubled title terms and BM25
(k1=1.2, b=.75); use individual declaration names, bodies and 32-line ranges.
The directory lists up to two nonoverlapping qualified names or ranges per
file for the first six files, max 20% of cap except a protected direct hit.
A fixed non-oracle policy requests entries in order while they fit.

1. Stock get_context_for_prompt, rendered mode, bypass_cache, defaults otherwise.
2. Ripgrep line-count ranking and Codanna v0.18.0 lexical search_symbols top 64:
   both take the first 64 unique normalized issue terms, not filenames. Codanna
   semantic search and file watching off; not a product-versus-product comparison.
3. Whole-file BM25 only and best-per-file semantic only.
4. Hybrid file order and **fixed equal RRF** of whole-file BM25 and best-per-file
   semantic (k=60, top 64 distinct files per lane). Both reserve the first
   fitting direct hybrid hit, exactly as a range. No other hit is protected.
5. Material alternative: independently rank declarations/windows and take first
   occurrence per file. This tests skipping dense and whole-file search altogether.
6. Additive fallback: keep every stock block exactly; try adding one non-overlapping
   declaration explicitly named in the issue, only if the leftover budget fits.

All directory arms share the same reader. Use Vektor's actual #27 MCP tool
for complete declarations, current staged source for exact line ranges.
Ambiguity, oversize and absence return no invented blocks. Reject file/range,
identity or line mismatches. Allow only indentation at stock's first and
trailing horizontal whitespace at last line to differ. No learned routing.

**Accounting.** At 2,000 and 8,000 cl100k_base tokens, charge the full displayed
directory and joined file:start-end plus source packet as separate calls;
for the additive control, charge original stock packet + directory + extra
declaration separately. No header discounts across calls. The adapter emits
one shortlist and one bounded read batch; not a new one-call MCP endpoint.
Count underlying RPC/CLI request and response tokens separately (JSON,
including duplicated structured payloads; argv and stdout for CLIs), exact
resolver calls and local range reads. These often exceed the displayed budget.
Charge captured channel costs per arm even if reused. Model elapsed times
by summing captured components; exclude index build, warm-ups, common file
staging and Codanna init; measure local catalog build when used. Contended
debug timings and modeled sums cannot establish a latency gate.

**Score.** Only after candidate, scorer and all blind records are frozen, join
the patch in a separate process. Gold proxy is unique nonblank deleted/replaced
preimage lines in Python implementation files in the package. Exclude lines
supplied in the issue after stripping display prefixes and whitespace. Check
every scored old line against its snapshot. Report pure insertion and
out-of-scope cases, never awarding insertion points as evidence. All tasks
count for attainable file coverage; only nonempty targets contribute to
line-recall and precision aggregates. Report task means within each project,
then mean across represented projects, pooled hits, files in first 5/20 and
actually read, gains/losses vs stock, cost, abstentions and validation failures.
File order for stock/slack is output order, not raw search recall. The
primary contrast is fusion minus hybrid with matched reader; development
signal only if 8k project-macro recall rises by >=5 pp, wins in >=3 projects,
no loss of 2k recall, precision or file recall@20, no displaced protected
hit, unsafe citation or overrun. Promotion would additionally require a fresh,
independent panel, matched warm p95 within 20%, and end-to-end coding tests.
This study never establishes default changes, test success or paid parity.


**Pre-score correction.** The v1 blind capture was invalidated by an
independent coordinate audit: a terminal LF could add a phantom blank
line to local range citations. No labels had been joined. v2 freezes
the same inputs, methods and gates; only LF/CRLF handling in the
reader and scorer changes, with new tests. Recollect every arm.
