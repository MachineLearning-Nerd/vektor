"""One inexpensive alternative: visible source AST + a single stock #27 query."""

import ast
from pathlib import Path


def lookup(root, base, args):
    frames = [r for r in base["context"] if r["source"] == "reported_frame"]
    if len(frames) != 1:
        return
    frame = frames[0]
    line = frame["anchor_line"]
    path = frame["file"]
    try:
        tree = ast.parse((root / path).read_text())
    except (SyntaxError, ValueError, UnicodeError):
        return
    calls = [n.func for n in ast.walk(tree) if isinstance(n, ast.Call) and n.lineno == line]
    if len(calls) != 1:
        return
    call = calls[0]
    candidates = []
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and isinstance(call, ast.Name):
            for name in stmt.names:
                if (name.asname or name.name) == call.id:
                    mod = (stmt.module or "").replace(".", "/")
                    if stmt.level:
                        if stmt.level >= len(Path(path).parts):
                            continue
                        prefix = Path(path).parents[stmt.level - 1]
                        modules = [prefix / mod]
                    else:
                        modules = [Path(mod), Path("src") / mod]
                    candidates.extend((m, name.name) for m in modules)
        if (
            isinstance(stmt, ast.Import)
            and isinstance(call, ast.Attribute)
            and isinstance(call.value, ast.Name)
        ):
            for name in stmt.names:
                if (name.asname or name.name) == call.value.id:
                    mod = name.name.replace(".", "/")
                    candidates.extend((m, call.attr) for m in [Path(mod), Path("src") / mod])
    if not candidates:
        return
    existing = []
    for mod, symbol in candidates:
        for name in [str(mod) + ".py", str(mod / "__init__.py")]:
            scope = args.get("scope")
            if scope and name != scope and not name.startswith(scope + "/"):
                continue
            if (root / name).is_file():
                existing.append((name, symbol))
    if len(existing) == 1 and len(
        {r["file"] for r in base["context"]} | {existing[0][0]}
    ) <= args.get("max_files", 10):
        return existing[0]


def evaluate(t, cap, sess, stock, base):
    from bench_trace import compact, grade, packet, tokens

    rows = base["context"]
    result = stock.copy()
    target = lookup(t["root"], base, t["args"])
    if target is None:
        result["status"] = "abstain"
        return result
    file, symbol = target
    remain = cap - tokens(packet(rows)) - tokens("\n\n")
    if remain < 1:
        result["status"] = "over_budget"
        return result
    reply, cost = sess.call(
        "resolve_python_symbol",
        dict(path=str(t["root"]), token_budget=remain, file=file, symbol=symbol),
    )
    data = reply["structuredContent"]
    result["status"] = data["status"]
    for k, v in cost.items():
        result[k] += v
    result["result_bytes"] += len(compact(reply).encode())
    result["metadata_bytes"] += len(compact(data["metadata"]).encode())
    result["metadata_tokens"] += tokens(compact(data["metadata"]))
    more = data["context"]
    assert tokens(packet(more)) == data["metadata"]["total_tokens"] <= remain
    if tokens(packet(rows + more)) > cap:
        result["status"] = "over_budget"
        return result
    result.update(grade(t, rows + more, cap, [dict(source="call_declaration", **r) for r in more]))
    return result
