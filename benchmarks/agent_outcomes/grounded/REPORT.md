# Known-location source window pilot

**Decision: report only.** Do not add a tool or change default ranking based on this pilot. Use the existing exact Python resolver and good shell navigation in a paired agent benchmark before implementing another body reader.

Eight hand-authored known-location cases across eight Git blobs (Requests, Flask, Go's `httptest`, and Vektor Rust) were frozen together with source identities, expected lines, budget settings, and eight negative controls before the prototype was written or scored. These are selected public file snapshots, not full-repository execution or a blind random sample. The anchor line itself was not counted as new evidence.

The one-call candidate returned a complete, uniquely named Python declaration when it fit; with an explicit line it returned a single contiguous bounded window, fenced to the named Python definition when supplied. Other languages only used the explicit line. The centered-shell control was also allowed the same explicit anchor or the declaration's start if only a symbol was specified, with the same rendered byte budget and maximum window. The prefix control clips the same known declaration from the start and is **not** current Vektor. It is included only to contrast prefix clipping with precise reads. Full citation blocks were counted in UTF-8 bytes (path and range included, JSON envelope excluded).

| UTF-8 byte cap | Prefix control | Centered shell control | Focused read | Rendered bytes, shell → focused |
|---:|---:|---:|---:|---:|
| 450 | 6/63 | 38/63 | 41/63 | 3,384 → 2,983 (−11.8%) |
| 1,200 | 21/63 | 54/63 | 58/63 | 9,445 → 8,620 (−8.7%) |

All six explicit line reads tied centered shell for annotated lines at both caps; the source of the aggregate coverage gains was the two symbol-only Python cases. One over-budget symbol-only case returned no source at 450 and also explains much of the byte reduction at that cap. On `go-server-shutdown`, both centered and focused returned only 2/7 lines at both caps: a single point could not recover distant cleanup. This argues against shipping a body-read tool from these samples or using a clipped packet as if it were complete evidence. The eight controls passed (ambiguous overload, missing/wrong symbol, byte cap, over-budget definition with no explicit point, invalid/out-of-range point, and digest-stale abstention).

An independent native calibration against Vektor `dbfd9ae3cbf3760e4bd9e12d6bf825bdfd5cd0b4` called `resolve_python_symbol` through stdio for the four known Python definitions. At both 2,000 and 8,000 cl100k_base context tokens it returned all 32 annotated lines and complete, verbatim ranges for 92, 248, 449, and 494 tokens, respectively. Four exact-boundary successes and four one-token-under refusals passed. The same running server read a same-size Python edit with the previous mtime restored, without using an index. Warm-up was disabled only in this disposable process; these exact-source calls used no external services or weights. This native count excludes JSON, history, retries and model output.

**Limits:** Anchors are given, not discovered; no coding agent attempted repairs; no hidden tests or Codanna runs; UTF-8 counts are not tokenizer counts. The experiment does not prove equal bug-fix rates, any total-model-token savings, or generalized precision. No new runtime behavior is proposed.

## Replay

Use Python 3.10+ and local clones that already have the four frozen revisions. The preparation script checks each Git blob before writing a disposable snapshot; it does not execute imported source. Do not commit the copied `sources/` directory or raw `results.json` with upstream code. The compact results omit source text.

```sh
python3 -B prepare_sources.py --requests /path/requests --flask /path/flask --go /path/go --vektor /path/vektor
python3 -B -m unittest -v
python3 -B grounded_read.py > results.json
python3 -B native_known_file.py /absolute/path/vektor /absolute/path/onnxruntime/lib
```
