# Production source-window experiment

An offline benchmark client, **not a Vektor product feature**. It tests a rule chosen on already exposed examples: use short windows of production Python and include several non-overlapping spans from the issue vocabulary rather than requiring an example call. The original 15/30-line development result is not an independent transfer result. This client never receives tests, oracle targets, grader paths or fixing commits as routing inputs. It does not run target project code, perform repairs or alter the checkout.

## Frozen rules

- Physical windows of 24 lines, advanced 12 lines at a time, including short final windows. Skip tests/examples per pinned #55 path policy and files under a literal `docs` directory; read only eligible UTF-8 production `.py` via #55's hash- and revision-checked public-fixture reader. Refuse symlinks, dirty roots and unsupported ignore configurations. In scored runs intersect this set with the paths indexed by stock on the same checkout. This intersection matters: #55's heuristic is **not** Vektor’s native secret detector. A hidden dependency on either exclusion policy can limit recall.
- Tokenize ASCII alphanumeric words after lower-case-to-upper-case splitting, keep tokens longer than one character minus the #55 stoplist. BM25 has k1 1.2 and b 0.75, document frequency over all eligible windows, positive `log1p((N-df+0.5)/(df+0.5))` IDF, unique query terms, deterministic path/start/end tie-break. No learned parameters, expansion or gold-specific synonyms. No persistent index: the script scans each reviewed public fixture directly and refuses fixtures above 64 MiB production text or 100,000 windows. Do not infer native CPU speed, cold cost or latency from this script.
- Rank before deduplication: choose at most 30 windows greedily, suppressing any interval overlapping an already chosen window in the same file. Render current bytes with **the pinned #55 neutral cl100k_base whole-line renderer**; citations and separators count toward the same 2,000-token cap in every arm. Order and physical locations, not token-level padding, are compared. Neither tool-output tokens nor retrieval anchors are model-token expenditure or solved bugs.

### Arms

| Name | Input/order | Purpose |
|---|---|---|
| `stock` | Canonical native context from the clean base SHA and exact query, no reranking. | Unmodified product control. |
| `direct` | BM25 over **all** eligible native-indexed production windows, no stock prefix. | Frozen direct-source candidate. |
| `common_bm25` | Restrict the direct arm's positive-score windows to those overlapping a ranked native pre-assembly range; retain global production BM25 scores. | Compare order on an identical pool. |
| `common_stock` | The **same intersection** as common BM25, ordered by the earliest overlapping native chunk rank, then path/start/end. | Controls scope, scoring universe, windowing and packing. Unmatched windows excluded from both common arms; log overlap counts. This maps chunk rank, not a new native fine-grained score. |
| `mixed` | Keep up to 1,500 rendered tokens of stock, then spend the remaining budget on non-overlapping direct BM25 lines. Subtract all already-covered physical lines, including partial overlaps (with new citations charged). If no new source text fits, return full stock. | Practical bounded alternative, not an oracle union. Can lose useful stock tail whenever *some* new source fits. |
| `scoped_postfilter` | Take the already-rendered native packet; filter it to eligible production files with **no refill**, no fresh search and no extra hydration. | Counterfactual attribution only; do not confuse with native scoped MCP or production-only indexing. |

The native scoped-MCP comparator, if supported in the run, is supplied independently by the native runner. It filters a global result pool, with bounded widening when the pool is full and has no permitted path. A directory is not guaranteed to exactly represent the production-file manifest. It is not equivalent to a production-only native index.

A win confined to `direct` full pool but not the matched ordering comparison may reflect candidate availability. A matched-pool win can support choosing an ordering *under this window protocol*, not replacing native hybrid in general. Always report which existing evidence the mixed arm removed. A smaller packet with lower recall is not a product success.

## Reproduce

Use Python 3.12, Git, ripgrep, tiktoken 0.12.0 and a locally cached cl100k_base. Use the `benchmarks/example_pivot/` from public Git commit [fb4b5071](https://github.com/MachineLearning-Nerd/vektor/tree/fb4b50719974b41fe590288eaabea0d28deebf03/benchmarks/example_pivot) as `REF55`. The script verifies both dependency file hashes before importing them. Run on reviewed public fixtures only; the packets contain source and should remain scratch files.

```sh
export REF55=/path/to/vektor-pr55/benchmarks/example_pivot
python3 -B -m unittest -v test_source_windows
python3 -B source_windows.py --ref55 "$REF55" --repo "$PREFX_CHECKOUT" \
  --expected-head "$PREFX_SHA" --query "$ISSUE" --stock "$NATIVE_JSON" > "$RAW_ARMS"
```

Native JSON contains `status:"ok"`, case ID, commit, tree, exact query SHA-256 (UTF-8), native `blocks`, ordered pre-assembly source `trace` ranges, and `indexed_paths`. Grader must also match IDs, verify the complete set of required arm keys, and reject missing trace/manifest in official comparisons. Null native preview ranges cannot anchor a live-source window. Stock boundary whitespace trimming is accepted only by the pinned exact-source aligner; trimmed lines receive no exact-line credit. Running without `--stock` produces an unpaired diagnostic direct packet without the native-index manifest: do not score it as the paired transfer arm.

Frozen implementation SHA-256: `6aa11e19892ede5294f8ea8571336b4c9e051e3e2de02026c23801c53674c4b1`. Candidate widths, ranks, reserve, caps, tokenization, and fallback were fixed before inspecting the transfer labels or outcomes. Synthetic tests exercise deterministic ordering, physical-line deduplication including CRLF and embedded Unicode line separators, eligibility, exact budget, stale checkout, query-mismatch refusal, and preserving stock when the candidate fits no complete new source line.

