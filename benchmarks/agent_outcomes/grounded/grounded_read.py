#!/usr/bin/env python3
"""Known-location source-window experiment, not an MCP tool or repair benchmark."""
from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class Source:
    path: str
    raw: bytes

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.raw).hexdigest()

    @property
    def lines(self) -> list[str]:
        text = self.raw.decode("utf-8").replace("\r\n", "\n")
        return text.removesuffix("\n").split("\n") if text else []


def declarations(source: Source, name: str) -> list[tuple[int, int]]:
    if not source.path.endswith(".py"):
        return []
    module = ast.parse("\n".join(source.lines))
    matches = []

    def walk(node: ast.AST, owner: tuple[str, ...] = ()) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            owner = (*owner, node.name)
            if ".".join(owner) == name:
                start = min([node.lineno] + [d.lineno for d in node.decorator_list])
                matches.append((start, node.end_lineno))
        for child in ast.iter_child_nodes(node):
            walk(child, owner)

    walk(module)
    return sorted(matches)


def packet(source: Source, lines: list[str], start: int, end: int) -> dict:
    body = "\n".join(lines[start - 1 : end])
    shown = f"{source.path}:{start}-{end}\n{body}"
    return {"status": "resolved", "lines": [start, end], "text": shown,
            "utf8_bytes": len(shown.encode("utf-8"))}


def centered(
    render: Callable[[int, int], dict],
    point: int, low: int, high: int, limit: int, max_window: int,
) -> dict:
    start = end = point
    best = render(point, point)
    if best["utf8_bytes"] > limit:
        return {"status": "over_budget", "required_utf8_bytes": best["utf8_bytes"]}
    while end - start + 1 < max_window:
        options = [(start - 1, end), (start, end + 1)]
        if point - start > end - point:
            options.reverse()
        for a, b in options:
            if low <= a <= b <= high:
                contender = render(a, b)
                if contender["utf8_bytes"] <= limit:
                    start, end, best = a, b, contender
                    break
        else:
            break
    return best


def read(
    source: Source, *, symbol: str | None = None, line: int | None = None,
    limit: int, max_choices: int = 3, max_window: int = 49,
    expected_digest: str | None = None, strategy: str = "focused",
    prefix_start: int | None = None, prefix_end: int | None = None,
) -> dict:
    if limit < 1 or max_choices < 1 or max_window < 1:
        raise ValueError("positive limits are required")
    if expected_digest is not None and expected_digest != source.digest:
        return {"status": "stale"}
    lines = source.lines
    if not lines or (line is not None and not 1 <= line <= len(lines)):
        return {"status": "not_found"}
    low, high = 1, len(lines)
    render = lambda a, b: packet(source, lines, a, b)
    if symbol:
        if not source.path.endswith(".py"):
            return {"status": "unsupported"}
        try:
            found = declarations(source, symbol)
        except SyntaxError:
            return {"status": "unparseable"}
        if line is not None:
            found = [(a, b) for a, b in found if a <= line <= b]
        if not found:
            return {"status": "not_found"}
        if len(found) > 1:
            return {"status": "ambiguous", "choices": [list(p) for p in found[:max_choices]],
                    "truncated": len(found) > max_choices}
        low, high = found[0]
    elif line is None:
        return {"status": "not_found"}

    if strategy == "focused":
        if line is not None:
            return centered(render, line, low, high, limit, max_window)
        complete = render(low, high)
        if complete["utf8_bytes"] <= limit:
            return complete
        return {"status": "over_budget", "required_utf8_bytes": complete["utf8_bytes"]}
    if strategy == "shell_center":
        # Strong model-free baseline: same cap, same caller point, no AST fence.
        # For a symbol-only query the definition start is handed to it too.
        return centered(render, line if line is not None else low, 1, len(lines), limit, max_window)
    if strategy == "prefix":
        # A mechanism control approximating prefix clipping, NOT Vektor main.
        # Non-Python controls are given source declaration bounds by the setup.
        if not symbol:
            if prefix_start is None or prefix_end is None:
                raise ValueError("missing predeclared bounds for prefix control")
            low, high = prefix_start, prefix_end
        if not 1 <= low <= high <= len(lines):
            raise ValueError("invalid prefix bounds")
        best = {"status": "over_budget"}
        for end in range(low, high + 1):
            contender = render(low, end)
            if contender["utf8_bytes"] > limit:
                break
            best = contender
        return best
    raise ValueError("unknown strategy")


def load_frozen(base: Path) -> tuple[dict, dict[str, Source]]:
    manifest = json.loads((base / "frozen.json").read_text(encoding="utf-8"))
    sources = {}
    for item in manifest["sources"]:
        source_id = item["id"]
        if not source_id.isalnum() or source_id in sources:
            raise ValueError("invalid or duplicate fixture identifier")
        raw = (base / "sources" / source_id).read_bytes()
        blob = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
        if blob != item["blob"]:
            raise ValueError(f"source checksum mismatch: {source_id}")
        sources[source_id] = Source(item["path"], raw)
    return manifest, sources


def evaluate(base: Path) -> dict:
    manifest, sources = load_frozen(base)
    rows = []
    for cap in manifest["limits_utf8"]:
        for case in manifest["cases"]:
            source = sources[case["source"]]
            gold = {i for a, b in case["gold"] for i in range(a, b + 1)}
            assert case.get("line") not in gold
            for strategy in ("prefix", "shell_center", "focused"):
                result = read(source, symbol=case.get("symbol"), line=case.get("line"), limit=cap,
                              max_choices=manifest["max_choices"],
                              max_window=manifest["max_window_lines"],
                              strategy=strategy, prefix_start=case.get("prefix_start"),
                              prefix_end=case.get("prefix_end"))
                lines = result.get("lines")
                if lines:
                    a, b = lines
                    assert result == packet(source, source.lines, a, b)
                    assert 0 < result["utf8_bytes"] <= cap
                observed = set(range(lines[0], lines[1] + 1)) if lines else set()
                rows.append({"case": case["id"], "cap": cap, "arm": strategy,
                             "result": result, "gold_total": len(gold),
                             "gold_seen": sorted(observed & gold)})
    control_rows = []
    for control in manifest["controls"]:
        source = sources[control["source"]]
        expected = None
        if control["name"] == "stale-digest":
            expected = source.digest
            edited = source.raw.replace(b"let mut candidates", b"let mut alternates", 1)
            assert edited != source.raw and len(edited) == len(source.raw)
            source = Source(source.path, edited)
            live = read(source, line=control["line"], limit=1200)
            a, b = live["lines"]
            assert live["text"] == packet(source, source.lines, a, b)["text"]
            assert "let mut alternates" in live["text"]
        result = read(source, symbol=control.get("symbol"), line=control.get("line"),
                      limit=control.get("limit", 1200), expected_digest=expected)
        assert result["status"] == control["expect"], (control, result)
        assert "text" not in result
        control_rows.append({"name": control["name"], "result": result})
    return {"protocol": "frozen-known-location-v1", "rows": rows, "controls": control_rows}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture-dir", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    print(json.dumps(evaluate(args.fixture_dir), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

