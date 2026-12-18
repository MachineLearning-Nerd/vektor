"""Replay two public Vektor development questions and verify that tracing is neutral."""
import argparse
import hashlib
import itertools
import json
import os
from pathlib import Path
import select
import subprocess
import tempfile
import tomllib


HERE = Path(__file__).resolve().parent
CASES = ("vp1", "vp2")
BUDGETS = (2000, 8000)
SOURCE_HASH = "b7879371f7086b8b021cbc8d8698601e9a3daf9224c9a0d64b798b77414622c9"
MODEL = "BAAI/bge-small-en-v1.5"
MODEL_FILES = {
    "onnx/model.onnx": "828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35",
    "tokenizer.json": "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
}
CACHE_KEY = hashlib.sha1(
    b"https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken"
).hexdigest()
CACHE_SHA256 = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"
STAGES = (
    "channels", "fused", "assembled_pool", "scoped", "threshold", "dedup", "prepack", "emitted",
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def frozen_inputs(manifest, root, models):
    require(file_sha(manifest) == SOURCE_HASH, "Frozen manifest checksum mismatch")
    frozen = json.loads(manifest.read_text())
    corpus = frozen["corpora"]["V"]
    paths = {corpus["dir"] + name: sha for name, sha in corpus["files"].items()}
    require(
        set(paths) == {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()},
        "Expected only the four frozen Vektor files",
    )
    sources = {}
    for name, expected in paths.items():
        body = (root / name).read_bytes()
        hdr = f"blob {len(body)}".encode() + bytes(1)
        require(hashlib.sha1(hdr + body).hexdigest() == expected, f"Corpus drift: {name}")
        sources[name] = body.decode("utf-8").replace("\r\n", "\n").split("\n")
    for name, expected in MODEL_FILES.items():
        require(file_sha(models / MODEL.replace("/", "--") / name) == expected, f"Model drift: {name}")
    selected = [c for c in frozen["cases"] if c["id"] in CASES]
    gold = {}
    for case in selected:
        gold[case["id"]] = set()
        for placement in case["gold"].split(";"):
            file, positions = placement.split(":")
            for r in positions.split(","):
                lo, hi = map(int, r.split("-"))
                gold[case["id"]].update((corpus["dir"] + file, n) for n in range(lo, hi + 1))
    return sources, selected, gold


def local_tokenizer():
    cache = os.environ.get("TIKTOKEN_CACHE_DIR")
    require(cache and (Path(cache) / CACHE_KEY).is_file(), "Set TIKTOKEN_CACHE_DIR to a prepopulated cache")
    require(file_sha(Path(cache) / CACHE_KEY) == CACHE_SHA256, "cl100k_base cache checksum mismatch")
    import tiktoken
    return tiktoken.get_encoding("cl100k_base")


def validate_config(config, models):
    cfg = tomllib.loads(config.read_text())
    data = Path(cfg["index"]["data_dir"])
    require(data.is_absolute() and data.is_dir(), "Expected an existing absolute index data_dir")
    require((data / "models").resolve() == models, "Config must point to the verified model cache")
    require(
        cfg == {"embedding": {"backend": "onnx", "onnx_model": MODEL}, "index": {"data_dir": str(data)}},
        "Expected the original replay settings with no config overrides",
    )
    return data.resolve()


def execute(exe, config, root, cases):
    """Read one JSON-RPC response at a time and retain per-request probe records."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(config.parent),
        "LD_LIBRARY_PATH": os.environ.get("VEKTOR_BENCH_ORT", os.environ.get("LD_LIBRARY_PATH", "")),
        "RUST_MIN_STACK": "16777216",
        "RAYON_NUM_THREADS": "2",
        "TOKENIZERS_PARALLELISM": "false",
        "OMP_NUM_THREADS": "2",
        "OPENBLAS_NUM_THREADS": "1",
    }
    cmd = [str(exe), "--config", str(config), "serve", "--transport", "stdio"]
    with tempfile.TemporaryFile("w+b") as log, subprocess.Popen(
        cmd, cwd=config.parent, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
        bufsize=0,
    ) as proc:
        sequence = itertools.count(1)

        def rpc(method, params, request=True):
            call = {"jsonrpc": "2.0", "method": method, "params": params}
            if request:
                call["id"] = next(sequence)
            proc.stdin.write((json.dumps(call) + "\n").encode())
            if not request:
                return None
            while True:
                require(select.select([proc.stdout], [], [], 120)[0], "MCP timed out")
                line = proc.stdout.readline()
                require(line, "MCP closed stdout")
                reply = json.loads(line)
                if reply.get("id") == call["id"]:
                    require("error" not in reply, f"MCP error: {reply}")
                    return reply["result"]

        try:
            rpc("initialize", {
                "protocolVersion": "2024-11-05", "capabilities": {},
                "clientInfo": {"name": "declaration-ranking-diagnosis", "version": "1"},
            })
            rpc("notifications/initialized", {}, request=False)
            records = {}
            for case, cap in itertools.product(cases, BUDGETS):
                offset = os.fstat(log.fileno()).st_size
                result = rpc("tools/call", {"name": "get_context_for_prompt", "arguments": {
                    "path": str(root), "query": case["query"], "token_budget": cap,
                    "budget_mode": "rendered", "bypass_cache": True,
                }})
                require(not result.get("isError"), f"Context failure: {result}")
                pkg = result["structuredContent"]
                meta = pkg["metadata"]
                require(meta["index_status"] == "full" and not meta["cache_hit"], "Expected a full uncached packet")
                length = os.fstat(log.fileno()).st_size - offset
                chunk = os.pread(log.fileno(), length, offset)
                stages = [json.loads(line[4:]) for line in chunk.splitlines() if line.startswith(b"V44 ")]
                records[(case["id"], cap)] = (pkg, stages)
            return records
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def packet_bytes(package, sources, encoder, cap):
    parts = []
    for chunk in package["context"]:
        f, r, body = chunk["file"], chunk["lines"], chunk["content"]
        lo, hi = map(int, r.split("-"))
        require(f in sources and 1 <= lo <= hi <= len(sources[f]), "Invalid citation range")
        source = "\n".join(sources[f][lo - 1:hi])
        require(
            source.count("\n") == body.count("\n") and source.strip(" \t") == body.strip(" \t"),
            f"Nonverbatim citation (except boundary spaces or tabs): {f}:{r}",
        )
        parts.append(f"{f}:{r}\n{body}")
    packet = "\n\n".join(parts)
    tokens = len(encoder.encode_ordinary(packet))
    require(
        tokens == package["metadata"]["rendered_budget"]["total_tokens"] <= cap,
        "Rendered token mismatch",
    )
    return packet.encode("utf-8"), tokens


def count_rows(rows, gold, top=None):
    matches = set()
    occurrences = []
    for rank, row in enumerate(rows, 1):
        if isinstance(row, dict):
            row = [row[k] for k in ("chunk_id", "file", "start_line", "end_line", "symbol", "score")]
        chunk_id, file, lo, hi, symbol, value = row
        hit = {(f, n) for f, n in gold if f == file and lo <= n <= hi}
        if hit:
            info = dict(rank=rank, id=chunk_id, file=file, start=lo, end=hi, symbol=symbol,
                        value=value, gold_count=len(hit))
            if top:
                info["normalized"] = value / top
            occurrences.append(info)
            matches.update(hit)
    return dict(count=len(rows), gold=len(matches), occurrences=occurrences)


def reduce_arm(arm, clean, traced, sources, gold, encoder):
    for (case, cap), (package, no_stages) in clean.items():
        reference = packet_bytes(package, sources, encoder, cap)
        trace_package, trace = traced[(case, cap)]
        require(not no_stages and tuple(s["stage"] for s in trace) == STAGES, "Missing or unexpected stages")
        packet, tok = packet_bytes(trace_package, sources, encoder, cap)
        require((packet, tok) == reference, "Traced and clean packets differ")
        emitted = "\n\n".join(
            f"{h['file']}:{h['start_line']}-{h['end_line']}\n{h['content']}" for h in trace[-1]["rows"]
        )
        require(emitted.encode("utf-8") == packet, "Emitted trace disagrees with the MCP packet")
        raw, *rest = trace
        stages = {k: count_rows(raw[k], gold[case]) for k in ("sem", "kw")}
        require(len(raw["sem"]) == len({h[0] for h in raw["sem"]}), "Duplicate dense candidate ID")
        for s in rest:
            top = max((r[-1] for r in s["rows"]), default=None) if s["stage"] == "scoped" else None
            stages[s["stage"]] = count_rows(s["rows"], gold[case], top)
        yield dict(
            arm=arm, case=case, cap=cap, sha256=hashlib.sha256(packet).hexdigest(), tokens=tok,
            channel_cap=raw["candidate_limit"], pool_cap=raw["top_k"], stage=stages, parity=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=HERE.parent / "paired-declarations-20261217" / "frozen.json")
    parser.add_argument("--corpus", required=True, type=Path)
    parser.add_argument("--models", required=True, type=Path)
    for arm in ("a", "b"):
        parser.add_argument(f"--{arm}", nargs=3, required=True, type=Path, metavar=("BIN", "TRACE_BIN", "CONFIG"))
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    root, models = args.corpus.resolve(), args.models.resolve()
    sources, cases, gold = frozen_inputs(args.manifest, root, models)
    encoder = local_tokenizer()
    arms = [[p.resolve() for p in getattr(args, name)] for name in ("a", "b")]
    require(
        len({validate_config(config, models) for _, _, config in arms}) == 2,
        "Use separate index data directories for A and B",
    )
    rows = []
    for arm, (exe, probe, cfg) in zip(("a", "b"), arms):
        clean, traced = (execute(binary, cfg, root, cases) for binary in (exe, probe))
        rows.extend(reduce_arm(arm, clean, traced, sources, gold, encoder))
    with args.out.open("x") as output:
        json.dump(rows, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
