# Vektor repair-efficiency research

**Decision:** no runtime or default change. Trial whole-chunk follow-up reuse with a metered agent before considering promotion. Keep current exact-symbol and source tools rather than adding another body-reader endpoint from these data.

## Metered repair pilot

[Read the complete serial results](PILOT.md). Vektor, Codanna and a plain agent each solved **0/1** on the same public attrs defect at both budgets; there is no repair or efficiency winner. The [edit-turn reservation backtest](reservation/README.md) shows how to preserve a submission opportunity under a strict total cap.

## Evidence so far

| Experiment | Observed | Not established |
|---|---|---|
| [Repeat source in multi-turn context](followup/README.md) | Across seven paired questions on four pinned public snapshots, whole-chunk references reduced combined native tool request/response serialization from **40,904 to 37,114 at 2k** (9.27%) and **156,658 to 121,228 at 8k** (22.62%). Independent lossless replay covered 14 pairs. Span references saved slightly more (10.40% and 23.46%). | These are serialized tool tokens, not agent tokens or bills. The real attrs query saved zero at 2k. No evidence that a model uses references correctly or that the gain transfers to actual repairs. |
| [Grounded body window](grounded/REPORT.md) | All six line-anchored cases tied a centered bounded shell read on evidence lines. The earlier exact Python endpoint returned all 32 annotated lines in four definitions at both budgets; individual source bodies were 92–494 tokens. | No new endpoint justified, no unknown-file ranking or agent-repair gain demonstrated. |
| [Model-facing context formatting](client-format/README.md) | At the same Qwen 2k cap on the attrs task, the same ranked response yielded **238 versus 180 fully cited source lines** using complete-line formatting instead of slicing JSON. All retained lines were verbatim in this paired case. Legacy JSON was malformed on all 14 diagnostic packets. | More attributed lines do not mean more relevant evidence. Neither initial representation surfaced the causal source line. No change to ranking or packing; test clients with their own model tokenizer. |
| [Protected grader and paired receipt scorer](scorer/README.md) | Full attrs 25.3.0 calibration: baseline 0/3 targets and 6/6 controls; production-only upstream fix 3/3 targets and 6/6 controls. | A calibrated grader or synthetic receipt test is not a solver result. |

The 28 negative native-pair controls in the follow-up report exercise the **span** encoder. Whole-chunk ablation trusts the caller to verify an unchanged snapshot, same access scope, and retention of the exact prior response; it is not a tested production session layer or freshness policy.

The [prospective protocol](PROTOCOL.md) freezes same-agent controls, token accounting, and the release gate for new tasks before tuning. The local artifacts are deliberately outside the product runtime. No stock ranking, indexing behavior, CLI/MCP schema, or CI configuration changes.
