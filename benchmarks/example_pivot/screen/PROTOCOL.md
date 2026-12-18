# Prose-to-implementation screen: protocol

**Question.** For a symptom with no named implementation file or symbol, does following one explicit project call from a pre-existing example expose useful implementation lines? This is a Python-only localization test, not a repair benchmark.

## Task selection and blinding

Twelve hand-selected ordinary upstream behavior fixes: three per project in python-dotenv, platformdirs, inflect, and python-dateutil. Public pre-fix repositories include their then-existing tests, docs, and examples, not just package slices. Each detached shallow checkout is pinned by commit and complete tree. No public source archive, model, cache, or index is committed. No fixing commits or hidden anchors are supplied to the candidate.

One evaluator inspected upstream descriptions/diffs to verify the cases and manually wrote symptom-only paraphrases. These are not independent issue-user prompts or a random sample. No selection based on availability of useful examples; all 12 enter the denominator, including abstentions. Closely related fixes within a project are correlated. No prior exposed Humanize, attrs, or shortlist tasks are included. This is a small diagnostic sample, not an untouched population-wide test set or a powered release gate.

Before running any candidate query, the evaluator froze the roots/prompts and old-source anchors. The implementer was not told the cases. The scorer and native runner are separate; native ran on the queries without seeing the anchors. Following fixes or examples from later commits is forbidden.

- SHA-256 of `queries.json`: `7573b3d9a918ace77b8d0c2d15f9d3fa6703a2148f1e5a6535038970d31e3896`.
- SHA-256 of `anchors.json`: `1705fa47ccd4b4860b56cfeaee75c6acd72ec532809148cd52ef57cc39a6fc0b`.
- Candidate SHA-256: `3ad81106b993807b1531ba57c0668c450850f728f5fff0d298b1e2acd5013662`.

## Grading and arms

The 30 anchors are previous-version lines in the changed, project-owned Python source hunks (nonblank, excluding comment-only old lines and pure insertions; no tests, docs or gold patch shown). Only old hunk counts from a zero-context diff are used; a replaced line may nevertheless be peripheral to the bug. New insertion-only code is not representable by this metric. A "complete" successful location covers *all* those old source lines verbatim at their pre-fix path and line numbers; "any" covers at least one. Changed lines are noisy localization labels: neither necessary nor sufficient proof that an agent can repair a bug. Returned test/docs examples can be behaviorally useful while receiving zero by construction; compare on independent repairs before claiming effectiveness. No model calls or repairs in this experiment.

1. **Stock**: native Vektor at the pinned main SHA with local BGE, real indexing, existing hybrid/ranking/packing settings and rendered 2k ceiling.
2. **Pivot**: top two behavior-matched examples; follow at most one unambiguous, current, eligible project implementation; one bounded contiguous source read. No re-ranking based on gold.
3. **Lexical + same reader**: ripgrep-based literal search on the same examples, same eligibility/edge rules, same source reader, same fallback.
4. **Matched no-follow**: where pivot serves a target, return the exact supporting example instead. Where pivot abstains, return the same receipt and fallback as pivot. Isolates the effect of following the call given an identical gate.
5. **Standalone example**: show one high-ranked existing example when possible, even if it lacks a verifiable target. This is a separate arm, not interchangeable with the matched arm.

The common, source-only renderer charges UTF-8 text with `cl100k_base`, with citation headers, blank separators, and actual failed-retrieval receipt all inside the same 2,000-token cap. An abstention followed by stock starts with that exact CLI receipt, then the same stock packet in native order; no free retry. If over cap, drop trailing source whole lines (and later blocks); never synthesize omitted evidence or shift citations. The heuristic’s single 24-line read is intrinsically smaller than stock: budget is a ceiling, not a matched token count. Successful candidate CLI JSON and full native stdio JSON-RPC sizes are separate from common rendering, not model usage. Query input is available as a separate neutral JSON count. If a client shows rejected attempts as additional conversational turns, the true cumulative token cost can be higher. The matched arm uses gate information internally; it is an ablation, not a claim the operation is computationally free. Report fallback incidence and all task denominators.

Source is graded against the actual blob: CR, LF and CRLF are physical line endings; Unicode paragraph separators and form-feeds are not. Native boundary trimming is reported; changed gold lines are credited only if the full line exactly matches. Unalignable blocks are flagged, not silently scored by a line number alone. Sensitive/ignored files are not bypassed to improve a score. The experiment is scoped to public project inputs and emits only the normalized receipt digests, source coordinates and metrics in the published archive.

## Reproduce

Requires Python 3.12+, Git, ripgrep and locally cached tiktoken 0.12.0/cl100k_base. Standard rank asset SHA-256 `223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7`. Configs for the native engine are described in `STOCK_REPLAY.md` adjacent to its runner. Starting in the directory containing the screen scripts and manifests:

```sh
python prepare_snapshots.py --panel . --snapshots /tmp/pivot-snapshots
# Run native stock first to /tmp/pivot-native; see STOCK_REPLAY.md.
python -m unittest -v test_score_screen
python score_screen.py --panel . --snapshots /tmp/pivot-snapshots \
  --candidate ../example_pivot.py --native /tmp/pivot-native --output /tmp/pivot-result.json
python summarize_screen.py /tmp/pivot-result.json
```

`--local-only` omits the native run; it does not create scored fallback evidence. No unverified score should be substituted for the native arm. Cold BGE indexes and raw, uncensored third-party packets are scratch outputs; do not commit them. These task prompts/anchors are now public research artifacts and must not be used as the next untouched holdout.

## Mechanism audit and stop rule

The frozen direct-pivot arm returned no old fix-line anchors on any of its three successful resolutions and found no unique implementation for the other nine cases. A posthoc read-only traversal of its same two examples, without access to the scorer anchors, found zero recognized eligible call candidates for five abstentions and at least one recognized call but zero verifiable spans for four. Of the three successful links, a later comparison to labels placed two in the correct file but outside all graded ranges, and one in a different production file. The audit cannot distinguish an irrelevant example from an overly conservative resolver in every case. The 24-line fixed read, top-two selection and Python name resolution are a compound treatment; don't attribute the outcome to all documentation-based retrieval or relax source checks in response. The previously exposed panel is now diagnostics-only. Do not change the runtime or run a paid repair matrix on the strength of this direct-arm result.
