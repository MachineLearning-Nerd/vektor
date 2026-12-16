"""Re-score both pinned cohorts using the same captures for every arm."""
import argparse
import ast
from collections import defaultdict
import difflib
from itertools import zip_longest
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from typing import NamedTuple

import tiktoken

from capture import MODEL, cohort, sha, snapshot

ENC = tiktoken.get_encoding("cl100k_base")
BUDGETS = (2000, 8000)
ARMS = ("hybrid", "exact", "on_demand", "stored")


class Span(NamedTuple):
    file: str
    start: int
    end: int

    def lines(self):
        return {(self.file, n) for n in range(self.start, self.end + 1)}


class Symbols:
    """Ordinary Python definitions and simple syntactic links, not runtime resolution."""

    def __init__(self, source):
        self.defs = defaultdict(list)
        self.trees = {}
        self.skipped = []
        for path, lines in source.items():
            if not path.endswith(".py"):
                continue
            try:
                tree = ast.parse("\n".join(lines))
            except SyntaxError:
                self.skipped.append(path)
                continue
            self.trees[path] = tree
            for node in ast.walk(tree):
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.defs[node.name].append(
                        Span(path, node.lineno, min(node.end_lineno, node.lineno + 63)))

    def unique(self, name):
        hits = self.defs.get(name, [])
        if len(hits) == 1:
            return hits[0]

    def exact(self, query):
        names = re.findall(r"[A-Za-z_]\w*", query)
        return [hit for name in dict.fromkeys(names) if (hit := self.unique(name))][:8]

    def edges(self, path):
        if path not in self.trees:
            return
        for node in ast.walk(self.trees[path]):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if dest := self.unique(alias.name):
                        yield node.lineno, "import", dest
            elif isinstance(node, ast.Call):
                callee = node.func
                name = (callee.id if isinstance(callee, ast.Name)
                        else callee.attr if isinstance(callee, ast.Attribute) else None)
                if dest := self.unique(name):
                    yield node.lineno, "call", dest

    def on_demand(self, seed):
        return sorted(x for x in self.edges(seed.file) if seed.start <= x[0] <= seed.end)


def materialize(symbols, db):
    db.execute("CREATE TABLE edges (src, line, kind, path, start, end)")
    db.executemany("INSERT INTO edges VALUES (?,?,?,?,?,?)",
                   ((src, n, kind, *dest) for src in symbols.trees
                    for n, kind, dest in symbols.edges(src)))
    db.execute("CREATE INDEX by_source ON edges(src, line)")
    db.commit()


def stored(db, seed):
    rows = db.execute("""
        SELECT line, kind, path, start, end FROM edges
        WHERE src=? AND line BETWEEN ? AND ?
        ORDER BY line, kind, path, start, end
    """, seed)
    return [(n, kind, Span(path, a, b)) for n, kind, path, a, b in rows]


def one_hop(seeds, lookup):
    destinations = {}
    for seed in seeds[:8]:
        for _, _, dest in lookup(seed):
            if dest not in seeds:
                destinations[dest] = None
                if len(destinations) == 8:
                    return list(destinations)
    return list(destinations)


def mix(*pools, limit=32):
    return [x for group in zip_longest(*pools) for x in group if x][:limit]


def render(source, spans):
    return "\n\n".join(f"{p}:{a}-{b}\n" + "\n".join(source[p][a-1:b]) for p, a, b in spans)


def pack(source, ranked, budget):
    chosen, covered, paths = [], set(), set()
    for span in ranked:
        path, a, b = span
        if path not in paths and len(paths) >= 16:
            continue
        if not 1 <= a <= b <= len(source[path]):
            raise ValueError(span)
        # Keep only uninterrupted, previously unseen runs, trimming at whole lines.
        while a <= b:
            if (path, a) in covered:
                a += 1
                continue
            end = a
            while end < b and (path, end + 1) not in covered:
                end += 1
            lo, hi = a - 1, end
            while lo < hi:
                mid = (lo + hi + 1) // 2
                proposal = chosen + [Span(path, a, mid)]
                if len(ENC.encode_ordinary(render(source, proposal))) <= budget:
                    lo = mid
                else:
                    hi = mid - 1
            if lo >= a:
                part = Span(path, a, lo)
                chosen.append(part)
                paths.add(path)
                covered.update(part.lines())
            a = end + 1
    packet = render(source, chosen)
    tokens = len(ENC.encode_ordinary(packet))
    if tokens > budget:
        raise ValueError("over budget")
    return dict(spans=chosen, tokens=tokens, sha256=sha(packet.encode())), covered


