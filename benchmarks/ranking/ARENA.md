# Native retrieval arena

The benchmark asks where a cited line disappears. It compares the real
`get_context_for_prompt` response at 2,000 and 8,000 rendered tokens. It
does not award credit for a file match, text already in the question, or a
line found only in the index. No coding agent or paid service ran.

## What changed

The [earlier ranking audit](README.md) used the legacy source token budget
and counted citation overhead separately. This run sets `budget_mode` to
`rendered` and `max_files` to 16 on every arm. The same hybrid search,
scope policy, deduplication, related expansion, and packer apply to each
candidate. The runner checks that the ordered raw spans match across arms
and budgets.

- `baseline` uses the normal relevance threshold of 0.5.
- `lexical` reorders the surviving chunks by their strongest line match.
- `file` alternates lexical leaders from distinct files with the original
  global order. It does not search the whole repository a second time.
- `rescue` tests a separate relevance score on scoped hits that fell below
  the threshold. It requires an exact symbol or filename stem and two
  query terms on a source line. It adds at most eight nonoverlapping spans,
  at most two per file, after normal expansion. It preserves the original
  first result and relative order. The trace includes each added span and
  its old and new scores. This is a different score, not an override of
  the public threshold. The ranking experiment requires a special local
  build and an explicit request. It does not change the default ranking.

For `rescue`, the threshold count includes these extra admissions. The
runner checks all additions against the raw pool and verifies that no
baseline result moved relative to another baseline result. Reordering
arms must preserve the original prepack multiset. Each delivered span
must be a complete prefix of a candidate, in order.

## Results

Each pair counts unseen annotated lines delivered at 2k and 8k. The raw
and threshold columns count reachable lines before packing.

10 cases · 4 repositories · 626 unseen annotated lines.

| Arm | Hits 2k / 8k | Recall 2k / 8k | Precision 2k / 8k | File R@20 |
|---|---:|---:|---:|---:|
| baseline | 0 / 37 | 0.00% / 3.75% | 0.00% / 0.38% | 60.42% |
| file | 29 / 37 | 0.76% / 3.75% | 0.54% / 0.37% | 60.42% |
| lexical | 29 / 38 | 0.76% / 1.00% | 0.57% / 0.17% | 60.42% |
| rescue | 94 / 160 | 26.16% / 33.18% | 5.29% / 1.88% | 68.75% |

Hit counts sum distinct lines per case. Rates first average the tasks
within each repository, then give each repository equal weight. Flask and
Requests each contribute one quarter, despite each having a single case.
File R@20 counts distinct files in the prepack order.

| Case | Needed | Raw | Stock threshold | Baseline | Lexical | File | Rescue |
|---|---:|---:|---:|---:|---:|---:|---:|
| gin 035c3b77 | 26 | 4 | 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| gin 0765b7d2 | 18 | 18 | 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| click 08d24e63 | 81 | 17 | 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| click 27801f38 | 158 | 137 | 38 | 0 / 29 | 29 / 38 | 29 / 29 | 0 / 29 |
| click 2bf38b97 | 37 | 36 | 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 29 |
| click 2c98330b | 56 | 54 | 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| click 399f735b | 78 | 17 | 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| click 461a1aaf | 66 | 64 | 0 | 0 / 0 | 0 / 0 | 0 / 0 | 59 / 59 |
| flask pallets__flask-5014 | 39 | 35 | 0 | 0 / 0 | 0 / 0 | 0 / 0 | 35 / 35 |
| requests psf__requests-1142 | 67 | 65 | 8 | 0 / 8 | 0 / 0 | 0 / 8 | 0 / 8 |

This checkpoint includes 10 of 10 development cases. Do not combine
Python issues, Python traces, and Go traces into a leaderboard score.
Both Gin cases delivered zero relevant lines in every arm. The rescue
arm recovered 29 additional lines at 8k on Click 2bf38b97 but missed
the 29 lines lexical and file already delivered at 2k on Click 27801f38.
On Requests, lexical reordering lost all eight baseline hits at 8k.
Rescue kept all eight but lost 0.05 percentage points of precision there.
Higher recall on one familiar Flask case
does not establish a general improvement.

