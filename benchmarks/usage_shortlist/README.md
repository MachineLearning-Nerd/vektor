# Usage-site shortlist: research adapter, not a Vektor feature

**No-go for integration.** On six frozen named-source probes, the candidate located all required lines in 0/6 cases, versus 6/6 for native Vektor and 6/6 for scoped ripgrep with a blinded follow-up. See the [paired calibration and replay](calibration/README.md). This directory records the negative result and tested adapter only.

For a reviewed public Python benchmark checkout and an **already known literal identifier**, test whether a coding agent can spend less context finding relevant source. No model, index, server or ranking change is installed. Keep the native product paths unchanged. This is not a resolver for runtime calls, not a general repository search, and **not suitable for private or unreviewed source**.

## What the caller sees

For example, the question names a Python hook. The first response might show two uses in the same owner: `{"k":1,"p":"src/model.py","o":"Factory.make","l":[21,94],"n":2}`. No line body is automatically included. In the **same session** the caller may choose option 1, anchor 2, and a radius of 16 physical lines. The result is one inclusive source interval from the freshly read file. A changed, renamed, deleted, newly ignored or invalid choice does not return source. The source under that one interval may or may not be relevant to the task.

- Candidate discovery scans the caller's sorted, finite manifest, considers matching physical lines in path/line order and groups by innermost lexical Python declaration (including decorators), falling back to module scope. Exact spelling includes strings and comments. Distinct definitions sharing an owner name still have different positions. Repeated matches on one line count once.
- Only the first **three distinct owners** are considered for display. Each says how many matching lines it contains and shows first/last distinct anchors. An entry too large to display does not suppress a later fitting entry among those three. There is no inferred ranking or automatic second read. The `omitted` count means known matching owners not displayed in this manifest; it is not a statement of repository completeness. `skipped` counts rejected reads/parse attempts, not files outside the approved scope.
- On selection, the client checks eligibility again, opens regular files without following symlinks and compares the entire selected file's SHA-256 to the menu-time digest. It returns current text from that opened snapshot, not content from an index. Citations use complete lines and retain original CR/LF endings. A single huge line that cannot fit returns an explicit refusal. There is no cross-file snapshot or claim about concurrent edits after a successful read.
- By default the client accounts for at most **2,000** units and allocates at most **400** to the menu. It charges four separate serialized segments including newline: identifier request, menu, selection request, source/refusal response. With `meter=lambda s: len(enc.encode_ordinary(s))`, units are actual tokens for the selected tokenizer. The stdlib CLI uses UTF-8 bytes as a conservative upper bound for byte-level BPEs; it does **not** report actual model token spend. Interactive CLI also charges noncanonical input if larger. Shell invocations, task instructions, tool schemas/envelopes, model reasoning/output, repeated context, and transport/billing are not included. A real paired-agent study must count those separately.
- Trusted fixture input is an explicit, reviewed allowlist of UTF-8 Python paths from one Git worktree. Only tracked, nonignored paths are eligible. Path validation, independent Git/.ignore checks, directory/size limits and a conservative credential-marker/assignment filter only reduce risk. The generic assignment check can also exclude ordinary long identifier-like values in public code. It is not the native Vektor discovery/secret policy, an index or a sandbox for arbitrary repositories. Imports, builds and upstream scripts are not run.
- Work limits: up to 1,024 supplied paths, 512 KiB per file, 32 MiB total accepted source per scan, and radius 0–64. This experiment rescans the manifest on each new session; it is not presented as an incremental or low-latency architecture.

## Reproduce the contract checks

Linux/POSIX, Python 3.11+ and Git; no third-party Python packages needed.

```sh
cd benchmarks/usage_shortlist
python3 -B -m unittest -v test_shortlist
```

For an already reviewed **public or synthetic** checkout, create a newline-delimited manifest outside it listing the approved relative Python paths, then run:

```sh
python3 shortlist.py --root /path/to/reviewed/checkout \
  --paths /path/to/source-manifest.txt --identifier example_hook --interactive
```

After reading the menu, enter e.g. `{"choice":1,"anchor":1,"radius":16}` on stdin. The command waits exactly once and exits. IDs are process-local. Do **not** run a fresh process to consume the ID from an earlier one. `--choice 1` is only a preselected, noninteractive replay against a new menu, not a way to continue an earlier session.

For a matched benchmark with a real tokenizer:

```python
s = Session(root, identifier, approved_paths, meter=token_counter, budget=2000)
menu = json.loads(s.menu)               # no source text
response = s.read(choice, anchor, radius)  # one read in this session
tool_tokens = s.cost(s.request, s.menu, s.read_request(choice, anchor, radius), response)
```

Contract success is not retrieval success. Compare against actual source-scoped literal search on the same paths, expose the same one-read/total-budget limits, and report selection failures as well as best-possible top-three coverage. Do not equate localization with a repaired bug, or an adapter run with a test of Vektor’s runtime.
