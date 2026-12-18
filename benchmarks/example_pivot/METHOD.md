# Behavior-to-example pivot: method

An offline Python experiment on **reviewed public or synthetic fixtures**, not a Vektor tool. It reads no benchmark labels, executes no project code, and does not change the CLI, MCP, indexing, or search defaults. A returned span is source evidence, not a finding that the span implements the runtime behavior or causes the bug. A plausible but irrelevant source span can pass every structural check.

**Hypothesis.** An issue describing behavior without naming an implementation can use an existing documentation example or test to identify a project-owned Python call. A single verified follow-up might expose more otherwise unseen implementation lines than stock retrieval, presenting the example alone, or using simple text search plus the same follow-up. Spend the same rendered budget on every arm and include unsuccessful attempts when measuring routed fallback.

## Run

Requirements: Python 3.10+, ripgrep with `--no-require-git`, git for pinned runs. The byte-capped mode has no third-party Python dependencies. Install tiktoken and cache `cl100k_base` before disconnected token-budget runs; the experiment must not need network access or external models.

```sh
python3 -B example_pivot.py --repo /path/to/clean/public/checkout \
  --expected-head "$BASE_SHA" --query "$ISSUE_PROSE" --mode pivot --token-budget 2000
python3 -B -m unittest discover -s . -v
```

Modes:
- `pivot` scores examples by distinct matching non-stopwords, weighted by inverse document frequency and normalized by vocabulary size. Snake and camel spellings are split. Keep at most two non-overlapping examples. Examine only explicit Python calls; agree on exactly one resolved declaration or abstain.
- `lexical` uses literal, case-insensitive **ripgrep** matches of the same query words on the same windows. No word boundaries hide snake-case terms; count all occurrences. Same number of examples, same resolver, same source reader and cap.
- `example-only` emits the exact supporting example chosen by the pivot ranking when there is a unique verified edge. Otherwise show the first ranked example as an independent example-only baseline. Do not attribute different sources to the value of following an edge unless the underlying example was held fixed.

All modes emit one compact JSON object and an LF. `--token-budget` measures that entire output with cl100k_base. Without it, `--max-bytes` limits UTF-8 bytes (default 1,950); byte counts are **not** total model tokens. A successful output has at most one span with one-based inclusive physical line numbers, the complete file’s SHA-256, and exact original text including original CR/LF endings. Output may be far smaller than the ceiling: the single contiguous window is at most 24 lines. A fallback packet contains no source. The **caller** performs stock retrieval when appropriate, prices the abstention before allocating the remaining budget, and records both phases. The CLI itself does not invoke Vektor.

## Scope and rejection rules

- Start from a full pre-fix checkout, including tests and docs. In scored runs require `--expected-head`; verify clean Git status, restrict to tracked regular files, and check visibility and full-file digest at final hydration. Static fixture scans, not an atomic concurrent filesystem API.
- No symlink-following, hidden/generated/vendor trees, obvious sensitive names or credential-like contents. Respect ripgrep’s ignore traversal. Custom root `.vektorignore` is unsupported and causes abstention. The fixture path/content filter is conservative, not a replacement for Vektor’s production secret detector. It can exclude benign examples and is not a guarantee against every kind of sensitive data. Do not run on unreviewed private checkouts.
- Limit eligible inputs to UTF-8 Python, Markdown or reStructuredText; 256 KiB per file, 32 MiB of eligible example text, and 30,000 example windows. Markdown/RST windows are 12 physical lines every 8 lines; Python test/example function windows use the first 24 physical lines. Windows, not test execution, supply the terms.
- Project layout must resolve the fully qualified module uniquely under repository root or `src/`. Optional **one** explicit static re-export. Standalone functions/classes only. No inference for instance types, runtime dispatch, arbitrary prose, star imports, multi-hop or ambiguous definitions. Qualified calls in documentation are syntactic references to an identically named project module, not proof of runtime binding. A single accepted edge may be irrelevant or miss other unresolvable calls.
- Source window selection is identical for pivot and lexical. Where the declaration exceeds the window, center near the earliest strongest lexical match; do not infer a causal edit location. Never treat example or line hits as proof of a repair.

Keep exposed calibration cases separate from transfer. Compare unseen evidence and hard negatives at a fixed budget before attempting any metered repair trial; report all abstentions, fallback costs, and regressions. No repair/efficiency claim from this retrieval screen.