On Click 08d24e63 a separate no-trace production build produced the
same two baseline packet hashes (2,000 and 7,998 rendered tokens).
That is a parity check for one task, not a claim of full equivalence.

The [per-case rows](arena-results.jsonl) record eligibility and stage hashes,
token counts, precision, recall, and delivered coordinates. We prepared
indexes separately with the BGE CLS build from the earlier audit,
verified each source and its fixed mtime before reuse, then ran each
selector and budget against that same index. The query build used the
development profile with debug symbols stripped and only tiktoken-rs
compiled at optimization level 3. This was a quality experiment, not a
latency measurement.

The [original six-task preflight](../graph/anchor/README.md) scored
0 of 6. At a 64 MiB cap with a 120-second source check, five downloads
timed out and the cached xarray source passed. Extending the download
limit to 1,800 seconds recovered all six archives (2.0–37.6 MB).
These are resource outcomes, not retrieval scores. A separate exploratory
zero-threshold request on Click timed out at 8k after 240 seconds in
an earlier build. A partial Flask zero-threshold run was stopped. Neither
counts as a completed arm. The 24-issue gate is incomplete.
Keep the normal ranking.

## Frozen follow-up

We chose baseline versus `rescue` only, after development and before
scoring fresh queries. The decision prioritizes repository-mean recall
at 8k while checking 2k retrieval, precision and file reach. The two
new ARB snapshots, the extra query on a known base and the locked
24-issue cohort are separate. No replacement tasks.

Frozen at 2026-12-16 16:00:48 UTC. See the
[selection record](arena-freeze.json) for build and development row hashes.
To verify the hashes, use each JSONL row in order including its final LF.

### Separate transfer check: no new lines

The selected rescue arm did **not** improve line retrieval on the
two new snapshots or the extra query against an old Gin snapshot.
These are [three additional ARB traces](arena-transfer.jsonl), not
ContextBench results and not an excuse to tune against these tasks.

| Snapshot | Query | Needed | Raw | Stock 2k / 8k | Rescue 2k / 8k |
|---|---|---:|---:|---:|---:|
| New Gin | 05041faa | 23 | 8 | 0 / 0 | 0 / 0 |
| New Click | 49589b87 | 91 | 91 | 0 / 0 | 0 / 0 |
| Reused Gin | 7db765ce | 41 | 13 | 0 / 0 | 0 / 0 |

All twelve packets passed validation. The development gain did not
carry over. On the two new snapshots both arms delivered 0 of 114
unseen lines at each budget. Their repository-mean recall and precision
were both 0%. Rescue raised prepack file Recall@20 from 0% to 50%, but
on Click it selected a different part of the correct file. None of
the 91 annotated lines in the raw pool survived admission. That makes
line selection before packing a better target for the next experiment
than increasing the token budget. Keep the stock ranking.

Indexing the two new snapshots took 348.57 and 405.24 seconds on a
shared CPU. The four queries plus validation per case took 12.61,
11.93 and 10.92 seconds in table order. These timings exclude archive
downloads and are not a production latency benchmark.

### Early veto: 30 reachable lines dropped at 8k

Do **not** promote the rescue policy. In the [first completed locked
pair](arena-locked.jsonl), `pydata__xarray-2905`, the baseline delivered
30 of 183 unseen annotated lines at 8k. Rescue delivered none. Both
delivered zero at 2k.

| Stage | Baseline | Rescue |
|---|---:|---:|
| Raw candidate hits | 157 | 157 |
| After ordinary threshold | 30 | 30 |
| After extra admissions | 30 | 30 |
| Ready to pack | 30 | 30 |
| 2k hits / tokens | 0 / 1,988 | 0 / 1,988 |
| 8k hits / tokens | 30 / 7,999 | 0 / 7,991 |

