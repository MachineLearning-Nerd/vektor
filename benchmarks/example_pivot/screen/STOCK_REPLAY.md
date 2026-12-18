## Replay stock Vektor on the frozen example-pivot queries

This baseline is the native MCP **get_context_for_prompt** response, not grep, a ranker stub, or a scorer given a gold filename. Inputs are a case ID, clean before-fix project commit/tree, and prose question. Do not give the program reviewer anchors or later source. Set up the frozen Git checkouts under `$SNAPSHOTS/ex01` etc. **Index the full checkouts** with stock filtering, not a special copy restricted to one module or language. Use public evaluation fixtures only.

1. Build Vektor at the `commit` recorded in `provenance.json` with Rust 1.91.0 and its unmodified `Cargo.lock` (`cargo build --locked --bin vektor`). The measured binary used the default features and dev profile with debuginfo disabled; a byte-identical executable is not expected on other hosts. Use local ONNX Runtime 1.24.2. Pre-stage the named BGE CLS model at `$MODELS/BAAI--bge-small-en-v1.5` following its Vektor directory layout. See the SHA-256 values recorded in provenance. Default retrieval logic is unmodified; BGE rather than Vektor’s default Jina model was explicitly selected.
2. Use Python 3.11+ and tiktoken 0.12.0, with the official cl100k ranks already in `$TIKTOKEN_CACHE_DIR`. Set `$VEKTOR` to the native binary, `$ORT` to the runtime library directory, `$QUERIES` to the frozen input JSON array, and `$RUN` to an empty scratch directory outside all benchmark checkouts. The runner rejects optimized Python, dirty sources, nonempty output directories, or mismatched tokenizer/model hashes. No remote model or API key is used.
3. Run from a shell using two fixed logical CPUs if possible:

```sh
python3 stock_replay.py --queries "$QUERIES" --snapshots "$SNAPSHOTS" \
  --binary "$VEKTOR" --models "$MODELS" --ort "$ORT" \
  --work "$RUN/indexes" --output "$RUN/raw-packets" --workers 1 --cap 2000
```

Each case starts with a fresh index and a separate MCP stdio process; stock settings are retained except local BGE, isolated data directory, rendered mode, 2,000-token cap, and cache bypass. A conclusive native packet requires full publication and no indexing failures. Each response is independently retokenized using cl100k over `path:start-end\ncontent` blocks joined by two newlines, checked against the server's rendered token count and cap, and audited against the checkout. `boundary_trim` records only boundary spaces or tabs; `source_mismatch` records more substantial differences, not silently counted as verbatim source. Wire request/response totals include JSON-RPC wrapping; they are separate from rendered tokens and are not model input/output usage.

The raw packets and serving/index logs include source or environment-specific paths: keep those local. Publish normalized metrics and hashes, not upstream source trees, generated database files, model weights, or raw tool packets. Timing is descriptive, not a latency benchmark. If the candidate spends some of the user-visible cap on its failed attempt, charge that first and apply the same final whole-line packet renderer across arms before scoring.
