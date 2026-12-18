# Independent, frozen usage-location calibration

**Decision: do not promote this shortlist into Vektor.** The frozen three-owner menus never included the required owner. Smaller responses were not better evidence.

| Named-source tasks, 6 total | Complete tasks | Required lines shown verbatim | Summed tool-output tokens |
| --- | ---: | ---: | ---: |
| Three-owner menu, blinded choice + at most one read | 0/6 | 0/27 | 560 |
| Actual scoped ripgrep, blinded choice + at most one read | 6/6 | 27/27 | 2,855 |
| Stock native hybrid, one canonical rendered packet up to 2k | 6/6 | 27/27 | 11,975 |
| Stock hybrid 400 + one deterministic read (exploratory) | 4/6 | 18/27 | 3,875 |

These are **source-location** results, not bug fixes, billed model tokens, an end-to-end agent trial, a general benchmark ranking, or a head-to-head with Codanna. Both lexical lookup arms were explicitly handed one named dependency/event from each prompt. The one-call stock arm used full natural-language prompts with the default ranking. Its action count, representation and output-allocation strategy differ; all arms shared the 2k per-question tool-output ceiling. Repository/path setup and tool arguments are excluded from the table, not claimed free in a real model loop.

## Method

Six fresh questions were written from ordinary published Python behavior, two per package; the exact target function, path and line were never included in the question. They ask for a branch or operation, not merely a declaration. The evaluator authored/froze the prompts and required lines from the source *before seeing the prototype's output*. These are small hand-authored probes, **not previously unseen bug tickets**. HTTPX had also been used for an earlier, unrelated declaration-navigation experiment. Each fixture includes every shipped production `.py` file (17 in PyYAML 6.0.3, 23 in HTTPX 0.28.1, 3 in more-itertools 11.2.1), not the repositories' tests/docs/native extensions. Case IDs, prompts, source SHA-256s, controls and decision rule are in [freeze.json](freeze.json).

Two independent GPT‑6.2 Astra Ultra selectors each received one displayed menu per case, with alternating arm assignment, no answer key, no source lookup and no view of the other arm. The formats themselves are visually distinguishable. They could select at most one displayed item/anchor or abstain. Replies were frozen in [decisions.json](decisions.json). For both lookup arms: 400-token discovery, one optional ±16-line current-source read, and 2,000 `cl100k_base` output tokens total, counting returned line endings and JSON read fields. Prototype reads additionally stop at owner boundaries. `rg --no-config -n -H --sort path -F -w` was actually executed over each full reviewed manifest; it displayed the longest prefix of whole hit lines fitting its limit. Reads were credited only if the relevant content matched current source exactly and had the right file/lines. The first-order policy sanity check was 0/6 shortlist vs 1/6 ripgrep. Blind picks, not post-hoc oracle choices, are the headline.

In YAML, the pure loader case was skipped by the prototype, and the serializer owner was eligible but fifth in source order. In HTTPX both target modules were skipped. In more-itertools the correct owners ranked sixth and thirteenth. The adapter's conservative marker excluded seven benign published modules out of 43 (e.g., ordinary assignments to `key` / `auth`), while the native index processed all 43 with zero failures or secrets skipped. This implementation-level scope difference is part of the as-built result; do not weaken safety checks to optimize the benchmark. Within the three positive cases whose correct files were admissible, shortlist coverage was still 0/3. The blind selectors abstained on the ambiguous, absent-name and prose-only controls in both lexical arms; the explicit-name route refusing a prose-only request is **not** a retrieval success. Both native budgets returned nonempty packets for the first two controls, and neither recovered the positive gold for the prose-only counterpart. A nonempty packet is not a claim that a unique answer exists.

The unmodified native comparator was rebuilt from Vektor commit `dbfd9ae3cbf3760e4bd9e12d6bf825bdfd5cd0b4` (measured executable SHA‑256 `544208f6300edf0a5bf9db73f0d2893170790a20e4c902a9deed90184b86f68f`). Real local BGE‑small‑en‑v1.5 CPU indexing produced 381 YAML, 465 HTTPX and 267 more-itertools chunks/embeddings. Every packet was reviewed as `citation-lines-v1`; its canonical exact tokenizer count equaled the engine's report, and lines changed only by boundary whitespace were not counted as verbatim evidence. The native 400-token variant selected its first visible line with the whole identifier; it is **not** an independent blind chooser. Its follow-ups added no additional required lines. Development-only; full native receipts are in [stock-receipts.json](stock-receipts.json).

## Replay without a hosted model

Prerequisites: Git, ripgrep (measured 15.2.0), Python (measured 3.12.16), published wheels `PyYAML==6.0.3`, `httpx==0.28.1`, `more-itertools==11.2.1`, `tiktoken==0.12.0` and a locally cached cl100k vocabulary. No coding-model credentials are used. From this directory:

```sh
export VEKTOR_USAGE_WORK="$(mktemp -d)"
python replay.py prepare  # verifies all 43 hashes, copies source, creates isolated tracked manifests
python replay.py menu     # reconstructs both blinded prompt/menu packets
python replay.py score    # replays the committed choices and deterministic first choices
sha256sum "$VEKTOR_USAGE_WORK/raw.json"
```

The raw local replay contains public upstream source lines; the committed [results.json](results.json) contains only measurements, locations and hashes. Expected raw SHA‑256: `7534a9bf5812fffb928663486918f975832607960d8b0a0b1e97519fb6eee885`. For the optional stock replay set `SHORTLIST_STOCK` to the verified executable, set a fresh Vektor index root with the pinned local BGE assets, index the three generated fixture directories, then `python stock.py`. The stock receipt includes packet hashes; path ties and index insertion ordering can affect byte identity across fresh builds. Reruns on these exposed tasks diagnose infrastructure and must not be called fresh validation.
