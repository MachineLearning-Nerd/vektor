# Source windows do not improve fresh issue localization

**Decision: keep both new retrieval routes out of Vektor’s default path.** On 12 curated prose-only bugs from four independent projects not in the preceding 12-case screen, neither direct production BM25 nor a fixed native-prefix-plus-BM25 packet contributed one new changed-source line over stock. Neither cleared the [frozen screen gate](FREEZE.md). This does not invalidate the earlier development observation of 15/30 lines versus 5/30 stock; it shows the observation did **not** transfer here. No code was repaired and no model-token expenditure was measured.

Each task used a full pinned pre-fix checkout, a real local BGE native index and the same 2,000 **maximum** cl100k rendered tokens including citations. The denominator is 36 old, nonblank, noncomment-only source lines across 12 fixes, not inserted code, sufficiency for a fix or unique bug causes. “Complete” means all such old lines for a case. Actual packet lengths vary; they are not equalized by padding. [Reproduce](REPLAY.md) · [arm definitions](../METHOD.md) · [source-free per-case receipts](case_receipts.jsonl) · [per-repository aggregates](summary.json).

| Arm | Exact lines | Any / complete cases | Actual rendered tokens (sum) | Added / lost vs stock | Cases better / tie / worse | Net-positive repos | Stock-complete cases lost |
|---|---:|---:|---:|---:|---:|---:|---:|
| stock | 13 | 6 / 5 | 22,358 | 0 / 0 | 0 / 12 / 0 | 0 | 0 |
| native_scope | 13 | 6 / 5 | 19,703 | 0 / 0 | 0 / 12 / 0 | 0 | 0 |
| scoped_postfilter | 11 | 5 / 5 | 3,362 | 0 / 2 | 0 / 11 / 1 | 0 | 0 |
| direct | 11 | 5 / 5 | 22,392 | 0 / 2 | 0 / 11 / 1 | 0 | 0 |
| mixed | 12 | 5 / 4 | 23,718 | 0 / 1 | 0 / 11 / 1 | 0 | 1 |
| common_stock | 11 | 5 / 5 | 23,245 | 0 / 2 | 0 / 11 / 1 | 0 | 0 |
| common_bm25 | 11 | 5 / 5 | 22,390 | 0 / 2 | 0 / 11 / 1 | 0 | 0 |

| Case | Gold | Stock | Scope | Direct | Mixed | Common native order | Common BM25 order | New / lost (direct) | New / lost (mixed) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| t01 | 4 | 2 | 2 | 0 | 2 | 0 | 0 | 0 / 2 | 0 / 0 |
| t02 | 5 | 0 | 0 | 0 | 0 | 0 | 0 | 0 / 0 | 0 / 0 |
| t03 | 12 | 0 | 0 | 0 | 0 | 0 | 0 | 0 / 0 | 0 / 0 |
| t04 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 / 0 | 0 / 0 |
| t05 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 / 0 | 0 / 0 |
| t06 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 / 0 | 0 / 0 |
| t07 | 1 | 1 | 1 | 1 | 0 | 1 | 1 | 0 / 0 | 0 / 1 |
| t08 | 3 | 3 | 3 | 3 | 3 | 3 | 3 | 0 / 0 | 0 / 0 |
| t09 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 / 0 | 0 / 0 |
| t10 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | 0 / 0 | 0 / 0 |
| t11 | 2 | 2 | 2 | 2 | 2 | 2 | 2 | 0 / 0 | 0 / 0 |
| t12 | 4 | 4 | 4 | 4 | 4 | 4 | 4 | 0 / 0 | 0 / 0 |

## What happened

1. **A policy/coverage miss is not a ranking miss.** All 36 markers were in native-indexed paths. The inherited fixture reader’s broad secret-pattern check rejected the entire target files for t01–03 (semver, 21 lines), t05 and t06 (tomlkit, one each): 23/36 markers across five checkouts unavailable to direct windows *before ranking*. None were excluded for size or binary encoding. This is a mismatch in reader policies, not a suggestion that these repositories contain credentials, and not permission to bypass either check. Of the other 13 markers, stock and direct returned the same 11; mixed returned ten. Stock additionally retrieved two outside this shared eligibility on t01. Do not present 11/13 as the overall score.
2. **Reordering the same windows added nothing.** Across the 12 revisions, 519 of 537 lexical-positive windows overlapped at least one grounded native pre-assembly range. All 13 eligible gold markers had some positive-scoring window in the intersection, but its two orders returned exactly the same 11. On the two remaining reachable misses, the first positive window covering the marked line ranked 52nd (tomlkit t04) and 12th (Blinker t09) in direct BM25 *before* nonoverlap and token packing. This identifies a ranking/packing opportunity without claiming a fix.
3. **Splitting the budget can discard evidence both parents found.** In t07, stock and direct independently included the sole marker `src/blinker/base.py:406`; the 1,500-token stock prefix plus deduplicated lexical fill omitted it. Mixed added no marker anywhere and used 1,360 more rendered tokens overall than stock. The only other observed lost markers were `src/semver/version.py:188–189` on t01 in direct, postfilter and both common-order arms. There were no offsetting newly gained fixes.
4. **The useful control was existing native scope, not a new ranking feature.** With the correct package root predeclared independently from the gold file and `include_docs=false`, stock’s *exact* 13 lines and all five complete cases were reproduced at 19,703 rather than 22,358 rendered tokens (2,655 fewer, 11.9%). Packets got smaller in six cases, tied in two and grew in four. Case t04 illustrates why the ceiling is not spend: 391 tokens global versus 25 scoped, neither with any marker. The scoped arm uses extra package-root knowledge and the combined effect of path and docs filters. It is not automatic repo-wide routing, does not measure total agent cost, and does not prove fewer tokens for successful repairs.

Use stock by default. For a caller that already knows the package, evaluate the existing scoped query before building an automatic router. To test a new production source reader, start a **different, frozen** hypothesis using immutable source evidence already approved by the real product policy, not a relaxation of the research safety filter. Compare with native scope and explicit abstention on fresh, repository-disjoint tasks including mixed code/docs, ambiguous roots and no-answer cases. A downstream repair claim still needs the same coding agent and tests at equal total spend.

The four projects are small and each is repeated three times. Prompts are evaluator-authored symptom paraphrases selected from public bug fixes, not an independent random workload; fixes differ in size. No confidence interval, across-language generalization or product guarantee is implied. We recorded all 84 case/arm packets, including zero-hit cases, and an independent verifier reproduced exact marker sets and rendered counts from the Git bytes.
