# Vektor: does a different window or order deliver better evidence?

**Do not ship the anchor-centered window. Keep the lexical reorder as a benchmark candidate only.** The anchor variant could never add new annotated lines from the parent chunks already contributing to the prefix packets in the main historical CLS cohort. Moving within a selected window cannot recover evidence in a chunk that never got a slot.

## Historical diagnostic

All inputs and ablations are defined in [protocol.md](protocol.md); these are offline replays of frozen cited ranges, not new Vektor production results. The 84 paired configuration rows (21 input runs across budgets and caps) encode the same model and candidate list per paired row. Mean and CLS are never pooled. The same strict canonical file-and-line render, deduplication, 2k/8k limits, and first-32/64 candidate membership are fixed. Anchor additionally cannot exceed actual baseline rendered spend or change contributing files/slots. Lexical reorder changes only order inside that cap and is not a promotion experiment.

At 64 candidates on the eight Vektor BGE CLS graph cases:

| Budget | Prefix line recall | Anchor line recall | Lexical order line recall | Pooled line hits (prefix → lexical) | Avg. rendered tokens (prefix → lexical) |
|---:|---:|---:|---:|---:|---:|
| 2,000 | 0.00% | 0.00% | 13.47% | 0 → 88 / 582 | 1,996.75 → 1,997.50 |
| 8,000 | 3.79% | 3.79% | 26.18% | 37 → 131 / 582 | 7,995.00 → 7,995.875 |

Percentages average line recall over the eight tasks equally. At 8k, lexical gains were only two tasks: Click `461a1aaf` +59 and Flask +35; no annotated lines were evicted. Mean line precision rose from 0.52% to 1.85%, still low. Delivered target-file coverage tied on average: lost one target file on `08d24e63` while gaining one on `461a1aaf`. Top-20 file recall remained tied. At 32 candidates and 8k lexical line recall did not improve. An extra strict sensitivity clipped the lexical packet at each actual prefix spend, not just the 2k/8k request. It retained the same gains: 0 → 88 lines at a total 15,974 → 15,964 tokens, and 37 → 131 at 63,960 → 63,928. Three warm in-process iterations per task show median lexical preparation around 5.5–5.9 ms and median candidate sorting around 0.2 ms ([timing rows](timing.jsonl)). These are descriptive Python replay timings, not MCP service latency. Preserve this control: extra code tokens or a different path hit do not count as new annotated evidence.

At top64, a perfect packer could at most find 131/582 lines across the eight CLS candidate ranges. Only 37 appeared in parent ranges actually selected by the prefix at 8k. Indeed the anchor did not gain or evict any annotated lines (six changed slots across all eight CLS tasks at 32/64 × both budgets; most unchanged due missing/insufficient anchor or no matched-spend nonoverlap fit). The frozen mean trace benchmark has 0/81, 0/26 and 0/18 target lines anywhere in the first 64 ranges, so neither anchored windows nor reordering within the first 64 can repair it. Wider pools could reach more, but changing reachability is a separate experiment.

This uses bounded ASCII lexical tokens; long identifiers may segment at the 48-character tokenizer ceiling. Do not generalize to semantic name resolution or symbol indexing. No paid endpoint, proprietary comparator, task code, coding-model repair or service latency trial was used.

## Preregistered transfer attempt

Take one original task from each of six `holdout.json` repositories (lexicographically first ID), no replacements. Five exact archives were rejected at the fixed 2 MiB compressed resource limit after uniform fetch; only xarray `2905` fit. The fixed xarray run then reached the prespecified 300-second wall limit (exit 124) before returning an index and its MCP capture. None of the six prospective tasks scored. Missing runs are missing, not zero recall. See [heldout-repeat.jsonl](heldout-repeat.jsonl) and [xarray.status](xarray.status). Do not promote either treatment from these results.

## Reproduce with pinned inputs

Use Linux, Python 3.12, DuckDB 1.4.4 and tiktoken 0.12.0. Follow the [parent setup](../README.md#reproduce) to enter a fresh scratch directory with the pinned digest-checked bundle and archives. This report uses the [graph mean](../captures/), [graph CLS](../pooling/captures/), two [preamble CLS](control-captures/preamble/) and three [ranking-trace mean](control-captures/ranking/) range inputs. The latter are the historical [#22](https://github.com/MachineLearning-Nerd/vektor/tree/b7eaf060720e3f04059c3c7886ade5723d0329fe/benchmarks/ranking) inputs, not new production traces. The frozen holdout protocol still requires actual local CLS captures for all six repositories before promoting any treatment.

```bash
# In the source checkout, save the absolute experiment path:
anchor="$PWD/benchmarks/graph/anchor"
# Then switch to your separate scratch directory from the parent setup:
export PYTHONPATH="$anchor/.."
export PYTHONHASHSEED=0
python "$anchor/test_anchors.py"
python "$anchor/driver.py" > anchor-replay.jsonl
python "$anchor/timing.py" > anchor-replay-timing.jsonl
python "$anchor/preflight.py" > heldout-download-status.jsonl
```

Expect the same 84 score/packet-hash rows as [results.jsonl](results.jsonl) apart from timings. This report does not assert parity to normalized v3 wire bytes. Offline replay reconstructs whole source lines the same way in both arms. The holdout download check repeats the fixed resource cap; if retrying the model separately, use the frozen #22 tracing build with pooling identity verified, the original holdout IDs and a 300-second outer timeout. No issue text, traces, command strings, gold excerpts, or project source are stored in these artifacts.
