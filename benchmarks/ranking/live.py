"""Live trace2code capture. Only path/range evidence and counters leave memory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import sqlite3
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "graph"))
from capture import ARB, MODEL, MODEL_HASHES, PINS, get, sha, snapshot
from score import BUDGETS, ENC, Span, pack

PINS.update({name: digest for digest, name in
             (row.split() for row in (HERE / "SHA256SUMS").read_text().splitlines())})
SPLITS = {
    "dev": ["08d24e63e480c9447082ccfb"],
    "heldout-go": ["035c3b77d35f10df09605eff", "0765b7d2a08dd5736ac91857"],
    "heldout-python": ["c727abdbfcdfc9879df581d2"],
}


SPACES = ("bge-mean", "bge-cls")


def identity(executable, space):
    with executable.open("rb") as stream:
        binary_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    return dict(embedding_space=space, binary_sha256=binary_hash)


def encode_record(raw, provenance):
    positions = {name: i for i, name in enumerate(raw["eligible"])}
    spans = [[positions[p], a, b] for p, a, b in raw["ranked_spans"]]
    return json.dumps({**raw, **provenance, "ranked_spans": spans},
                      sort_keys=True, separators=(",", ":")) + "\n"


def arb_rows(member):
    bundle = get("data/arb.tar.zst", ARB)
    data = subprocess.check_output(["tar", "--zstd", "-xOf", str(bundle), "./"+member])
    return [json.loads(line) for line in data.splitlines()]


def tasks(split):
    rows = arb_rows("benchmark/v2_trace2code/samples.jsonl")
    by_id = {x["id"]: x for x in rows}
    for key in SPLITS[split]:
        row = by_id[key]
        yield row, json.dumps(row["query"], ensure_ascii=False, sort_keys=True)


def read_reply(child, method, budget):
    line = child.stdout.readline()
    try:
        return json.loads(line)
    except json.JSONDecodeError:
        if not line:
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        # Never include task source, process stderr or raw reply in diagnostics.
        raise RuntimeError(f"{method} budget={budget}: invalid MCP JSON, "
                           f"chars={len(line)}, exit={child.poll()}") from None


def context(exe, root, env, query, budget, *, trace_candidates=True, **options):
    args = dict(path=str(root), query=query, token_budget=budget,
                bypass_cache=True, **options)
    if trace_candidates:
        args["trace_candidates"] = True
    messages = [
        dict(id=1, method="initialize", params=dict(protocolVersion="2024-11-05",
             capabilities={}, clientInfo=dict(name="ranking-pilot", version="1"))),
        dict(method="notifications/initialized", params={}),
        dict(id=2, method="tools/call", params=dict(name="get_context_for_prompt", arguments=args)),
    ]
    with subprocess.Popen([exe, "serve", "--transport", "stdio"], env=env,
                          text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as child, selectors.DefaultSelector() as wait:
        wait.register(child.stdout, selectors.EVENT_READ)
        try:
            for message in messages:
                print(json.dumps(dict(jsonrpc="2.0", **message)), file=child.stdin, flush=True)
                if "id" in message:
                    if not wait.select(timeout=240):
                        raise TimeoutError("MCP response")
                    reply = read_reply(child, message["method"], budget)
                    if reply.get("id") != message["id"] or "error" in reply:
                        raise RuntimeError("Invalid MCP response")
            response = reply["result"]["structuredContent"]
            child.stdin.close()
            if child.wait(timeout=30):
                raise RuntimeError("MCP child failed")
        finally:
            if child.poll() is None:
                child.kill()
    meta = response["metadata"]
    if meta["cache_hit"] or meta["index_status"] != "full":
        raise RuntimeError("Expected fresh full index")
    return meta, response["context"]


def check_span(span, source):
    if span.file not in source or not 1 <= span.start <= span.end <= len(source[span.file]):
        raise ValueError(f"Invalid or ineligible range: {span}")


def measure(hits, source, cap):
    complete, rendered, wire = [], [], []
    canonical = True
    partial = 0
    for hit in hits:
        path = hit["file"]
        a, b = map(int, hit["lines"].split("-"))
        check_span(Span(path, a, b), source)
        raw = hit["content"]
        rendered.append(f"{path}:{a}-{b}\n{raw}")
        expected = source[path][a-1:b]
        wire.append((path, a, b, len(raw)))
        joined = "\n".join(expected)
        canonical &= raw == joined
        # Joining a slice ending in an empty line produces "...\n";
        # splitlines() alone silently loses that last, cited blank line.
        observed = expected if raw == joined else raw.splitlines()
        if (len(observed) != len(expected) or observed[:-1] != expected[:-1]
                or not observed or not expected[-1].startswith(observed[-1])):
            raise ValueError(f"Citation mismatch: {path}:{a}-{b}, got {len(observed)} lines")
        if observed[-1] != expected[-1]:
            b -= 1
            partial += 1
        if a <= b:
            complete.append(Span(path, a, b))
    text = "\n\n".join(rendered)
    # The live product budgets joined source only. Never count a partial line
    # as complete; label any header-aware derivative as a separate replay.
    packet, _ = pack(source, complete, cap)
    result = dict(rendered_tokens=len(ENC.encode_ordinary(text)), sha256=sha(text.encode()),
                  partial_lines=partial, complete=complete, strict_replay=packet)
    if not canonical:
        result["wire"] = wire
    return result


def validate_packet(packet, source, cap):
    # Full slices are implicit; noncanonical slices retain only character counts.
    wire = packet.get("wire", [(p, a, b, None) for p, a, b in packet["complete"]])
    hits = []
    for path, a, b, length in wire:
        check_span(Span(path, a, b), source)
        text = "\n".join(source[path][a-1:b])
        if length is not None:
            if not 0 <= length <= len(text)+1:
                raise ValueError("Bad source prefix length")
            text = (text + "\n")[:length]
        hits.append(dict(file=path, lines=f"{a}-{b}", content=text))
    content = "\n".join(hit["content"] for hit in hits)
    actual = dict(source_tokens=len(ENC.encode_ordinary(content)), **measure(hits, source, cap))
    if json.loads(json.dumps(actual)) != packet:
        raise ValueError("Live packet or replay mismatch")


def check_manifest(names, counts):
    # A secret skip can denote a whole file OR a filtered chunk. Only use
    # full-document comparators if every skip is accounted for by a file.
    if (counts["failed"] or not counts["embeddings"] or names != sorted(set(names))
            or len(names) != counts["changed"]
            or counts["files"] - len(names) != counts["skipped_secrets"]):
        raise ValueError("Incomplete or partially filtered file manifest")


def check_space(metadata, space):
    expected = {"bge-mean": MODEL, "bge-cls": MODEL + "#onnx-cls-v1"}
    if metadata["model_name"] != expected[space]:
        raise ValueError("Unexpected pooling identity in vector metadata")


def capture(exe, models, files, query, space):
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        root, data = home / "source", home / "data"
        data.mkdir()
        (data / "models").symlink_to(models)
        for path, body in files.items():
            dst = root / path
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(body)
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "LD_LIBRARY_PATH")}
        env.update(HOME=str(home), VEKTOR__INDEX__DATA_DIR=str(data),
                   VEKTOR__EMBEDDING__BACKEND="onnx", VEKTOR__EMBEDDING__ONNX_MODEL=MODEL,
                   VEKTOR_LOG="warn", RAYON_NUM_THREADS="2",
                   VEKTOR__EMBEDDING__FALLBACK_TO_ONNX="false", RUST_MIN_STACK="16777216")
        out = subprocess.run([exe, "index", str(root)], env=env, text=True,
                             capture_output=True, check=True, timeout=3600).stdout
        counts = {k: int(v) for k, v in re.findall(r"^(\w+): (\d+)$", out, re.M)}
        index = data / sha(str(root).encode())
        check_space(json.loads((index / "vector_meta.json").read_text()), space)
        with sqlite3.connect(index / "state.db") as db:
            names = [p for p, in db.execute(
                "SELECT rel_path FROM file_hashes WHERE status='indexed' ORDER BY rel_path")]
        check_manifest(names, counts)
        source = {p: files[p].decode(errors="replace").splitlines() for p in names}
        packets = {}
        ranks = None
        for cap in BUDGETS:
            meta, hits = context(exe, root, env, query, cap)
            trace = [Span(*s) for s in meta["ranked_spans"]]
            for s in trace:
                check_span(s, source)
            if ranks is not None and trace != ranks:
                raise ValueError("Candidate order changed between budgets")
            ranks = trace
            packets[cap] = dict(source_tokens=meta["total_tokens"], **measure(hits, source, cap))
        return dict(index=counts, eligible=names, ranked_spans=ranks, packets=packets,
                    model=MODEL, query_sha256=sha(query.encode()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("executable", type=Path)
    parser.add_argument("models", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("split", choices=SPLITS)
    parser.add_argument("--space", required=True, choices=SPACES, help="Declared pooling in this build")
    args = parser.parse_args()
    provenance = identity(args.executable, args.space)
    for relative, checksum in MODEL_HASHES.items():
        path = args.models / MODEL.replace("/", "--") / relative
        if sha(path.read_bytes()) != checksum:
            raise ValueError(f"Unexpected BGE model file: {relative}")
    args.output.mkdir(exist_ok=True, parents=True)
    for sample, query in tasks(args.split):
        key, repo, commit = sample["id"], sample["repo"], sample["base_commit"]
        print("Indexing", key, flush=True)
        raw = capture(args.executable.resolve(), args.models.resolve(), snapshot(repo, commit), query, args.space)
        record = dict(id=key, repo=repo, base_commit=commit, split=args.split, **raw)
        (args.output / f"{key}.json").write_text(encode_record(record, provenance))
        print("Captured", key, raw["index"], len(raw["ranked_spans"]), flush=True)
