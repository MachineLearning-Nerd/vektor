"""Grade static masked-callee evidence, not general traceback or issue solving."""

import hashlib
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(os.environ["REPO"]) / "benchmarks/symbol"))
from bench import Session, compact, hash_file, tokens

from frames import cases


def fingerprint(x):
    return hashlib.sha256(compact(x).encode()).hexdigest()


def packet(rows):
    return "\n\n".join(f"{r['file']}:{r['lines']}\n{r['content']}" for r in rows)


def grade(task, rows, cap, route=()):
    seen = set()
    out = []
    gold = task["gold"]
    expected = set()
    if "targets" in task:
        expected = task["targets"]
    if gold:
        expected = {(gold[0], i) for i in range(gold[1], gold[2] + 1)}
    for r in rows:
        path = r["file"]
        a, b = map(int, r["lines"].split("-"))
        p = task["root"] / path
        assert (
            p.resolve() == p
            and p.is_relative_to(task["root"])
            and p.is_file()
            and ".." not in p.parts
        ), "scope"
        scope = task["args"].get("scope")
        assert not scope or path == scope or path.startswith(scope + "/"), "scope"
        src = p.read_text().split("\n")
        assert 1 <= a <= b <= len(src) and r["content"] == "\n".join(src[a - 1 : b]), "citation"

        seen.update((path, i) for i in range(a, b + 1))
    assert len({x[0] for x in seen}) <= task["args"].get("max_files", 10)
    used = tokens(packet(rows))
    assert used <= cap, "cumulative overrun"
    for r in route:
        path = r["file"]
        a, b = map(int, r["lines"].split("-"))
        assert 1 <= a <= b and all((path, i) in seen for i in range(a, b + 1)), "uncited path"
        if r["source"] == "call_declaration":
            out.append((path, a, b))
    oracle = task.get("verification", gold)
    verified = oracle is not None or task["kind"] == "control"
    seen.discard((task["path"], task["line"]))
    return dict(
        tokens=used,
        returned=len(seen),
        needed=len(expected),
        hits=len(seen & expected),
        file_hit=bool({p for p, n in expected} & {p for p, n in seen}),
        span_hit=bool(expected and seen >= expected),
        links=len(out),
        wrong=sum(x != oracle for x in out) if verified else 0,
        unverified=len(out) if not verified else 0,
        moved_match=sum(x == oracle and not gold for x in out),
        sha=fingerprint(rows),
    )


def run(task, cap, sess, mode, base=None):
    cmd = dict(
        path=str(task["root"]), token_budget=cap, error_text=task["error_text"], **task["args"]
    )
    if mode == "linked":
        cmd["resolve_calls"] = True
    rep, cost = sess.call("get_context_for_error", cmd)
    data = rep["structuredContent"]
    rows = data["context"]
    meta = data["metadata"]
    result = grade(task, rows, cap, meta.get("call_path", []))
    assert result["links"] == int(meta.get("call_resolution") == "linked")
    assert (
        not meta["revision_verified"]
        and result["tokens"] == meta["tokens_used"]
        and cap == meta["token_budget"]
    )
    if base is not None:
        assert rows[: len(base["context"])] == base["context"], "displaced"
        if mode == "default":
            assert base == data, "changed default"
    return dict(
        **result,
        **cost,
        status=meta.get("call_resolution", "off"),
        gaps=meta["missing_context_warnings"],
        metadata_bytes=len(compact(meta).encode()),
        metadata_tokens=tokens(compact(meta)),
        result_bytes=len(compact(rep).encode()),
    ), data


def main(stock, candidate, split, dest):
    import literal

    if split not in {"native", "control", "dev", "fresh"}:
        raise SystemExit("Only development splits are scored.")
    if split == "native":
        tasks = __import__("native").cases()
    elif split == "fresh":
        tasks = __import__("fresh").cases()
    elif split == "control":
        tasks = __import__("controls").cases()
    else:
        tasks = cases(split)
    from fetch import verify

    old = hash_file(stock)
    new = hash_file(candidate)
    failures = 0
    verified = set()
    print("binaries", old, new, flush=True)
    with (
        Session(stock, "trace-stock") as a,
        Session(candidate, "trace-new") as b,
        Path(dest).open("x") as output,
    ):
        for t in tasks:
            if t["kind"] != "control" and t["id"] not in verified:
                verify(t["id"])
                verified.add(t["id"])
            for cap in [2000, 8000]:
                row = {k: t[k] for k in ["id", "repo", "kind", "caller", "callee", "method"]}
                row.update(
                    cap=cap,
                    stock_bin=old,
                    candidate_bin=new,
                    input_sha=fingerprint(t["error_text"]),
                )
                try:
                    row["stock"], base = run(t, cap, a, "stock")
                    row["literal"] = literal.evaluate(t, cap, a, row["stock"], base)
                    row["default"], _ = run(t, cap, b, "default", base)
                    row["linked"], _ = run(t, cap, b, "linked", base)
                    print(
                        t["id"],
                        t["kind"],
                        cap,
                        row["linked"]["status"],
                        row["linked"]["hits"],
                        row["linked"]["needed"],
                        row["linked"]["wrong"],
                        flush=True,
                    )
                except Exception as e:
                    failures += 1
                    row["error"] = type(e).__name__
                    print("ERROR", t["id"], t["kind"], cap, repr(e)[:100], flush=True)
                print(compact(row), file=output, flush=True)
    if failures:
        raise SystemExit(f"{failures} failed paired comparisons; inspect report")


if __name__ == "__main__":
    main(*sys.argv[1:])