def supplied(query, source):
    """Mask explicit frame locations plus copied source in trace text."""
    if query.startswith("{"):
        query = json.loads(query)["failure_excerpt"]
    shown = set()
    text = [re.sub(r"^(?:>|E)\s+", "", line).strip() for line in query.splitlines()]
    for path, lines in source.items():
        for n in re.findall(rf'(?<![\w/]){re.escape(path)}(?::|", line )(\d+)', query):
            shown.add((path, int(n)))
        clean = [line.strip() for line in lines]
        # Also remove single substantial lines. Don't count short isolated
        # matches like ")" or "try:" in unrelated files as copied evidence.
        for n, line in enumerate(clean, 1):
            if len(line) >= 20 and line in text:
                shown.add((path, n))
        matcher = difflib.SequenceMatcher(None, clean, text, autojunk=False)
        for i, _, length in matcher.get_matching_blocks():
            if length >= 3:
                shown.update((path, n) for n in range(i+1, i+1+length))
    return shown


def compare(query, source, hybrid, limit):
    symbols = Symbols(source)
    exact = symbols.exact(query)
    seeds = mix(hybrid, exact)[:8]
    lazy = one_hop(seeds, symbols.on_demand)
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "links.db"
        start = time.perf_counter_ns()
        db = sqlite3.connect(db_path)
        materialize(symbols, db)
        count = db.execute("SELECT count(*) FROM edges").fetchone()[0]
        db.close()
        build_ns = time.perf_counter_ns() - start
        size = db_path.stat().st_size
        db = sqlite3.connect(db_path)
        persisted = one_hop(seeds, lambda seed: stored(db, seed))
        db.close()
    if lazy != persisted:
        raise RuntimeError("edge order differs")
    ranks = dict(hybrid=hybrid[:limit], exact=mix(hybrid, exact, limit=limit),
                 on_demand=mix(hybrid, exact, lazy, limit=limit),
                 stored=mix(hybrid, exact, persisted, limit=limit))
    stats = dict(exact=exact, links=lazy, sqlite_bytes=size, edges=count,
                 materialize_ns=build_ns, unparsed=symbols.skipped)
    packs = {}
    for budget in BUDGETS:
        pair = {arm: pack(source, ranks[arm], budget) for arm in ARMS}
        if pair["on_demand"] != pair["stored"]:
            raise RuntimeError("stored and on-demand packets differ")
        packs[budget] = pair
    return stats, packs


def score(row, raw, limit=32):
    key, repo, commit, query, gold = row
    if raw["model"] != MODEL:
        raise ValueError("mismatched embedding model")
    if (key, repo, commit, sha(query.encode())) != (
            raw["id"], raw["repo"], raw["base_commit"], raw["query_sha256"]):
        raise ValueError(key)
    files = snapshot(repo, commit)
    source = {p: files[p].decode(errors="replace").splitlines() for p in raw["eligible"]}
    stats, packs = compare(query, source, [Span(*s) for s in raw["hybrid"]], limit)
    targets = set()
    for item in gold:
        span = Span(item.get("path") or item["file"], item["start_line"], item["end_line"])
        if span.file not in source or not 1 <= span.start <= span.end <= len(source[span.file]):
            raise ValueError(span)
        targets |= span.lines()
    shown = supplied(query, source)
    exposed = targets & shown
    gold_files = {p for p, _ in targets}
    needed = targets - exposed
    if not needed:
        raise ValueError(f"no new gold lines: {key}")
    scored = {}
    for budget, arms in packs.items():
        base = arms["hybrid"][1] & needed
        scored[budget] = {}
        for arm, (packet, lines) in arms.items():
            hit = lines & needed
            added = {p for p, n in lines - shown if source[p][n-1].strip()}
            scored[budget][arm] = dict(**packet, file_hits=len(added & gold_files),
                                       hits=len(hit), gained=len(hit-base),
                                       evicted=len(base-hit), supplied_gold=len(lines & exposed))
    return dict(id=key, base_commit=commit, repo=repo, candidate_limit=limit, gold=len(targets),
                gold_files=len(gold_files), exposed=sorted(exposed), needed=len(needed),
                **stats, scores=scored)


def summarize(rows):
    for budget in BUDGETS:
        for arm in ARMS:
            packs = [r["scores"][budget][arm] for r in rows]
            recall = [p["hits"]/r["needed"] for r, p in zip(rows, packs)]
            print(budget, arm, f"macro={100*sum(recall)/len(rows):.2f}%",
                  f"mean_tokens={sum(p['tokens'] for p in packs)/len(rows):.1f}",
                  f"hits={sum(p['hits'] for p in packs)}/{sum(r['needed'] for r in rows)}",
                  f"file hits={sum(p['file_hits'] for p in packs)}/{sum(r['gold_files'] for r in rows)}",
                  "gained", sum(p["gained"] for p in packs),
                  "evicted", sum(p["evicted"] for p in packs))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("captures", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--limit", type=int, default=32, choices=(32, 64))
    args = parser.parse_args()
    rows = []
    with args.output.open("w") as f:
        for item in cohort():
            raw = json.loads((args.captures / f"{item[0]}.json").read_text())
            result = score(item, raw, args.limit)
            rows.append(result)
            print(json.dumps(result, separators=(",", ":")), file=f, flush=True)
    if len(rows) != 8:
        raise RuntimeError("incomplete cohort")
    for group in (rows[:6], rows[6:], rows):
        print("Tasks:", len(group))
        summarize(group)
