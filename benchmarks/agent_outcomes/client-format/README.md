# Client context-format calibration

**Decision:** Serialize the rendered source blocks, not a truncated JSON response, in the benchmark's model-facing Vektor adapter. This is a client presentation fix on unchanged server ranking and packing. Keep structured diagnostics for the client; report index freshness and missing evidence separately. This experiment measured formatting, not whether an agent fixed a bug.

## Reproduced failure

At the same initial issue prompt from the attrs pilot, Vektor main (`dbfd9ae3cbf3760e4bd9e12d6bf825bdfd5cd0b4`) returned four cited records budgeted at **1,993 cl100k_base tokens** in rendered mode. The response in full JSON took **2,575 Qwen tokens**. The pilot sliced the JSON to 2,000 Qwen tokens and reproduced the saved first model-visible packet byte for byte. It left invalid JSON with one complete cited record (180 lines). Because source was serialized before the path/range fields, the model could also see some unlabeled text; the count here includes only fully attributed records.

| Same native response, different client presentation | Qwen tokens | Complete citation records | Cited source lines |
|---|---:|---:|---:|
| JSON sliced at the Qwen 2k cap | 2,000 | 1 | 180 |
| Canonical unrestricted rendering | 2,020 | 4 | 244 |
| Longest intact citation-record prefix | 1,848 | 2 | 220 |
| Same order, final record clipped only at complete source lines | 1,999 | 3 | 238 |

All 238 projected lines in the last row matched the snapshot exactly. The compact solution must **still count the agent's tokenizer**; even without JSON, all four records exceeded the Qwen cap. At 8k on the same prompt, clipped JSON supplied 685 fully attributed lines; complete-line format supplied 820 at 7,996 Qwen tokens.

Across 14 frozen response packets (seven per cap, from attrs, csv-core, and walkdir), legacy clipping produced invalid JSON on all 14. At the same Qwen caps, citation-preserving projection surfaced **1,654 vs 979 fully attributed lines** at 2k and **6,258 vs 4,472** at 8k. The same native chunks and ordering were used in each pair; no re-query, rerank or overlap suppression happened when comparing format choices. Of 7,912 retained lines, 7,764 matched the snapshot byte for byte under LF normalization. The other lines already differed in the native indexed responses; the projector never rewrites retained source text. Counts can include repeated/overlapping ranges, and they are **not relevance recall**.

Most importantly, neither exact initial packet contains the actual assignment at `src/attr/_make.py:2325`; this fix does not solve that localization miss. The model was never asked to generate a fix for this formatting calibration. Token counts here exclude the system prompt, wrapper, conversation history, cache, and model output. They are not all-task or provider-spend claims.

## Suggested client contract

1. Request `budget_mode: "rendered"`. Parse the structured response before forwarding content. Check `index_status` and handle uncitable results and actionable warnings separately; do not invent ranges for previews.
2. Project intact citation blocks as `file:start-end\nsource`, joined by two newlines, in the server's order. Price the exact outgoing model-visible observation with the **model's tokenizer**; subtract any surrounding framing from the tool's own cap if required.
3. If needed, keep the longest usable rank prefix. A final partial block may keep complete lines only; reprice with its new ending line. If no complete nonempty source line plus its citation header fits, return no source and an explicit budget status (itself within the cap). Don't route partial embedded JSON to the model. Don't change Vektor's ranking to compensate for serialization.
4. When comparing agent outcomes, provide equally citation-preserving adapters and match shell capability, total token budget, and model across arms. Changing one arm's serialization requires a new paired run, not overwriting the original result.

## Replay

`format-results.json` contains hashes and counts only. For source-level replay, run the pinned Vektor build with local BGE-small-v1.5 and archive structured `get_context_for_prompt` responses before forwarding them. The two exact-prompt requests use:

> In attrs 25.3.0, a caller can pass an explicit value for a positional field that has a default, yet __attrs_pre_init__ receives the default instead. A field with a factory similarly passes a sentinel instead of the explicitly supplied object. The resulting attributes themselves are set correctly. Fix this without breaking required or keyword-only fields.

Use `budget_mode: "rendered"` and `token_budget: 2000` or `8000` against attrs commit `3dca08ce5bbe673d7df25f44f3dda92505d1043d`. The capture was paired with the tokenizer embedded in `Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF` revision `f86cb2c1fa58255f8052cc32aeede1b7482d4361` Q4_K_M (SHA256 `cc324af070c2ecbfd324a30884d2f951a7ff756aba85cb811a6ec436933bb046`), using llama.cpp b6000 and only its loopback `/tokenize` endpoint (`add_special=false`, `parse_special=false`). Start the server with `--no-warmup`; no generation endpoint is used.

Run `python3 -B -m unittest -v test_format_ablation` offline. The replay CLI reads an input archive with the two result objects in `WORK/raw-exact/{2000,8000}.json`, checked-out fixture roots in `CANDIDATE/roots/`, and frozen `CANDIDATE/outputs/PROJECT-0-CAP.packets` objects containing `first` and `second` structured results. The saved Vektor pilot transcript can optionally be used to verify byte equality of the first 2k packet.

```sh
python3 -B format_ablation.py TOKENIZER_PORT --work WORK --candidate CANDIDATE --pilot PILOT
```

Keep the upstream source, native response bodies, and original transcripts local. They are not part of the report.
