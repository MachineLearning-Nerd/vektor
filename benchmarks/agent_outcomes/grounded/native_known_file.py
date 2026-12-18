#!/usr/bin/env python3
"""Native exact-Python resolver calibration for the four frozen Python cases."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import selectors
import subprocess
import tempfile

from grounded_read import load_frozen, Source


def run(base: Path, binary: Path, ort_dir: Path) -> dict:
    manifest, sources = load_frozen(base)
    rows = []
    with tempfile.TemporaryDirectory(prefix="native-resolver-", dir=base) as directory:
        home = Path(directory)
        projects = {}
        for item in manifest["sources"]:
            src = sources[item["id"]]
            if not src.path.endswith(".py"):
                continue
            root = home / ("requests" if item["repo"].endswith("/requests") else "flask")
            target = root / src.path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(src.raw)
            projects[item["id"]] = root
        env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LD_LIBRARY_PATH": str(ort_dir),
               "VEKTOR_UNSAFE_SKIP_WARMUP": "1"}
        opts = dict(env=env, cwd=home, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, text=True)
        with subprocess.Popen([str(binary), "serve"], **opts) as process:
            try:
                seq = 0

                def send(method: str, params: dict, expect: bool = True) -> dict:
                    nonlocal seq
                    seq += 1
                    request = {"jsonrpc": "2.0", "method": method, "params": params}
                    if expect:
                        request["id"] = seq
                    process.stdin.write(json.dumps(request) + "\n")
                    process.stdin.flush()
                    if not expect:
                        return {}
                    with selectors.DefaultSelector() as selector:
                        selector.register(process.stdout, selectors.EVENT_READ)
                        if not selector.select(timeout=20):
                            raise TimeoutError(method)
                        line = process.stdout.readline()
                    response = json.loads(line)
                    if response.get("id") != seq or "result" not in response:
                        raise ValueError(response)
                    return response["result"]

                def resolve(case: dict, budget: int) -> dict:
                    source = sources[case["source"]]
                    result = send("tools/call", {
                        "name": "resolve_python_symbol",
                        "arguments": {"path": str(projects[case["source"]]), "file": source.path,
                                      "symbol": case["symbol"], "token_budget": budget},
                    })
                    return result["structuredContent"]

                send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "grounded-read-calibration", "version": "1"}})
                send("notifications/initialized", {}, expect=False)
                for case in (c for c in manifest["cases"] if c.get("symbol")):
                    source = sources[case["source"]]
                    gold = {i for a, b in case["gold"] for i in range(a, b + 1)}
                    prior = None
                    for budget in (2000, 8000):
                        result = resolve(case, budget)
                        assert result["status"] == "resolved", result
                        if prior is not None:
                            assert prior == result
                        prior = result
                        segment = result["context"][0]
                        start, end = map(int, segment["lines"].split("-"))
                        assert segment["file"] == source.path
                        assert segment["content"] == "\n".join(source.lines[start-1:end])
                        assert gold <= set(range(start, end+1))
                        rows.append({"case": case["id"], "cl100k_cap": budget,
                                     "cl100k_count": result["metadata"]["total_tokens"],
                                     "lines": [start, end], "gold_seen": len(gold)})
                    n = prior["metadata"]["total_tokens"]
                    assert resolve(case, n) == prior
                    short = resolve(case, n-1)
                    assert short["status"] == "over_budget" and not short["context"]
                    assert short["metadata"]["required_tokens"] == n
                case = manifest["cases"][0]
                original = sources[case["source"]]
                edited = original.raw.replace(b"keys_to_move", b"keys_to_keep", 2)
                assert len(original.raw) == len(edited) and original.raw != edited
                path = projects[case["source"]] / original.path
                before = path.stat()
                path.write_bytes(edited)
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                read_after_edit = resolve(case, 2000)
                assert read_after_edit["status"] == "resolved"
                start, end = map(int, read_after_edit["context"][0]["lines"].split("-"))
                clean = Source(original.path, edited).lines
                assert read_after_edit["context"][0]["content"] == "\n".join(clean[start-1:end])
                assert "keys_to_keep" in read_after_edit["context"][0]["content"]
            finally:
                process.terminate()
                process.wait(timeout=10)
    return {"binary_sha256": hashlib.file_digest(binary.open("rb"), "sha256").hexdigest(),
            "rows": rows, "boundary_controls_passed": 8, "same_size_restored_mtime_edit": "pass"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("ort_dir", type=Path)
    parser.add_argument("--fixture-dir", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    print(json.dumps(run(args.fixture_dir.resolve(), args.binary.resolve(), args.ort_dir.resolve()),
                     indent=2))

