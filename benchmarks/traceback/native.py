"""Unmodified Python-native ARB queries. Do not execute source, logs, or commands."""

import concurrent.futures
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from fetch import digest, safe
from query import exclude, hashes, hold


def dataset():
    src = Path(os.environ["ARB"])
    assert digest(src) == "19b252e8cfff42107fedc74005dbb6972f2970af33651ce0c1571546819e41c4"
    rows = subprocess.check_output(
        ["tar", "--zstd", "-xOf", str(src), "./benchmark/v2_trace2code/samples.jsonl"]
    )
    records = [
        r
        for r in map(json.loads, rows.splitlines())
        if r["repo"] in {"pallets/click", "pytest-dev/pytest"}
    ]
    used = sorted(r["id"] for r in records if r["repo"] == "pallets/click")[:6]
    for r in sorted(records, key=lambda r: r["id"]):
        i = r["id"]
        s = r["query"]["failure_excerpt"]
        assert i not in exclude and r["base_commit"] not in hashes and s
        if re.search(hold["exclude_case_insensitive"], s, re.I):
            continue
        kind = "native-familiar" if i in used or r["repo"] == "pytest-dev/pytest" else "native"
        yield (
            dict(
                id=i,
                repo=r["repo"],
                commit=r["base_commit"],
                kind=kind,
                input_sha=hashlib.sha256(s.encode()).hexdigest(),
            ),
            r,
        )


def cases():
    for spec, r in dataset():
        root = Path("roots", spec["id"]).resolve()
        s = r["query"]["failure_excerpt"]
        targets = set()
        for span in r["gold_spans"]:
            path = span["path"]
            a = span["start_line"]
            b = span["end_line"]
            assert 1 <= a <= b <= len((root / path).read_text().splitlines())
            targets.update((path, n) for n in range(a, b + 1))
        # Exclude lines explicitly named or copied in the report.
        visible = {line.strip().lstrip("> ").strip() for line in s.splitlines()}
        for path in {p for p, n in targets}:
            src = (root / path).read_text().splitlines()
            for i, text in enumerate(src, 1):
                if text.strip() in visible or f"{path}:{i}:" in s or f'"{path}", line {i},' in s:
                    targets.discard((path, i))
        yield dict(
            id=spec["id"],
            repo=spec["repo"],
            kind=spec["kind"],
            root=root,
            path=None,
            line=None,
            error_text=s,
            args={},
            gold=None,
            caller="native",
            callee="arb",
            method=None,
            targets=targets,
        )


if __name__ == "__main__":
    specs = [sp for sp, _ in dataset()]
    print(len(specs), flush=True)
    if sys.argv[1] == "freeze":
        Path("native.json").write_text(json.dumps(specs, indent=2) + "\n")
    if sys.argv[1] == "fetch":
        assert specs == json.load(open("native.json"))
        for d in ("roots", "cache"):
            Path(d).mkdir(exist_ok=True)
        with concurrent.futures.ThreadPoolExecutor(3) as t:
            list(t.map(safe, specs))