The prepack top 20 files covered 50% of the target files in both arms.
Interleaving eight additions preserved the order of the original spans,
but not the lines that fit. It admitted no new annotated lines and
displaced every useful baseline line. At 8k, recall fell from 16.39% to
0% and precision from 4.21% to 0%. The smaller packet is not a win.

Indexing the 265 files produced 5,403 embeddings in 1,462.68 seconds.
Four calls and validation took 26.71 seconds. We stopped the rejected arm early:
**1 of 24** locked issues scored, 23 unscored with their labels
preserved. Sphinx index preparation did not read its labels. This
single pair is not a final 24-case estimate. With all 23 missing pairs
contributing zero to both arms, the 8k recall utility difference on
the planned denominator is −0.68 percentage points, versus −16.39
points for the only observed pair. Do not tune against this case or
reuse it as a fresh test.

## How scoring works

The retrieved text comes from a pinned base checkout. Only the issue or
trace query enters the retriever. The scorer checks the eligible SQLite
manifest, rejects partial indexes, normalizes source newlines, and allows
only first-line indentation and final-line trailing whitespace omitted by
an AST node. It verifies the number of lines and every non-whitespace
character against the base. The actual wire text, not the normalized
comparison, determines the `cl100k_base` count. A citation header is
`path:start-end\n`, with two line breaks between snippets. Neither JSON
transport nor the agent conversation is included.

Line recall is the fraction of distinct unseen annotated lines delivered.
Precision divides those hits by distinct unseen delivered lines. The
[existing mask](../graph/score.py) excludes frame locations, copied runs,
and long single-line matches. It can miss paraphrases or remove shared
boilerplate. File Recall@20 uses the first 20 distinct paths in the
prepack order. Raw and threshold file scores are separate diagnostics.
The labels include files outside the eligible set so skipping a file
does not increase recall. These are custom metrics, not official
leaderboard numbers.

## Reproduce the run

