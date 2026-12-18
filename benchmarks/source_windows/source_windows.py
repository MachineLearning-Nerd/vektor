#!/usr/bin/env python3
"""Research ablation: retrieve live production-code windows on public clean snapshots. No labels or network."""
import argparse
from collections import Counter, defaultdict
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re

CAP = 2000
RESERVE_STOCK = 1500
WIDTH = 24
STRIDE = 12
MAX_BLOCKS = 30
REFS = {
    "example_pivot.py": "3ad81106b993807b1531ba57c0668c450850f728f5fff0d298b1e2acd5013662",
    "screen/score_screen.py": "37b1a0b7e06191225a8f843c602456e776d886d17e060665ea156c1f61613910",
}


def helpers(ref):
    loaded = []
    for name, digest in REFS.items():
        path = Path(ref) / name
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("reference hash mismatch: " + name)
        spec = importlib.util.spec_from_file_location(path.stem, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        loaded.append(mod)
    return loaded


def terms(text, stop):
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text).lower()
    return [w for w in re.findall("[a-z0-9]+", text) if len(w) > 1 and w not in stop]


def source_windows(store, query, m, sc, native_paths=None):
    query_terms = set(terms(query, m.STOP))
    windows, files, df = [], {}, Counter()
    total_length = total_bytes = 0
    for path in sorted(store.paths):
        if not path.endswith(".py") or m.example(path) or "docs" in Path(path).parts:
            continue
        if native_paths is not None and path not in native_paths:
            continue
        rec = store.read(path)
        if rec is None:
            continue
        total_bytes += len(rec[1].encode("utf-8"))
        if total_bytes > 64 * 1024 * 1024:
            raise ValueError("public production fixture exceeds scan limit")
        lines = sc.physical(rec[1], True)
        files[path] = lines
        for i in range(0, len(lines), STRIDE):
            snippet = lines[i:i + WIDTH]
            tokens = terms("".join(snippet), m.STOP)
            tf = Counter(w for w in tokens if w in query_terms)
            windows.append((path, i + 1, i + len(snippet), tf, len(tokens)))
            df.update(tf.keys())
            total_length += len(tokens)
            if len(windows) > 100000:
                raise ValueError("public production fixture exceeds window limit")
    n = len(windows)
    avg = (total_length / n if n else 0) or 1.0
    out = []
    for path, a, b, freq, length in windows:
        score = sum(math.log1p((n - df[t] + .5) / (df[t] + .5)) * freq[t] * 2.2
                    / (freq[t] + 1.2 * (.25 + .75 * length / avg)) for t in sorted(freq))
        if score > 0:
            out.append((score, path, a, b))
    out.sort(key=lambda row: (-row[0], *row[1:]))
    return files, out, n


def disjoint(ranked, files):
    picked = defaultdict(list)
    blocks = []
    for _, path, lo, hi in ranked:
        if any(a <= hi and lo <= b for a, b in picked[path]):
            continue
        blocks.append(dict(path=path, start=lo, end=hi,
                           text="".join(files[path][lo-1:hi])))
        picked[path].append((lo, hi))
        if len(blocks) == MAX_BLOCKS:
            break
    return blocks


def remove_previously_shown(blocks, prior):
    # Both inputs have absolute, closed source coordinates. Never render a source line twice.
    seen = defaultdict(set)
    for b in prior:
        seen[b["path"]].update(range(b["start"], b["end"]+1))
    result = []
    for b in blocks:
        lines = _physical(b["text"])
        path, beg = b["path"], b["start"]
        assert len(lines) == b["end"] - beg + 1
        here = seen[path]
        ix = 0
        while ix < len(lines):
            if beg + ix in here:
                ix += 1
                continue
            j = ix + 1
            while j < len(lines) and beg + j not in here:
                j += 1
            result.append(dict(path=path, start=beg+ix, end=beg+j-1, text="".join(lines[ix:j])))
            here.update(range(beg+ix, beg+j))
            ix = j
    return result


def _physical(text):
    import io
    return io.StringIO(text, newline="").readlines()


