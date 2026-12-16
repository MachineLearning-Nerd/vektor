# Exact Python lookup when the file and name are known

This is a **development microbenchmark**, not a test of finding an unknown
file or fixing a bug. The caller supplies a relative file and a qualified
Python name to both Vektor tools. A focused answer should contain one
complete declaration, including decorators, and no unrelated lines.

## Recorded result

26 lookups from nine Python modules: 25 methods and one nested function.
Both Vektor arms already found **all 26 bodies**. The three extra lines
from the new tool were Flask `@setupmethod` decorators. The main measured
benefit is returning far less unrelated source, not discovering more bodies.

| Tool | Complete, incl. decorators | Only the exact range | Target / distinct returned lines | Cited tokens, total |
| --- | ---: | ---: | ---: | ---: |
| Stock prompt, 2k | 23/26 | 0/26 | 371 / 4,221 | 34,801 |
| Stock prompt, 8k | 23/26 | 0/26 | 371 / 6,885 | 57,620 |
| Exact symbol, either cap | 26/26 | 26/26 | 374 / 374 | 3,414 |

At each cap, each arm made 26 MCP calls. With the same canonical citation
format the dedicated tool used about 90% fewer source-packet tokens at 2k
and 94% fewer at 8k. Summed JSON-RPC request + reply tokens were 2,235 +
106,335 (stock 2k), 2,235 + 168,273 (stock 8k), and 1,663 + 14,597
(exact at each cap). These are measured JSON lines including both result
representations, not the tokens a particular client sends to a model.
Paths, timestamps and timing digits can change transport counts. No latency
claim, model-generated answer or agent transcript is implied.

The denominator is 374 AST lines, counted separately per query. The stock
prompt can intentionally include other context. It was restricted to one
file with related expansion and docs disabled. Stock snippets with AST
edge indentation trims (163 at 2k, 245 at 8k) count as line hits if the
rest of the cited lines match. The exact tool had zero such trims.
`complete` means all target lines appeared; `exact` additionally requires
a single matching range. The same-input comparison is **not** against a
minimal AST script or grep plus a reader, both useful alternatives for
this task. It does not change stock routing.

11 separate synthetic controls passed at both caps: five nested/qualified
definitions, four ambiguity cases, one miss and one long definition. The
long definition abstains at 2k and fits at 8k. This is lexical scope, not
runtime binding. Three unanchored prompts were sent to the stock prompt
tool on both builds, not inferred by a router. All six packet hashes matched.
Ten further MCP calls check selection by handle, same-size edits, movement,
symlink, deletion and ignore handling; see [freshness.py](freshness.py).

### Codanna coordinate check, not a tool ranking

We verified the [official v0.18.0 Linux x64 release](https://github.com/bartolli/codanna/releases/tag/v0.18.0)
at `d18ccc5fa71931acd7d998f04f2c48b8e0acb23e`. Codanna's
[find_symbol](https://github.com/bartolli/codanna/blob/d18ccc5fa71931acd7d998f04f2c48b8e0acb23e/src/mcp/tools/symbols.rs#L15-L36)
takes a name, not a file constraint. We used the CLI JSON version, filtered
the returned locations to the provided file, and read source locally only
for a unique in-file match. No extra name retries, semantic search or graph
expansion. All 25 class-method bodies matched. Three Flask decorators fell
outside the reported ranges. The nested function
`copy_current_request_context.wrapper` was not located by this
`Type.member` workflow. That yields 22/26 exact decorator-inclusive ranges
and 368/374 lines. This does **not** show better general search than Codanna.

The 26 CLI calls and 25 unique-match local reads account for both caps,
which reuse identical coordinates. 14,797 CLI JSON output tokens and 497
serialized argument-array tokens are separate from the 3,362 cited reader
tokens per cap. They are not directly comparable to MCP transport.
The original execution used a network-denied process with read-only source
mounts. The portable replay below copies the same files into a fresh
working directory; run in a trusted sandbox. It checks the Linux executable
hash and disables watching and semantic search before indexing. The
recorded CLI times include the process launcher; the portable script also
checks its binary hash at each call. Do not compare those timings. A fresh
index replay reproduced all 74 reader and 160 Vektor packet hashes.

## Reproduce

Check the stored counts and unanchored parity here with Python 3.12:
`python report.py`. [Protocol](PROTOCOL.md), [frozen manifest](freeze.json),
[stock](stock.jsonl), [exact](trial.jsonl), [Codanna reader](codanna.jsonl).
These are new deterministic lookups on previously seen source snapshots,
not blind new repositories. The ledger contains ranges, token counts and
digests, not target source or query responses. No ContextBench labels are
needed. No downloaded project code is imported or executed.

For fresh runs use Linux, Python 3.12, tiktoken 0.12.0 and the
[graph pilot's pinned BGE small files](../graph/README.md#reproduce).
Keep the two executables in separate paths. Build stock at
`6c0f6a5339b5c9240f3f52c005951db710296efb` and the trial here with
`cargo build --locked --bin vektor --features ranking-trace`.
Trace mode is compiled but not requested. Recorded ONNX CPU runs use
BGE CLS, not default Jina. Explicit resolution itself reads current source
directly. Use a clean, writable temporary directory and ordinary Python
with assertions enabled. The scripts refuse to overwrite prior ledgers.

```bash
# From the Vektor checkout; set these to local absolute paths.
export STOCK=/path/to/stock/vektor TRIAL=/path/to/trial/vektor
export MODELS=/path/to/models LD_LIBRARY_PATH=/path/to/onnxruntime/lib
work=$(mktemp -d)
cp benchmarks/symbol/{*.py,freeze.sha256,PROTOCOL.md} "$work/"
cd "$work"
mkdir archives
python - <<'PY'
from fixtures import PINS
from pathlib import Path
from urllib.request import urlopen
for project, (rev, _, _) in PINS.items():
    owner = "psf" if project == "requests" else "pallets"
    with urlopen(f"https://codeload.github.com/{owner}/{project}/tar.gz/{rev}", timeout=180) as response:
        Path("archives", rev+".tgz").write_bytes(response.read(2**20))
PY
python fixtures.py archives roots > freeze.json
sha256sum -c freeze.sha256
python -c 'import os,bench; bench.index(os.environ["STOCK"])'
python bench.py "$STOCK" stock stock.jsonl
python bench.py "$TRIAL" trial trial.jsonl
python freshness.py "$TRIAL"
python report.py
# Optional: use only the official v0.18.0 Linux x64 executable.
# Archive SHA-256: c9c88a2ffc4f7dda6acea9eb6296304d60109abfc82caf5a8856598bb1062a4f
CODANNA=/path/to/codanna python codanna_cli.py
python report.py
```

The source archive checksums in [fixtures.py](fixtures.py) are verified
before reading the nine explicit paths. New generated archive bytes,
changed model artifacts or missing files must be reviewed rather than
silently substituted. Timestamp and ranking ties can change stock order
on rebuilt indexes. Treat any failed or missing case as unscored.