Use the dependencies and pinned BGE model in [the ranking audit](README.md#reproduce).
Run the following in its temporary work directory, with `here` set to the
absolute `benchmarks/ranking` directory. Use a separate clean work directory
for each independent run. Do not run these commands on private source.

`stock_exe` is an ordinary Vektor build with rendered budgets. The
baseline-only run does not request traces. For the remaining commands,
prepare `exe` in a **disposable worktree**, not your project checkout.
The two inert patches capture the benchmark build only. The first
matches [the packer-only change](https://github.com/MachineLearning-Nerd/vektor/commit/ab1a0d3491fbfb58ddc3a73579fcb68bbd7ba375). The second adds the trace selectors. They do not run
automatically. Review them before applying. The stored patches omit
single spaces on empty lines of unchanged context. Restoring those
spaces below recreates the exact original patch checksums.

```bash
set -eu
rev=936ffec3c766cf938f9edad9ef8108aa3648525d
build=$(mktemp -d)
git -C "$here" worktree add --detach "$build/src" "$rev"
(
  cd "$build"
  for part in pack-v3 rank-v3; do
    sed 's/^$/ /' "$here/adapters/$part.patch" > "$part.patch"
  done
  echo '9f10f39364eec12437b04fb040cca2f09bcd5bfd6c66c77bb66b095c5434e960  pack-v3.patch' | sha256sum -c -
  echo 'c028257a665066ac30fe970de17969ece6cca5de765d5c99f54e1eb5f7311554  rank-v3.patch' | sha256sum -c -
  cd src
  for part in pack-v3 rank-v3; do
    git apply --check "../$part.patch"
    git apply "../$part.patch"
  done
  git diff --check
  export CARGO_PROFILE_DEV_DEBUG=0 CARGO_TARGET_DIR="$build/src/target"
  cargo test --locked -j1 --features ranking-trace --lib context::
  cargo --config 'profile.dev.package.tiktoken-rs.opt-level=3' rustc \
    --locked -j1 --features ranking-trace --bin vektor -- -C strip=symbols
)
exe="$build/src/target/debug/vektor"
```

Back in the temporary data directory, run:

```bash
python "$here/test_arena.py"
python "$here/arena.py" "$stock_exe" ./models stock --baseline-only
python "$here/arena.py" "$exe" ./models dev
python "$here/arena.py" "$exe" ./models threshold-diagnostic --zero
```

For a baseline-only run, skip the worktree and adapter steps and set
`stock_exe` to an absolute path to a Vektor executable with rendered
budget support. For a controlled run, point all experimental commands
at the same build. Each MCP call starts a fresh local server with cache
bypass. All arms use the same temporary index per base, fixed source
mtimes, and local ONNX BGE small en v1.5 with CLS pooling. The default
Jina model is a separate test. Supply `--indexer /path/to/vektor` only to
recreate a run with a separate index build. The script records hashes for
both executables and rejects an incompatible embedding space.

Run the threshold-zero experiment separately. It changes the admission
policy, so do not use it to claim a selector win. Preserve request
failures. A timeout is not zero relevance.

## Freeze before testing transfer

Select one challenger from development before inspecting any fresh
results. Record the build, chosen arm, and protocol. For example, if the
frozen choice is `rescue`, use:

```bash
python "$here/arena.py" "$exe" ./models transfer --transfer rescue
python "$here/arena.py" "$exe" ./models holdout --holdout rescue
```

The separate ARB transfer uses two previously unused base snapshots,
Gin `05041faa` and Click `49589b87`, plus another Gin query `7db765ce`
on a development snapshot. Report it separately. It cannot stand in
for the [24 locked ContextBench issues](holdout.json).

The stock source revision for this experiment was [936ffec](https://github.com/MachineLearning-Nerd/vektor/tree/936ffec3c766cf938f9edad9ef8108aa3648525d).
The local executable hashes below identify this run, not reproducible
binary hashes across machines:

- BGE CLS indexer: `18b784cf23c7f471eea70ac637b813343cbce9c25102f740cee46997f8a0109b`
- Query executable: `aac87d9a0459668139baf3c3a141d2cb227544245b4b56e0ceb385a5186b7abc`

The runner processes one snapshot at a time. It allows 64 MiB compressed,
512 MiB expanded, 50,000 entries, a 1,800-second source download,
3,600 seconds for indexing, and a 240-second readiness wait per MCP reply.
That timer covers the first readable byte, **not** completion of a
partially written JSON line. Use a separate process deadline to bound
the whole run if the child stalls.
It requires at least 1 GiB of free temporary space before indexing.
These are resource limits, not latency targets. The runner never executes
the downloaded repositories or issue commands. It saves only coordinates,
hashes, counts, and failure metadata.

Append `--resume` to the same command after interruption. Use only your
own trusted output directory. The runner checks the protocol, scripts,
and binaries. It retries archive failures and keeps earlier download
statuses. It does not rerun completed pairs or rewrite failed query
results. A nonzero exit means some tasks remain unscored.

The retrieval gate requires all 24 valid pairs, at least five percentage
points higher repository-mean unseen line recall at 8k, gains in at least
three repositories, and no decline in recall at 2k, precision at either
budget, or prepack file Recall@20. Failed pairs count as zero on both
sides for all-task utility. The report also shows paired changes among
scored tasks, averaging only repositories with scored pairs. A passing retrieval gate alone does not establish faster
responses, better fixes, or readiness for a default change.

## Next external comparison

Use [Codanna v0.18.0](https://github.com/bartolli/codanna/tree/d18ccc5fa71931acd7d998f04f2c48b8e0acb23e)
as the first external comparator. Pin the same snapshots, queries, and
eligible paths. Feed both ranked file lists to the same range reader
and rendered budgets. Report native tool results separately, including
calls, citation validity, and total tokens. For freshness, time the first
correct result after an edit, rename, and deletion, and count stale
citations. None of these comparisons has run.
