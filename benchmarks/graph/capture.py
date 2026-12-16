"""Capture real Vektor candidate citations without loading or running task code."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tarfile
import tempfile

import duckdb

MODEL = "BAAI/bge-small-en-v1.5"
MODEL_HASHES = {
    "tokenizer.json": "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
    "onnx/model.onnx": "828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35",
}
HERE = Path(__file__).parent
PINS = {name: sha for sha, name in
        (x.split() for x in (HERE / "SHA256SUMS").read_text().splitlines())}
HF = "https://huggingface.co/datasets/"
ARB = HF + ("eyuansu71/agent_retrieval_bench/resolve/5901e1ee3aff048290db72edf9c63bc498b79ea3/"
            "releases/v2_trace2code/agent_retrieval_bench_v2_trace2code.tar.zst")
CB = HF + ("Contextbench/ContextBench/resolve/c2855792b006af41c67202d33883fb9d46362853/"
           "data/contextbench_verified.parquet")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def get(name, url):
    digest = PINS[name]
    path = Path(name)
    if not path.exists():
        path.parent.mkdir(exist_ok=True)
        subprocess.run(["curl", "-fLsS", "--retry", "2", "--max-time", "300",
                        url, "-o", str(path)], check=True)
    if sha(path.read_bytes()) != digest:
        raise ValueError(f"Checksum mismatch: {name}")
    return path


def cohort():
    # Only the task query crosses into the retriever. Labels stay out of checkout.
    bundle = get("data/arb.tar.zst", ARB)
    rows = subprocess.check_output(["tar", "--zstd", "-xOf", str(bundle),
                                    "./benchmark/v2_trace2code/samples.jsonl"])
    click = sorted((x for x in map(json.loads, rows.splitlines()) if x["repo"] == "pallets/click"),
                   key=lambda x: x["id"])[:6]
    for x in click:
        if set(x["gold"]["root_cause_files"]) != {s["path"] for s in x["gold_spans"]}:
            raise ValueError("Root-cause files differ from span targets")
        yield (x["id"], x["repo"], x["base_commit"],
               json.dumps(x["query"], ensure_ascii=False, sort_keys=True), x["gold_spans"])
    table = get("data/contextbench_verified.parquet", CB)
    tasks = duckdb.execute("""
        SELECT original_inst_id, repo, base_commit, problem_statement, gold_context
        FROM read_parquet(?) WHERE original_inst_id IN ('pallets__flask-5014', 'psf__requests-1142')
        ORDER BY original_inst_id
    """, [str(table)]).fetchall()
    for key, repo, commit, query, gold in tasks:
        yield key, repo, commit, query, json.loads(gold)


def snapshot(repo, commit):
    archive = get(f"archives/{commit}.tgz", f"https://codeload.github.com/{repo}/tar.gz/{commit}")
    files = {}
    with tarfile.open(archive) as tar:
        for item in tar:
            if item.isfile():
                prefix, name = item.name.split("/", 1)
                if (not prefix.endswith("-" + commit) or Path(name).is_absolute()
                        or ".." in Path(name).parts or name in files):
                    raise ValueError(item.name)
                files[name] = tar.extractfile(item).read()
    return files


def ask(exe, root, env, query):
    rpc = [
        dict(method="initialize", id=1, params=dict(protocolVersion="2024-11-05",
             capabilities={}, clientInfo=dict(name="graph-pilot", version="1"))),
        dict(method="notifications/initialized", params={}),
        dict(method="tools/call", id=2, params=dict(name="get_context_for_prompt",
             arguments=dict(path=str(root), query=query, token_budget=32000, max_files=16,
                            include_related=True, min_relevance=0, bypass_cache=True))),
    ]
    with subprocess.Popen([exe, "serve", "--transport", "stdio"], env=env,
                          text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            for msg in rpc:
                print(json.dumps({"jsonrpc": "2.0", **msg}), file=proc.stdin, flush=True)
                if "id" in msg:
                    reply = json.loads(proc.stdout.readline())
                    if reply.get("id") != msg["id"] or "error" in reply:
                        raise RuntimeError(reply.get("error", "bad MCP id"))
            response = reply["result"]["structuredContent"]
        finally:
            proc.stdin.close()
            proc.wait(timeout=30)
    meta = response["metadata"]
    if proc.returncode or meta["index_status"] != "full" or meta["cache_hit"]:
        raise RuntimeError(meta)
    return response["context"]


def capture(exe, models, files, query):
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        root = home / "source"
        data = home / "data"
        data.mkdir()
        (data / "models").symlink_to(models)
        for name, content in files.items():
            dst = root / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(content)
        env = dict(os.environ, HOME=str(home), VEKTOR__INDEX__DATA_DIR=str(data),
                   VEKTOR__EMBEDDING__BACKEND="onnx", VEKTOR__EMBEDDING__ONNX_MODEL=MODEL,
                   VEKTOR_LOG="warn",
                   VEKTOR__EMBEDDING__FALLBACK_TO_ONNX="false", RUST_MIN_STACK="16777216")
        out = subprocess.check_output([exe, "index", str(root)], text=True, env=env, timeout=3600)
        counts = {k: int(v) for k, v in re.findall(r"^(\w+): (\d+)$", out, re.M)}
        if counts["failed"] or not counts["embeddings"]:
            raise RuntimeError(counts)
        db = data / sha(str(root).encode()) / "state.db"
        with sqlite3.connect(db) as con:
            names = [p for p, in con.execute(
                "SELECT rel_path FROM file_hashes WHERE status='indexed' ORDER BY rel_path")]
        if len(names) != counts["changed"] or counts["files"] - len(names) != counts["skipped_secrets"]:
            raise RuntimeError((len(names), counts))
        hits = ask(exe, root, env, query)
        ranges = []
        for hit in hits:
            path = hit["file"]
            start, end = map(int, hit["lines"].split("-"))
            lines = files[path].decode(errors="replace").splitlines()
            if path not in names or not 1 <= start <= end <= len(lines):
                raise ValueError((path, start, end))
            ranges.append((path, start, end))
        return dict(index=counts, eligible=names, hybrid=ranges, query_sha256=sha(query.encode()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("executable", type=Path)
    parser.add_argument("models", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--only", nargs="+")
    args = parser.parse_args()
    for relative, checksum in MODEL_HASHES.items():
        path = args.models / MODEL.replace("/", "--") / relative
        if sha(path.read_bytes()) != checksum:
            raise ValueError(f"Unexpected model artifact: {path}")
    args.output.mkdir(exist_ok=True, parents=True)
    for key, repo, commit, query, _ in cohort():
        if args.only and key not in args.only:
            continue
        print("Indexing", key, flush=True)
        raw = capture(args.executable.resolve(), args.models.resolve(), snapshot(repo, commit), query)
        (args.output / f"{key}.json").write_text(json.dumps(dict(
            id=key, repo=repo, base_commit=commit, model=MODEL, **raw), sort_keys=True) + "\n")
        print("Captured", key, raw["index"], len(raw["hybrid"]), flush=True)
