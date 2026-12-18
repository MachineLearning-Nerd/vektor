# Overlap recovery: matched-budget control, not a default policy

**Result:** keep the existing ranking/packing default. A post-pass recovered the missing 100 lines without disturbing existing citations, but an equally priced next distinct result recovered just as many authored target lines in aggregate. The two options helped different hypothetical evidence needs. This is one synthetic fixed-ranking fixture, not issue retrieval, agent success, or a leaderboard score.

## Scope and method

The runner imports the stock deduplicator, rendered packer and exact ordinary `cl100k_base` token counter at `25ea2f5a367eda15e0d10a36c5e2ea70b6ba3e77`. It supplies **fixed post-threshold candidates** rather than running a model, index or MCP session. No runtime source is modified by this PR. The stock inputs are three direct windows of the same synthetic source, in this rank order: 301–360, 1–200, 151–350. Stock drops the third because it overlaps 50 of the first window's 60 lines. Where they fit, the first two emitted windows are kept byte-for-byte, in the same order.

Two alternative post-passes:

- **Residual:** for each eligible direct dedup loser, in rank order, take its longest contiguous run not already emitted under the same path (earliest on a tie); require an actual overlapping byte match after the stock LF normalization. Refuse previews, mismatching revisions/overlap bytes, malformed or blank-only additions. Preserve the original packet and append at most one measured, whole-line range per loser. The fixture tests the small packer, not the cost of a production-wide residual scan.
- **Reserve:** append the next distinct direct window, 501–600, from the same file. This assumes a deeper in-memory ranked candidate is available to the alternative arm; it is not evidence that getting the next candidate would be free in a real system. The two alternatives have equal measured token spend in each case **before and after** the equal-spend check. A tie in this fixture does not assert that they are always equally expensive.

## Results

| Fixture | Rendered budget | Stock tokens | Residual tokens | Reserve tokens | Additional lines per arm |
|---|---:|---:|---:|---:|---:|
| Compact | 2,000 | 1,318 | 1,829 | 1,829 | 100 |
| Compact | 8,000 | 1,318 | 1,829 | 1,829 | 100 |
| Dense | 2,000 | 1,993 | 1,993 | 1,993 | 0 |
| Dense | 8,000 | 3,397 | 4,708 | 4,708 | 100 |

Compact (both budgets) and dense (8k) returned this many authored target lines:

| Hypothetical evidence need (line numbers) | Stock | Residual | Reserve |
|---|---:|---:|---:|
| Missing middle (230, 231) | 0 | 2 | 0 |
| Distinct reserve (530, 531) | 0 | 0 | 2 |
| One from each (230, 530) | 0 | 1 | 1 |
| Already cited (50, 51) | 2 | 2 | 2 |

At dense 2k, stock clipped the second window to 1–92. Neither arm could append another citation at the remaining budget: 2/8 targets each. All cases assert exact source bytes, original citations/order and no overrun. Additional controls exercise mismatched content and timestamps, alternate files, contained and blank-only spans, CRLF, U+2028, malformed ranges, no headroom and multiple already emitted intervals. **21 tests passed** in the isolated native source-slice run (19 existing tests and two research tests with multiple assertions).

## Reproduction

Use the exact production revision above even if reading this from a later branch. The experiment files live in the current checkout. `run.py` verifies the Git blob hashes of all five upstream inputs, extracts the original hybrid result type and supplies a minimal error type; no upstream source is duplicated in this directory. It needs Rust 1.91, Python 3, and the `tiktoken-rs` rlib from the matching Cargo.lock's development test dependencies. For a prepared offline environment:

```sh
base=25ea2f5a367eda15e0d10a36c5e2ea70b6ba3e77
tmp=$(mktemp -d)
git archive "$base" src | tar -x -C "$tmp"
mkdir -p "$tmp/benchmarks"
cp -R benchmarks/overlap "$tmp/benchmarks/"
python3 "$tmp/benchmarks/overlap/run.py" "$tmp" /path/to/target/debug/deps/libtiktoken_rs-HASH.rlib "$(rustup which rustc --toolchain 1.91.0)"
```

Or use the ordinary Cargo-native path in a **fresh disposable checkout** with the usual Vektor prerequisites and matching locked dependencies:

```sh
tmp=$(mktemp -d)
git archive 25ea2f5a367eda15e0d10a36c5e2ea70b6ba3e77 | tar -x -C "$tmp"
cp benchmarks/overlap/probe.rs "$tmp/src/context/rendered_overlap_probe.rs"
printf '\n#[cfg(test)] #[path = "rendered_overlap_probe.rs"] mod overlap_probe;\n' >> "$tmp/src/context/rendered.rs"
(cd "$tmp" && cargo test --locked --lib 'context::rendered::overlap_probe::' -- --nocapture)
```

The Cargo command runs the two experiment tests; the isolated run also runs the 19 upstream tests in the source slice. The original recorded Cloud run used Rust 1.91.0 and cached rlib SHA-256 `ecb0bfea4f6a68f194ef21c9704d9b552d14e200b62b7d53767fa4b56c10fad9`. The [frozen protocol](PROTOCOL.md) was recorded before collecting scores. Gates for any production proposal: a paired issue panel with known unseen evidence, no lost baseline evidence, valid citations, equal useful token spend and comparable warm latency. Merely filling unused space does not meet those gates.
