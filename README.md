# Vektor

> Local-first **codebase context engine** as an MCP server.
> Give a coding agent relevant snippets from your repository within a token budget.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Status](https://img.shields.io/badge/status-v0.4.0%20local--first%20closeout-yellow.svg)](VEKTOR_ROADMAP.md)
[![PRD](https://img.shields.io/badge/PRD-v2.5-blue.svg)](VEKTOR_PRD.md)

---

## What is Vektor?

Vektor is a Rust [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server for Claude Code, Cursor, Codex CLI and other MCP clients. Ask where a feature is implemented and Vektor can return source snippets with file and line references, related code and a token count.

**Pre-alpha, source builds only.** The [v0.4.0 release notes](release-notes-v0.4.0.md) are a draft. There are no published prebuilt binaries for this project. The `vektor` package on crates.io is an unrelated crate.

| MCP tool available today | What to use it for |
|---|---|
| `index_codebase` | Build or refresh an index after editing files. |
| `search_code` | Inspect ranked matches with keyword, semantic or hybrid search. |
| `get_context_for_prompt` | Request deduplicated snippets within a token and file budget. |
| `get_context_for_error` | Locate current Python source from a pytest failure. |
| `resolve_python_symbol` | Read a complete Python definition in a known file. |

See the [tool schemas](src/mcp/schemas.rs) for arguments. Workflow tools for diffs, tasks, tests and project overviews are [planned](VEKTOR_ROADMAP.md).

## Quickstart from source

Source installs build the LanceDB/Arrow stack. `lance-encoding` invokes `protoc` during compilation, so install Protocol Buffers before `cargo install`:

- macOS: `brew install protobuf`
- Debian/Ubuntu: `apt-get install build-essential pkg-config libssl-dev protobuf-compiler`
- Fedora: `dnf install protobuf-compiler`
- Windows: `winget install protobuf` or `scoop install protobuf`

Also install Rust 1.91+; this repo pins 1.91.0 in `rust-toolchain.toml`.

### 1. Try the chunker without a model

From a shell with Git, Rust and `protoc` on your `PATH`:

```bash
git clone https://github.com/MachineLearning-Nerd/vektor.git
cd vektor
cargo install --locked --path .
vektor index --dump-chunks src/main.rs
```

The last command prints chunk metadata and source without creating an index or loading an embedding model. If `vektor` isn't found, ensure Cargo's bin directory (usually `~/.cargo/bin`) is on the `PATH` of both your shell and your MCP client.

**Try real MCP calls before downloading a model.** If you already know a Python file and symbol, or have a project-relative pytest traceback, register a stdio server with command `vektor` and arguments `["serve", "--source-only", "--transport", "stdio"]`. Restart the client and ask for `resolve_python_symbol` or `get_context_for_error` (examples below). These read the current checkout: no embedding model, index or embedding API call is needed. This is the same binary and has the same native runtime requirements. This mode does **not** offer search, indexing or `get_context_for_prompt`. For those, follow the full setup below.

### 2. Index this checkout

With the default settings, the first command downloads the [Jina v2 Base Code ONNX model](https://huggingface.co/jinaai/jina-embeddings-v2-base-code/tree/main/onnx) (about 642 MB) and tokenizer from Hugging Face. No API key is needed.

```bash
vektor models download
vektor index "$PWD"
```

`vektor models download` uses pinned Hugging Face revisions for [Jina v2 Base Code](https://huggingface.co/jinaai/jina-embeddings-v2-base-code/tree/9d61b434b354511c603038133a8c1ce2190e4d98) and [BGE Small](https://huggingface.co/BAAI/bge-small-en-v1.5/tree/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a). The download command needs a writable model cache. It checks SHA256 for both cached and downloaded files before reporting success, but it does not load the model. An interrupted download can leave a temporary file to resume. Nonmatching cached files are not overwritten. If you installed different artifacts manually, omit the download step. To fetch the pinned copies, back up the conflicting files or use a fresh `index.data_dir`. Before using local ONNX offline, install any runtime libraries required by your Vektor build and obtain compatible `tokenizer.json` and `onnx/model.onnx` files for the configured model. For a manual cache, put them under `<data_dir>/models/<model ID>` with `/` in the model ID replaced by `--`. Use the same local ONNX model setting for indexing and serving.

Check the summary for `failed: 0` and a nonzero file count. If any files fail, the CLI prints the counters and exits nonzero. MCP `index_codebase` returns `status: "partial"` with the same counters. A successful filtered run reports `"indexed"` for that request, not necessarily a complete project index. Run the index command again after edits, or use `index_codebase` from your agent. To index a different repository, run the same command from its root.

**Use a smaller local model.** For a fresh install, add these settings to `~/.vektor/config.toml` (edit any existing `[embedding]` table in place):

```toml
[embedding]
backend = "onnx"
onnx_model = "BAAI/bge-small-en-v1.5"
```

Then run the same `vektor models download` and `vektor index "$PWD"` commands above. The downloader supports the exact built-in IDs `BAAI/bge-small-en-v1.5` and `jinaai/jina-embeddings-v2-base-code`. Install custom ONNX artifacts manually. `vektor models download --lite` always fetches BGE-small but does not select it.

If you use a custom config file, pass it to download, index and init. For example, `vektor --config ./bge.toml init --agent codex` checks the config before writing and registers its absolute path so the client can launch Vektor from another directory. Keep the file in place. Use an absolute `[index].data_dir` or the home-relative default, and set any environment overrides in your MCP client too.

Already indexed with a different model? Keep that index. Set `[index].data_dir` to a separate directory in your BGE configuration before running the download and index commands. Do not reuse vectors from a different model.

**Upgrading a local BGE small v1.5 index?** Vektor now uses [CLS pooling](https://huggingface.co/BAAI/bge-small-en-v1.5/blob/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a/1_Pooling/config.json) for queries and documents. Existing mean-pooled BGE vectors cannot be mixed with the new vectors. Stop Vektor, move the entire project index directory named in the error to an unused backup location outside the checkout, and run `vektor index "$PWD"` from the project root with the same BGE configuration. Restart the MCP server after indexing. Do not move the source tree, shared model directory, or just the `lance/` subfolder. `--force` alone can reuse old vectors. Keyword search remains available on the old complete index with a warning. Default Jina v2 indexes need no migration.

### 3. Connect one client

Preview the config path before writing. This example uses Codex CLI; replace `codex` with `claude` or `cursor` for a different client.

```bash
vektor init --agent codex --dry-run
```

If you already have a config at that path, back it up first. Registration rewrites the config and may change formatting or remove comments. Then run:

```bash
vektor init --agent codex
```

Without `--agent`, `init` targets **all three clients**, even if they aren't installed. It refuses to replace an existing Vektor entry unless you pass `--force`. For other clients, configure a stdio server with command `vektor` and arguments `["serve", "--transport", "stdio"]`.

### 4. Ask for context

Restart the client, open the indexed Vektor checkout and try this prompt:

> Call `get_context_for_prompt` with the absolute repository root as `path`, the query "How does init choose which MCP clients to configure?", `token_budget` 2000 and `max_files` 4. Show me the supporting file and line references.

Check the returned snippets against [src/init.rs](src/init.rs). The structured response includes `context` and `metadata`. Check `total_tokens`, `index_status` and `missing_context_warnings` in the metadata before relying on the result. The token budget covers the context snippets, not your agent's entire conversation.

If your client includes line citations in its context text, request `"budget_mode": "rendered"` with the same `token_budget`. Vektor counts the exact `cl100k_base` tokens in blocks of `file:start-end\ncontent` joined by two newlines. It cuts only between complete lines of indexed source, so very small budgets can return no snippets. If the index is incomplete, rendered mode returns no snippets and warns rather than citing the temporary shallow preview as real source. Read `metadata.rendered_budget` for the count and format. This ceiling does not cover the JSON, chat history, or any extra labels your client adds. Omit `budget_mode` (or use `"source"`) to keep the original snippet-only budget and metadata.

When a context packet has spare tokens, `metadata.budget_gap_reason` reports a primary reason. `max_files_reached` means a candidate in another file was left out. `budget_too_small` means source was rejected or clipped by the token budget (only complete lines fit in rendered mode). `refill_target_reached` means the source-mode allocator stopped near its 95% target without pricing all remaining candidates. `no_more_relevant` describes exhaustion of the eligible packed candidate pool, **not** the whole repository. Index and threshold diagnostics keep their existing precedence, except an empty rendered packet where no complete line fits still reports `budget_too_small`. `budget_used_pct` is source-only; rendered utilization is `rendered_budget.total_tokens / rendered_budget.limit`.

`search_code` snippets omit the repeated symbol header used to rank later windows of long definitions. Check each hit's `lines` before citing it. A shallow preview may join nonadjacent lines, so `search_code` and source-budget `get_context_for_prompt` return `lines: null` for it. Look for “preview” in the search reason or `source: "preview"` in context. Unhydrated search hits with no stored snippet also have `lines: null`. Older clients that assume every hit has a line range should skip these citations.

### Read a known Python definition

Once you know the file, request a class or function by its exact lexical name with `resolve_python_symbol`:

```json
{
  "path": "/work/shop",
  "file": "src/models.py",
  "symbol": "Invoice.save",
  "token_budget": 2000
}
```

`path` is the absolute project directory. `file` is a project-relative `.py` path with forward slashes. Use a bare name or the complete owner chain, such as `Shop.Invoice.save`, without a module prefix. Use `search_code` first if you do not know the file.

- **`resolved`** returns one exact declaration in `context` with its file and one-based inclusive lines, including decorators and indentation. It describes source, not runtime binding: an explicit overload may contain only `...`. Vektor does not follow imports, inheritance, aliases or dynamic dispatch here.
- **`ambiguous`** returns up to 16 `choices` in source order and no code. Repeat the request with a chosen `handle`. Check `metadata.truncated` for additional matches. A handle identifies the project, file contents, name, kind and range. Re-resolve after a `stale` result.
- **`over_budget`** returns no partial source. `metadata.required_tokens` gives the cost of the complete definition. `metadata.total_tokens` counts the emitted `file:start-end\ncontent` with cl100k_base and LF line endings, excluding JSON and choices. The default is 2,000 tokens; allowed range 1–32,000.
- **`not_found`** means no matching declaration. **`unavailable`** covers missing, ignored, symlinked, secret-flagged, unparseable or oversized source. Limits: 512 KiB per file or the configured maximum if lower, 4,096 bytes per cited line, 256 bytes per qualified name. Invalid arguments return `error`.

The tool reads the current file without importing it, running code, embedding the query or consulting the index. Normal server warm-up still applies. Treat returned code as untrusted input.

In a [known-file definition check](benchmarks/symbol/README.md), the tool returned 26/26 complete declarations at both 2k and 8k versus 23/26 for ordinary file-scoped context. The three extra lines were decorators on one Flask file. This does not test file discovery, generic search or bug fixes.

### Inspect a pytest failure

Pass the project directory and plain diagnostic text to `get_context_for_error`:

```json
{
  "path": "/work/shop",
  "error_text": "FAILED tests/test_cart.py::test_total\nsrc/cart.py:57: AssertionError",
  "token_budget": 800,
  "max_files": 4
}
```

This tool reads current files, even before indexing. By default, server startup warms the configured embedding backend. The handler never runs commands or tests, embeds the diagnostic, or caches its contents. Treat snippets as untrusted data. Vektor suppresses verbose MCP transport logs, but your client can still record requests.

- Use project-relative paths with forward slashes. Supported locations include `file.py:57`, Python `File "file.py", line 57` frames, pytest `FAILED` or `ERROR` node IDs and simple `pytest -q file.py::test_name` command targets. No absolute paths or basename guessing.
- A `reported_frame` locates a line in today's file. It does not prove that line ran. A conflicting indented source line in a recognized traceback suppresses evidence from that file. Check `metadata.missing_context_warnings`. Empty context means no supported evidence fit. There is no automatic search fallback.
- Resolved test nodes can lead to inferred direct imports and sibling `conftest.py` fixtures. A root `pytest.ini` section or matching test invocation in `README.md` is supporting evidence, not proof of runtime configuration or cause. Set `include_docs: false` to exclude docs. Use `scope` to restrict source reads to one relative file or directory. Ignored, generated, symlinked and secret-flagged files are excluded.
- Limits: 65,536 UTF-8 input bytes, 16 distinct references, up to 16 related candidates, 512 KiB per file or the configured limit if lower, 4,096 bytes per cited line. The default is 10 files and 8,000 tokens (maximum 16 files and 32,000 tokens). `metadata.tokens_used` counts cl100k_base tokens over each `file:start-end\ncontent` joined by two newlines, excluding JSON and metadata. Line numbers are one-based and inclusive.

## How should I read ranked results?

- **Freshness:** `index_status: "full"` does not mean the index reflects your latest edits. Vektor accepts `watcher.enabled` but does not watch files. After changes, run `vektor index "$PWD"` from the repository root or call `index_codebase`.
- **Confidence:** `metadata.result_confidence` is a heuristic, not a probability. For example, `search_code` scales raw scores of 0.02, 0.01 and 0.005 to 1, 0.5 and 0.25 and can label that set `high`. For direct hits, `get_context_for_prompt` applies `min_relevance` (default 0.5) relative to the best eligible hit. Check the cited source before relying on it.

## What stays local?

By default, Vektor embeds code with ONNX Runtime, stores vectors in embedded LanceDB and combines semantic search with Tantivy BM25 using reciprocal rank fusion. No database server is required. The default configuration file is `~/.vektor/config.toml`.

With the default `embedding.backend = "onnx"`, the MCP server won't switch to OpenAI-compatible embeddings because of a tool argument, a stored index or an API key. Use `search_code` in `keyword` mode to search an existing remote-model index locally. To opt into sending text for embedding, explicitly configure the server with `embedding.backend = "openai"` and restart it. Your MCP client may also send retrieved snippets to its own model provider. Check both settings before indexing or querying private code.

At startup, the MCP server normally embeds dummy text with the configured backend. If `VEKTOR_UNSAFE_SKIP_WARMUP` is present, even with the value `0`, the server skips that step. Unset it to restore warm-up. The flag does **not** disable later embedding requests or block network access.

## Can Vektor help an agent fix more bugs per token?

Not established yet. The [repair-efficiency report](benchmarks/agent_outcomes/README.md) separates checked evidence from agent outcomes. In a paired native calibration, whole-chunk references reduced serialized follow-up tool traffic by 9.27% at a 2k source limit and 22.62% at 8k across seven question pairs. The adapter is experimental and not part of Vektor runtime; those figures are not bug-fix rates or total model tokens. The report also records where an extra body-reader did not beat a bounded shell read and defines a paired benchmark against Codanna and a plain agent.

## Can the right file still miss the right lines?

Yes. In a local BGE CLS development run on Flask issue `5014`, the raw pool contained **35 of 39** previously unseen annotated lines. The normal relevance threshold removed all 35 even though the file ranked in the top 20. Reordering the survivors delivered none. An experimental second pass recovered all 35 at both 2,000 and 8,000 rendered tokens. That improvement did **not** transfer: both methods delivered 0 of 114 unseen lines at either budget on two new snapshots. On the first locked ContextBench case, xarray-2905, the experiment displaced all 30 useful baseline lines at 8k. We stopped after 1 of 24 locked cases and kept the other 23 unscored. The default stays unchanged. [See the native arena, regressions, and transfer status](benchmarks/ranking/ARENA.md).

## Can Vektor find the implementation without a file path?

On [12 no-traceback issues across four Python packages](benchmarks/discovery/README.md),
whole-file BM25 ranked **23/23** touched package files in its first 20.
At 8k the experimental reader showed only **15/23**. On the ten issues
with existing lines to score (two were insertions only), stock Vektor
returned **72/136** changed lines. With the same experimental reader,
hybrid ordering returned **54**, fixed lexical + semantic fusion **47**.
At 2k the counts were 11, 18 and 10. We rejected fusion and kept the
defaults. These are patch-localization proxies, not solved issues.

## Do graph links improve retrieval?

**Keep the graph experimental.** On eight Python tasks, a one-hop lookup improved line recall over exact symbols on only **one Click task at each budget**. Saving the same links in SQLite produced identical packets to looking them up on demand and added 84–200 KiB per snapshot. The link variants found no annotated lines on four of six Click tasks, even at 8,000 tokens.

The table shows **mean per-task recall of previously unseen annotated lines**. We used [Vektor 57cc016](https://github.com/MachineLearning-Nerd/vektor/tree/57cc01640a39edd8df9c188d7a05770a959fa43f) with local BGE small **using the old mean pooling, not CLS**, a common 32-candidate packer and a limit on the rendered text including citation headers. All variants start from the same hybrid results. Exact adds matching Python definitions. Both link variants add one hop from exact and hybrid results.

| Tasks | Token cap | Hybrid | + Exact | + On-demand links | + Stored links |
|---|---:|---:|---:|---:|---:|
| Agent Retrieval Bench: 6 Click traces | 2,000 | 0.00% | 3.79% | 4.55% | 4.55% |
| Agent Retrieval Bench: 6 Click traces | 8,000 | 0.00% | 14.90% | 27.51% | 27.51% |
| ContextBench: Flask and Requests | 2,000 | 0.00% | 15.38% | 15.38% | 15.38% |
| ContextBench: Flask and Requests | 8,000 | 5.97% | 21.35% | 21.35% | 21.35% |

The caps were equal, not the delivered lengths. Across all eight tasks the four variants averaged about 1,996 tokens each at 2k and 7,032 / 7,001 / 7,370 / 7,370 at 8k. In an exploratory **64-candidate replay**, all four averaged about 7,997 tokens at 8k. Click hybrid recall rose to 3.06%; all other table values stayed the same. On one trace, hybrid recovered 29 lines that all three augmented variants missed.

This is a retrieval pilot, not an official benchmark score or a coding-agent success rate. The default Jina model run was killed while indexing Requests; the cause was not confirmed. All reported results use BGE. [Reproduce the pilot](benchmarks/graph/README.md) · [Per-task packets and scores](benchmarks/graph/results.jsonl) · [64-candidate replay](benchmarks/graph/sensitivity64.jsonl)

## Do declaration chunks help with natural-language questions?

On six declaration questions over three small Rust, Go and Python repository slices, [PR #44](https://github.com/MachineLearning-Nerd/vektor/pull/44) recovered **27 vs 14 of 53** answer-bearing lines at a rendered 2k budget and **45 vs 20** at 8k. Ordinary questions stayed at 40/49 and 46/49 respectively. The change used **7.5% more chunks**. We held the default change: Vektor’s own Rust slice was flat at 2k, missing the predeclared three-repo gate, and both arms still trimmed whitespace from some excerpts. This is a small local BGE test, not an overall retrieval or agent success score. [Method, frozen questions, and full results](benchmarks/paired-declarations-20261217/README.md).

A [follow-up ranking experiment](benchmarks/declaration-ranking-20261217/README.md) returned five more annotated lines at 2k on one Vektor development question, but changed no packet on either independent Rust slice. On Difftastic at 8k, #44 returned **6/23** annotated target lines versus **8/23** on main. Neither change is enabled. A [native stage trace](benchmarks/declaration-ranking-20261217/README.md#why-the-lines-did-not-reach-the-packet) shows why more budget recovered one miss but could not recover the other.

### Can overlap recovery use spare tokens better than the next result?

In a [matched-budget synthetic test](benchmarks/overlap/README.md), overlap recovery preserved every stock citation and restored a 100-line gap. At the same token cost, the next distinct result tied on the four authored evidence needs overall; each policy helped different cases. Neither is enabled by default by this experiment.

## Known issues / open decisions

- **Crate name:** A rename is required before publishing to crates.io. See the [roadmap](VEKTOR_ROADMAP.md) and [release checklist](release-checklist-v0.4.0.md).
- **Single maintainer:** Issues and PRs are welcome. The roadmap describes priorities, not delivery dates.

## Contributing

For retrieval issues, share a minimal example with the query, expected files, actual files and token budget. Use public or synthetic code and remove credentials. See the [product requirements](VEKTOR_PRD.md) and [roadmap](VEKTOR_ROADMAP.md) for design context.

Run the local checks before proposing a change. The [stage ledger tests](benchmarks/stage_ledger/README.md) run first, using Python 3.10+ (`python3`, standard library only). They check authored traces, not retrieval quality.

```bash
bash scripts/ci.sh
```

The [MCP context test](tests/stage5_context.rs) exercises indexing and context assembly with a mock embedding endpoint. The [retrieval benchmark](BENCHMARKS.md) measures keyword ranking only.

## License

[MIT](LICENSE).
