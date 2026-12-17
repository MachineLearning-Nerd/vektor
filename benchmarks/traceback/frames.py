"""Independent CPython oracle. Neither the hidden frame nor the oracle reaches MCP."""

import ast
import json
import sys
from pathlib import Path

import fetch
import query

SHA = "d4f5a245c75319fa8240c540674958c4d491e82edf274b144d43836bdcbc4567"
PANEL = "b26b082b2ddf06bc1cf889ce0dd29ba788f7dbcefe5bff954c073eb213873be8"


def match(root, frame):
    path, line, name, text, _ = frame
    if not (root / path).is_file():
        return "missing", None, None
    try:
        src = (root / path).read_text()
        tree = ast.parse(src)
    except (ValueError, SyntaxError, UnicodeError):
        return "unparseable", None, None
    hits = []
    lines = src.split("\n")
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or fn.name != name:
            continue
        start = min([fn.lineno] + [d.lineno for d in fn.decorator_list])
        for idx in range(fn.lineno, fn.end_lineno + 1):
            if lines[idx - 1].strip() == text:
                hits.append((idx, (path, start, fn.end_lineno)))
    exact = [h for h in hits if h[0] == line]
    if len(exact) == 1:
        return "exact", *exact[0]
    if len(hits) == 1:
        return "relocated", *hits[0]
    return ("nonunique" if len(hits) > 1 else "mismatch"), None, None


def cases(split):
    assert fetch.digest(Path("test.parquet")) == SHA and fetch.digest(Path("panel.json")) == PANEL
    pool = {x["id"]: x for x in query.read()}
    for spec in json.load(open("panel.json")):
        if spec["split"] != split:
            continue
        i = spec["id"]
        source = pool[i]
        root = Path("roots", i).resolve()
        assert source["commit"] == spec["commit"] and source["repo"] == spec["repo"]
        a, b = source["pairs"][spec["pair"]]
        ca, n, _ = match(root, a)
        cb, _, gold = match(root, b)
        diag = lambda p: f'File "{a[0]}", line {p}, in {a[2]}\n    {a[3]}'
        # Exact primary. Unique line relocation is a separately named diagnostic only.
        for kind, lineno, target in [
            (split, a[1], gold if ca == cb == "exact" else None),
            (split + "-aligned", n or a[1], gold if n else None),
        ]:
            yield dict(
                id=i,
                kind=kind,
                repo=spec["repo"],
                root=root,
                path=a[0],
                line=lineno,
                error_text=diag(lineno),
                args={},
                verification=gold if n and n == lineno else None,
                gold=target,
                caller=ca,
                callee=cb,
                method=spec["method"],
            )


if __name__ == "__main__":
    for t in cases(sys.argv[1]):
        if t["kind"] == sys.argv[1]:
            print(t["id"], t["caller"], t["callee"], t["gold"] is not None)
