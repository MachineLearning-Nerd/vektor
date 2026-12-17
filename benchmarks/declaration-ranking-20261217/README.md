# A declaration rank change did not transfer

Keep #44 and the ranking experiment out of the default path. The ranking change recovered five annotated lines on one Vektor development question, but changed no packet on either independent Rust slice. On Difftastic at 8k, #44 itself lost two lines that main returned.

## What the paired runs returned

A is [main at `88784fcb`](https://github.com/MachineLearning-Nerd/vektor/tree/88784fcb7a298e19f4b905be8ee5fa33f0c3c73e). B adds [#44 at `aea8b1a3`](https://github.com/MachineLearning-Nerd/vektor/commit/aea8b1a360b3bf2faf73954e1e43703931926f85). C adds one frozen selection change to B. It can move one small declaration that passed the relevance cutoff after an already-cited snippet uses two of its members. It does not add candidates or change the packer, token budget, or index.

| Annotated target lines | Rendered tokens | A | B | C |
| --- | ---: | ---: | ---: | ---: |
| Original Vektor, Go, and Requests | 2,000 | 14/53 | 27/53 | 32/53 |
| Original Vektor, Go, and Requests | 8,000 | 20/53 | 45/53 | 45/53 |
| Independent Serde | 2,000 | 0/13 | 13/13 | 13/13 |
| Independent Serde | 8,000 | 0/13 | 13/13 | 13/13 |
| Supplementary independent Difftastic | 2,000 | 0/23 | 0/23 | 0/23 |
| Supplementary independent Difftastic | 8,000 | 8/23 | 6/23 | 6/23 |

C changed only the 2k `vp1` packet, from 6/11 to 11/11. The other 39 of 40 original case-budget packets and all 10 supplementary packets were byte-identical to B. There were no B-to-C annotated line losses. Across Vektor, Go, Requests, and Serde, all arms returned 53/62 ordinary lines at 2k and 59/62 at 8k. On Difftastic the corresponding counts were 0/20 and 20/20. The known-unanswerable questions still returned nonempty packets.

The predeclared test required C to add new 2k evidence on Serde. B already found all 13 target lines there. An independent reviewer then froze Difftastic without changing C. That second panel had room to improve, but did not. It does not replace the first gate.

## Why the lines did not reach the packet

- **Vektor `vp1`.** The added `GapReason` declaration (lines 67–72) ranks seventh in dense search but does not match the keyword channel. Fusion moves it to rank 36. Scope, relevance filtering, and deduplication retain it. The baseline packer reaches it at 8k but not 2k.
- **Vektor `vp2`.** `ContextChunk` and `ChunkSource` rank 70th and 71st after fusion. Their normalized scores are 0.429 and 0.425, below the 0.50 cutoff. Neither remains for the packer to reorder.
- **Difftastic `tp2`.** Both A and B retrieve the same `split_unchanged` chunk and keep it through filtering and deduplication. Its dense and keyword ranks move from 17 and 56 to 18 and 58. Its prepack rank moves from 24 to 25. At 8k, A fits `unchanged.rs:40–64` and B clips the packet's copy to `40–44`. The first loss of lines 59 and 64 is in rendered packing, not index coverage or filtering.

## Replay and limits

[Results and manifests](results.json) contain the per-case scores, source hashes, exact candidate identifiers, clean timings, and probe ledgers. The ledgers come from the same local BGE-small-en-v1.5 CLS index and ordinary MCP path as the compared packets. Unmodified and traced builds agreed on ordered citation bytes and rendered token counts on all eight Vektor diagnostic calls and all four Difftastic diagnostic calls.

The primary run used 20 questions and five alternating passes. The supplementary Difftastic run used a single pass and does not support a warm-latency estimate. At 8k on the primary panel, warm cached p95 was 579 ms for B and 688 ms for C; warm bypass p95 was 598 ms and 692 ms. These are nearest-rank p95s of the two-observation medians per question. The quiet Serde repeat supplied timing only after packet parity checks. The sample is too small for a general performance claim. The scoring checks report boundary-whitespace trims separately from range, token, and scope errors.

To rerun the Vektor trace, build A and B without the probe, then build traced copies with [`trace.patch`](trace.patch) applied to disposable worktrees. The probe logs excerpts to stderr, so use it only against the pinned public corpus. Stage and index the Vektor slice using the [original benchmark instructions](../paired-declarations-20261217/README.md). Give each traced binary the same index as its unmodified counterpart. With a prepopulated local `TIKTOKEN_CACHE_DIR`, run:

```sh
python replay.py --corpus "$WORK/corpus/V" --models "$VEKTOR_BENCH_MODELS" \
  --a "$A" "$TRACE_A" "$CONFIG_A" --b "$B" "$TRACE_B" "$CONFIG_B" \
  --out "$WORK/ranking-trace.json"
```

These small source slices measure retrieved evidence, not coding-agent success or general retrieval quality.