def common_orders(ranked, trace, files):
    by_path = defaultdict(list)
    for i, raw in enumerate(trace):
        p = raw.get("path")
        lo, hi = raw.get("start"), raw.get("end")
        if p not in files or lo is None or hi is None:
            continue
        if type(lo) is not int or type(hi) is not int or not 0 < lo <= hi <= len(files[p]):
            raise ValueError("invalid native trace range")
        by_path[p].append((i, lo, hi))
    bm, native = [], []
    for score, p, lo, hi in ranked:
        hit = next((i for i, a, b in by_path[p] if a <= hi and lo <= b), None)
        if hit is None:
            continue
        bm.append((score, p, lo, hi))
        native.append((hit, p, lo, hi))
    native.sort(key=lambda row: tuple(row))
    return bm, native


def experiment(root, base, query, stock, trace, m, sc, native_paths=None):
    store = m.Store(root, base)
    files, ranked, n = source_windows(store, query, m, sc, native_paths)
    direct = disjoint(ranked, files)
    arms = {"direct": sc.pack(direct, "", CAP)[0]}
    metrics = dict(window_count=n, positive_windows=len(ranked), production_files=len(files),
                   native_manifest_used=native_paths is not None)
    if stock is not None:
        if (stock.get("base") != base or stock.get("status") != "ok"
                or stock.get("query_sha256") != hashlib.sha256(query.encode("utf-8")).hexdigest()):
            raise ValueError("wrong native revision or incomplete run")
        if stock.get("tree") != sc.git(root, "rev-parse", "HEAD^{tree}").decode().strip():
            raise ValueError("native tree mismatch")
        stock_blocks = stock["blocks"]
        for b in stock_blocks:
            # Native and experiment policies differ. Preserve stock's already-rendered text;
            # do not hydrate it from files excluded by the native renderer.
            if not sc.valid_path(b["path"]) or not sc.align(root, base, b)[2]:
                raise ValueError("unalignable stock packet")
        arms["stock"] = sc.pack(stock_blocks, "", CAP)[0]
        arms["scoped_postfilter"] = sc.pack([b for b in stock_blocks if b["path"] in files], "", CAP)[0]
        kept = sc.pack(stock_blocks, "", RESERVE_STOCK)[0]
        distinct = remove_previously_shown(direct, kept)
        packed = sc.pack(kept + distinct, "", CAP)[0]
        arms["mixed"] = packed if len(packed) > len(kept) else arms["stock"]
        metrics["stock_prefix_tokens"] = sc.tok(sc.wire("", kept))
    if trace is not None:
        if stock is None:
            raise ValueError("trace requires its native packet")
        if isinstance(trace,dict):
            if trace.get("base") != base or trace.get("id") != stock.get("id"):
                raise ValueError("trace identity mismatch")
            trace = trace["ranges"]
        if not isinstance(trace, list):
            raise ValueError("invalid trace")
        bm, native = common_orders(ranked, trace, files)
        metrics.update(trace_rows=len(trace), common_positive_windows=len(bm),
                       unmatched_positive_windows=len(ranked)-len(bm))
        arms["common_bm25"] = sc.pack(disjoint(bm, files), "", CAP)[0]
        arms["common_stock"] = sc.pack(disjoint(native, files), "", CAP)[0]
    if not store.unchanged(files):
        raise ValueError("changed source; discard this run")
    metrics["tokens"] = {k:sc.tok(sc.wire("", bs)) for k,bs in arms.items()}
    return {"arms":arms, "metrics":metrics}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ref55", type=Path, required=True)
    p.add_argument("--repo", type=Path, required=True)
    p.add_argument("--expected-head", required=True)
    p.add_argument("--query", required=True)
    p.add_argument("--stock", type=Path)
    p.add_argument("--trace", type=Path)
    p.add_argument("--native-paths", type=Path, help="Optional JSON array of native-indexed file paths")
    a = p.parse_args()
    m, sc = helpers(a.ref55)
    read = lambda path: json.loads(path.read_text()) if path else None
    stock = read(a.stock)
    manifest = read(a.native_paths) if a.native_paths else (stock or {}).get("indexed_paths")
    trace = read(a.trace) if a.trace else (stock or {}).get("trace")
    if manifest is not None and not (isinstance(manifest,list) and all(isinstance(x,str) for x in manifest)):
        p.error("invalid native path manifest")
    result = experiment(a.repo, a.expected_head, a.query, stock, trace, m, sc,
                        set(manifest) if manifest is not None else None)
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()

