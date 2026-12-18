# Metered serial repair pilot: no winner

On one public [attrs #1427](https://github.com/python-attrs/attrs/issues/1427) defect, none of the three arms produced a valid fix at either budget. Zero fixes is not a token-efficiency tie or win. This is a runner/scoring calibration and a diagnostic for the next trial, not an estimate of general retrieval or downstream repair quality.

| Arm | 2k retrieval limit: total model tokens | 8k retrieval limit: total model tokens | Patch outcome |
|---|---:|---:|---|
| Vektor at dbfd9ae | 17,479 | 16,855 | No patch; the next full prompt and reserve could not fit under 20k |
| Codanna v0.18.0 | 17,825 | 17,825 | Same syntactically invalid patch at both budgets; 0/3 targets, 0/6 controls |
| No engine | 13,769 | 13,769 | Same syntactically invalid patch at both budgets; 0/3 targets, 0/6 controls |

41 distinct responses, 97,522 actual input + output tokens. Independent audit matched all runtime inputs to rendered-prompt tokenizations. This is one bug in two conditions, not two independent tasks. The unmodified source failed 3/3 targets and passed 6/6 controls; the independent grader accepted all nine on the production-only upstream reference. No submitted patch preserves the controls; no-patch grades are absent rather than fabricated.

The serial matrix reran **every** cell after a separate concurrent pilot lost requests to local process failures. The interrupted matrix is not used for scoring. At each budget the 1.5B Qwen2.5-Coder-Instruct Q4_K_M model ran locally with llama.cpp b6000, using the same cumulative 20,000 tokens and eight model calls, fresh dialogs, disabled prefix-cache reuse, and common bounded grep/read plus a single terminal patch submission. This narrow scaffold does not model iterative edit/test/retry or unrestricted shell use. The 2k and 8k limits are upper bounds on each retrieval packet; the realized first packet differs by arm. The plain arm seeded issue-visible grep, while the engine arms seeded native retrieval. This compares those whole tool policies; it does not isolate just a ranker or match the number of source lines. Both Codanna and plain first packets were under 1,000 model tokens. None of the six model-visible transcripts surfaced the causal assignment.

## Correct-file capability check

On a separate public attrs #1664 defect, the agent received the entire correct file and the names of the affected exports. Two submission formats (line edits or complete-file response) were tested with byte-identical paired prompts on the 1.5B model and a verified 3B Qwen2.5-Coder-Instruct Q4_K_M model. The 1.5B runs used 717 and 439 tokens; the 3B runs used 735 and 727. **None solved the bug.** The 3B line-edit response deleted needed source; the whole-file response reproduced the buggy file unchanged. The production reference passed all three target and three preservation checks. See the [capability receipt](pilot-normalized/capability-calibration.json). This indicates that the tested local models and constrained scaffold are not a suitable judge yet; it is not a verdict on the model family, the context engines or different agent scaffolds.

## Why the next trial should change the harness

- [Use the model tokenizer and intact citations](client-format/README.md). The initial raw JSON clipping undercounted usable citations. At the same real 2k model cap, complete-line output preserved 238 vs. 180 fully cited source lines on the same ranked Vektor result. It did not recover the missing causal line.
- [Reserve a final edit turn](reservation/README.md). Replaying both serial Vektor traces shows that switching turn 7 (2k) or turn 2 (8k) from exploration to submission would leave the full 700-token output allowance at each cap. The original next prompt alone would exceed 20k. This is an opportunity to submit, not a predicted patch or a solve.
- Validate model capability on independent, correct-file controls before scaling up. Use a fresh matched paired run to measure the adapter and guard together; never revise the frozen score.

Reproduce the normalized arithmetic, not the model prompts, from the committed source-free files:

    python3 scorer/outcome.py pilot-normalized/plan.json pilot-normalized/runs.jsonl

See [the prospective confirmatory protocol](PROTOCOL.md) before claiming Vektor superiority. Original prompts/transcripts, third-party source trees and patches are not included here.
