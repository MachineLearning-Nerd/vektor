# Offline stage ledger v1

This verifier checks a small, **direct-only** record. It does not invoke
Vektor or replay its ranking or token allocator. The authored fixture below
deliberately exercises different transitions in one example; it is not a
native capture. For example, an overlapping candidate at lines 3–5 disappears
before packing while the one at lines 4–6 remains. No ranking, tokenizer or
native allocator has been run to reproduce those choices. The verifier is not
wired into the existing benchmark harness or MCP.

## Authored controls

From `benchmarks/stage_ledger`, with Python 3.10+ and the standard library:

```sh
python3 -B -m unittest discover -s . -v
python3 -B verify.py --manifest fixture.json \
  --pin b173307000387bfb6e506b54fcc3f2ca95e5665addaf8f93010ac0dbe24ff60e \
  --trace trace.json
```

## Native assembly controls

From the repository root, with Rust test dependencies available:

```bash
set -o pipefail
cargo test --locked --lib mcp::handlers::tests::trace_floor_and_clip_controls \
  -- --exact --nocapture | python3 -B benchmarks/stage_ledger/check_native.py
```

The test feeds synthetic hits to Vektor's real assembler and rendered packer.
It compares each package and its serialized context JSON with task-local
observation off and on in **the same test binary**. The tagged output contains
only these synthetic source rows, branch events, budgets and response hashes.
The Python check replays the four traces against the independently pinned
`native.json` (one UTF-8 line without a final newline). It fails if the Rust
filter matches no tests, or if a receipt lacks its expected branch events,
observations, token counts or SHA-256 format. Only Rust checks the actual
serialized response: Python cannot reproduce its digest from the trace.

- With an out-of-scope high score, the weaker in-scope hit survives equality
  at 0.6875 and is rejected at floor 1.0. Only the excluded count is recorded.
- With one two-line hit, the 2,000-token cap keeps both lines. A cap priced
  from the literal first cited line keeps exactly that line. Rust checks the
  final packet using a fresh cl100k encoder. Python does not tokenize it.

These are branch controls, not retrieval scores. They exercise neither index
or model selection nor MCP transport, related expansion or cache behavior.
A test binary with capture disabled is not an unmodified stock build.

## Evidence

* The **independently supplied SHA-256 pin** authenticates the exact local
  manifest bytes against that pin only. Never derive the expected pin from
  the trace. It does not prove repository revision, provenance, scope
  selection or that a real process captured all rows.
* `fixture.json`: version 1, `files` maps scoped, relative ASCII paths to
  trusted UTF-8 source text, and `probes` lists distinct [path, line] pairs.
  These are private offline evaluation inputs, not retriever arguments.
  Paths in both JSON documents are logical keys only, never opened.
* `trace.json`: version 1, manifest pin, `full_index`, `related`, aggregate
  `excluded_count` (never excluded rows), and `stages`. In order: `scoped`
  (captured pre-assembly candidates, **not** final rank), `admitted` (direct
  rows after threshold, before deduplication), `prepack` (after assembly
  and sort), `emitted` (returned source). No existing capture is assumed
  to expose all four stages.
* A stage has `count` and ordered `rows`. Each row is [path, first, last,
  source-only text]. Lines are one-based inclusive, separated by LF in the
  row, with no extra terminator. Manifest LF and CRLF delimit physical lines;
  retain all other bytes including indentation and lone CR. No AST headers,
  clipped lines, blank-only emissions or inferred source text.
* Use `--trace -` for standard input. Each input is capped at 1 MiB and each stage and probe list at 512 rows.
  Input files contain source: keep private. CLI output includes no paths,
  raw text, or source digests.

## Interpretation

Observations follow probe order and count physical coverage, not overlapping
occurrences. `not_in_captured_scoped_candidates` says nothing about indexing or
the full candidate pool. `absent_after_admission`, `absent_before_pack` and
`not_emitted` locate gaps, **not causes**. `prefix_omission` requires one
covering prepack candidate with a uniquely matched shorter complete-line
prefix. `emitted` means exact cited lines are present, not that they are useful.

Origins follow emitted order. Indices are zero-based, local to that stage.
A unique coordinate match in each stage plus a unique compatible prefix is
required. Order checks multiplicity but never breaks ties. Repeated possible
origins remain `unknown` even when line coverage is certain. Token verification
is external and always `unknown`. Whole-line byte agreement is intentionally
strict: raw AST headers or normalized-away source whitespace are not accepted.

Missing, null, aggregate-only or short stages, related expansion and incomplete
indexes yield unknown observations, not attributed losses. An explicit
`{"count":0,"rows":[]}` asserts a complete empty capture. Counts, scope and
mode flags are producer assertions, not independently verifiable. Malformed
records or impossible transitions in a complete supported chain exit 2.
