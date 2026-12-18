# v0.4.0 Release Checklist (authorization gate)

This checklist is for the future release authorization step. It is not executed
by the local-first Phase 6 implementation batch.

## Mandatory decision before `cargo publish`

- [ ] Final crate/package name approved.
- [ ] `Cargo.toml` package name updated if it changes from `vektor`.
- [ ] README, roadmap, release notes, install docs, and PRD references updated
      to the approved crate name.
- [ ] crates.io dry run passes:

```bash
cargo publish --dry-run
```

Current state: unresolved. The name `vektor` is already taken on crates.io, so
crates.io publishing is blocked until this decision is made.

## Pre-release local gate

- [ ] `cargo build`
- [ ] `cargo test --workspace`
- [ ] `cargo bench --bench retrieval_quality`
- [ ] `cargo fmt --check`
- [ ] `cargo clippy --workspace --all-targets -- -D warnings`
- [ ] `vektor init --dry-run` smoke test
- [ ] Temp-home `vektor init` write smoke for Claude Code, Cursor, and Codex

## Release workflow dry run

These are **candidate** builds, not a supported-platform claim. Record a
successful CI run and a successful Release rehearsal on the same commit for
each row before approving a tag.

| Native host | Rust target | CI | Unpacked archive smoke |
| --- | --- | --- | --- |
| macos-15 | aarch64-apple-darwin | pending | pending |
| ubuntu-24.04 | x86_64-unknown-linux-gnu | pending | pending |
| ubuntu-24.04-arm | aarch64-unknown-linux-gnu | pending | pending |
| windows-2025 | x86_64-pc-windows-msvc | pending | pending |

Intel macOS is excluded: a [hosted Intel runner](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
alone cannot supply the missing [ort-sys 2.0.0-rc.12 prebuilt](https://github.com/pykeio/ort/blob/v2.0.0-rc.12/ort-sys/build/download/dist.txt).
Restore that row only after validating a compatible runtime and native package.

- [ ] Confirm release approval covers hosted runner use. Dispatch CI and
      Release manually on the candidate commit. Neither dispatch signs or
      publishes, even when a tag is selected.
- [ ] Confirm four unsigned archives, each with its own SHA-256 sidecar.
      Each archive includes README, LICENSE, the binary, a Cargo package
      inventory (not a full SBOM) and build metadata (not an attestation).
- [ ] Check each build log for the unpacked smoke result. The runner verifies
      the checksum, file list and contents, then runs the archived binary in
      a fresh fixture outside the checkout. It exercises version, help, init
      dry-run, chunking, and `models download --lite`. The smoke explicitly
      selects BGE and checks both model files against hashes from a
      [reviewed revision](https://huggingface.co/BAAI/bge-small-en-v1.5/tree/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a)
      before indexing. It lists and calls all five MCP tools: index, semantic
      search, prompt context, failure context and exact Python symbol lookup.
      It does not exercise the default Jina model.

## Tag and GitHub Release

- [ ] Confirm the Cargo package and binary version match the intended tag.
      The draft notes alone do not change the version. Only a newly pushed
      matching `v<version>` tag can reach the signing and publishing job.
- [ ] Create the signed/annotated `v0.4.0` tag only after approval.
- [ ] Push the tag.
- [ ] Confirm tag-triggered `.github/workflows/release.yml` succeeds.
- [ ] Verify checksums:

```bash
shasum -a 256 -c *.sha256
```

- [ ] Verify each archive's Sigstore signature and certificate (`.sig`, `.pem`)
      against the tag workflow identity. Check GitHub Release contents and notes.

## Public visibility gate (`6.6`)

- [ ] Curate `VEKTOR_PRD.md` and any competitive strategy notes before exposing
      the repository.
- [ ] Confirm unauthenticated install path on a fresh machine.
- [ ] Flip repository visibility only after explicit authorization.
