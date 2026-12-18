# Decision: keep the example-to-source pivot out of Vektor’s runtime

On 12 pre-fix bugs from four Python projects, the proposed ranker found a verifiable project implementation on **3/12** cases. Those three reads covered **0/30** graded changed-source lines; the other nine abstained. With fallback charged inside the same 2,000-token cap, the pivot retrieved **exactly the same five anchors as stock Vektor**. So did the simpler ripgrep control at a lower tool-output token count. **Do not ship the prototype or claim a repair-efficiency improvement.**

| Frozen arm | Stock fallbacks | Exact changed lines / 30 | Complete cases / 12 | Total rendered output tokens |
|---|---:|---:|---:|---:|
| Stock Vektor, native local BGE | — | 5 | 2 | 23,965 |
| Behavior-ranked example → verified source | 9 | 5 | 2 | 18,241 |
| Literal ripgrep ranking → same verified reader | 6 | 5 | 2 | 13,030 |
| Same supporting example, no source follow-through; identical gate | 9 | 5 | 2 | 17,916 |
| Standalone example without fallback on a found example | 0 | 0 | 0 | 1,885 |

The two complete cases were ex01 (four lines) and ex04 (one line). All five hits in both pivot and lexical arms came from fallback. Versus stock, the pivot won/tied/lost **0/12/0** cases on both line coverage and complete locations. It gained no anchor, and displaced none. Its 23.9% shorter rendered packets are **not** a token-efficiency win: it omitted source on cases where stock also missed the anchors, both cheaper controls tied it, and no agent edited a file. A neutral serialized query adds 373 tokens across the 12 cases to *each* single-request arm; neither number represents model input/output totals, cached-input cost or billing. Full JSON-RPC counts are recorded separately.

Two of the three successful pivot reads reached the right file but not the graded lines. On one inflection task the read ended at line 2,111; the previous implementation changed at 3,001–3,003. The third reached the wrong module. In a [posthoc gate audit](gate-audit.json), five of the nine abstentions had no recognized calls in the selected examples; four had candidate calls but none resolved. Treat these as failure categories on exposed cases, not instructions to tune on them.

**What was verified:** all 12 untouched Git roots matched their frozen commit and tree. Real Vektor indexed 780 files across the 12 cold case runs, produced 10,420 embeddings, recorded zero indexing failures and two file skips by its existing secret filter. Every native packet was independently retokenized with cl100k and compared against source: no substantive mismatch, 21 blocks with trimmed boundary whitespace. The scorer credited only exact lines. Six repeated warm packets were byte-identical with no re-embedding.

**Limits:** this is a small human-curated Python-only localization screen, using prose paraphrases and old-side patch lines, not "source sufficient to fix" annotations. Documents/tests necessarily score zero for implementation-line coverage by themselves; that does not prove they contain no useful behavioral information. These results neither establish noninferiority nor rule out other use of examples. No repair model, hidden tests, customer repositories, or paid runs were used.

[Protocol and reproduction](PROTOCOL.md) · [Frozen queries](queries.json) · [Grader anchors](anchors.json) · [Arm summary](summary.json) · [Source-free per-case receipts](receipts.json) · [Native run audit](native_receipts.json).
