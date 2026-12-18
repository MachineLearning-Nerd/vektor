# Replay the fresh source-window transfer screen

Run from the parent `source_windows` directory; read [frozen protocol](FREEZE.md), [method](../METHOD.md) and [native requirements](../native/NATIVE.md). No API credentials or inference service required. The native arm uses an actual, pinned local BGE embedding model, not mocked vectors. Supply the Git snapshots and local tokenizer assets as documented. Use an empty, outside-the-repo run directory. **Do not publish raw native or emitted candidate JSON**: both contain source. No target code or tests are executed.

```sh
python -B screen/prepare.py --snapshots "$RUN/blind"
python -B native/native_replay.py --queries screen/queries.json --snapshots "$RUN/blind" \
  --binary "$VEKTOR" --models "$MODELS" --ort "$ORT" \
  --work "$RUN/indexes" --output "$RUN/native" --cap 2000 --workers 1
python -B native/stock_audit.py "$RUN/native" screen/queries.json "$RUN/native_audit.json"
python -B screen/score_transfer.py --candidate source_windows.py --ref55 "$REF55" \
  --snapshots "$RUN/blind" --native "$RUN/native" --output "$RUN/verified.json"
python -B screen/package_results.py "$RUN/verified.json" "$RUN/published"
diff screen/case_receipts.jsonl "$RUN/published/case_receipts.jsonl"
diff screen/summary.json "$RUN/published/summary.json"
python -B screen/render_tables.py
(cd screen && python -B -m unittest -v test_score_transfer)
```

`REF55` is the pinned helper directory in [the method](../METHOD.md), not a live branch. The only input handed to the native retriever and every candidate is the pre-fix tree, ordinary prompt and frozen retrieval configuration; only native scoped retrieval is told the predeclared package directory. The independent evaluator joins the captured answer with `anchors.json` only after retrieval. Changed old lines that survive merely as boundary-whitespace-trimmed text are not credited. Each receipt has per-arm packet digests, source path indexes and line spans, exact hits, and actual rendered tokens (not estimated model spend).

To rederive all 36 grader labels, create **separate** Git directories under `$GRADER/t01` … `$GRADER/t12` with both `queries.json:base` and `anchors.json:fix` available and run `python -B screen/check_markers.py "$GRADER"`. Do not place fixes in the retrieval trees. Head and tree IDs are recorded to distinguish benchmarks using different commits of the same library.
