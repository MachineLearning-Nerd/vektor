# Mixed-file declaration coverage

An enum in a Rust-only type file was already searchable via sliding windows. Add an ordinary function and the old AST pass could omit the enum. This test isolates that loss. It compares [the original source](https://github.com/MachineLearning-Nerd/vektor/tree/8a7fd47842392cd5809d944526557bc1bcfd5ff4) with the declaration supplement at the same default chunk settings.

## What changed

For each [authored case](probe.rs), the file contains one target declaration plus a conventional function named `keep`. Only those ten mixed files enter the synthetic Tantivy index. A hit requires exactly one result among the first ten for the target's literal name, with the expected symbol, file, lines and source. No vector model, query expansion or packer is involved.

| Mixed-file target | Before | After |
|---|---:|---:|
| Python uppercase assignments | 0/2 | 2/2 |
| Go struct and interface | 0/2 | 2/2 |
| TypeScript interface and type alias | 0/2 | 2/2 |
| JavaScript, JSX and TSX function bindings | 0/3 | 3/3 |
| Rust enum | 0/1 | 1/1 |

The existing `keep` search returned ten hits on both sides. `UnsupportedSymbol` returned none on both. All 20 single-declaration and function-only controls retained their original chunk IDs, hashes and ranges. When a complete file already falls back to sliding windows, it still does. We do not claim new named symbol metadata for those files.

With the same 43 Rust files under the original `src/`, chunk count went from 1,190 to 1,208 (+1.51%). The new 18 chunks were enum declarations. Every previous path, range, symbol, kind, ID and content hash remained. For example, raw BM25's first hit for `GapReason` changed from a use in `src/mcp/handlers.rs` to the definition at `src/context/types.rs:67-72`. These are pre-filter chunk counts, not stored rows, new embeddings, build time or disk usage.

The cases deliberately exercise the added syntax. This is not evidence of a general ranking gain or more solved coding tasks. The supplement only considers top-level declarations not already producing a regular chunk. It excludes Go declarations with multiple types, multi-binding or destructured JavaScript declarations, chained Python assignments and nested declarations. Python's uppercase rule is an ASCII naming heuristic, not proof of immutability.

## Replay

The recorded run used Rust 1.91 and cached dependencies, compiling the production chunker, configuration, state, error and Tantivy modules directly. To run the same probe through Cargo from a checkout containing this change, use Bash with the locked toolchain and build prerequisites. Both arms use fresh temporary indexes. The following writes only to temporary copies, not the original source checkout.

```bash
set -euo pipefail
export LC_ALL=C
base=8a7fd47842392cd5809d944526557bc1bcfd5ff4
tmp=$(mktemp -d)
git archive "$base" src | tar -x -C "$tmp"
export DECLARATION_CORPUS="$tmp/src"
for arm in before after; do
    rev=$base
    if [ "$arm" = after ]; then rev=HEAD; fi
    mkdir "$tmp/$arm"
    git archive "$rev" | tar -x -C "$tmp/$arm"
    cp benchmarks/declarations/probe.rs "$tmp/$arm/src/decl_probe.rs"
    printf '\n#[cfg(test)] mod decl_probe;\n#[cfg(test)] #[test] fn declaration_coverage_probe() { decl_probe::run(); }\n' >> "$tmp/$arm/src/lib.rs"
    (cd "$tmp/$arm" && CARGO_TARGET_DIR="$tmp/target" cargo test --locked --lib declaration_coverage_probe -- --nocapture) > "$tmp/$arm.log"
    grep -E '^(named|first) ' "$tmp/$arm.log"
    grep '^rust ' "$tmp/$arm.log" | sort > "$tmp/$arm.rust"
    grep -E '^control fixtures/(alone|keep)' "$tmp/$arm.log" | sort > "$tmp/$arm.controls"
done
wc -l "$tmp"/{before,after}.rust
comm -23 "$tmp/before.rust" "$tmp/after.rust"
diff -u "$tmp/before.controls" "$tmp/after.controls"
```

Expect ten `false` to become ten `true`, and no lost Rust records or control differences. Run on the exact candidate commit when reproducing the numbers. Future chunker changes may change counts.

## Next check

Before treating this as a quality win, compare fresh paired indexes with the same real model and existing task snapshots at 2k and 8k rendered tokens. Check unknown-file and unseen-line recall, precision, scope, exact citations, index size, embedding volume and warm latency. Keep test-only inputs and held-out targets out of the retriever.
