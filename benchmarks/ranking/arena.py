"""Paired, native rendered retrieval arena. Never import or run task repositories."""
import argparse
from collections import Counter
import hashlib
import json
from importlib.metadata import version
import platform
import os
from pathlib import Path
import re
import shutil
import sqlite3
import statistics
import subprocess
import tarfile
import tempfile
import time

import duckdb

from live import (BUDGETS, ENC, HERE, MODEL, MODEL_HASHES, PINS, Span, check_manifest,
                  check_space, check_span, context, arb_rows, identity, sha, tasks)
from capture import CB, cohort, get
from score import supplied

PROTOCOL = "rendered-arena-v1"
LOCK = "5fd76b9a8a34f8376471848323c03ac619e779629cde87c9d2fdc90beb1f3df4"
MIB = 1024 * 1024
DEV_ARMS = ("baseline", "lexical", "file", "rescue")
ZERO_ARMS = ("baseline-zero", "lexical-zero", "file-zero")
MAX_FILES = 16
MTIME = 1609459200
TRANSFER = {
    "05041faae6e19b6882e3074a": "fc1c43298de675e5252d0b44f97dc5e204bd4e1e",
    "49589b875553b5fd2bdb1687": "7f7bbe4569ea68e8dabee232eade069ef3310aea",
    "7db765ce2d8ea9b3f68029fd": "28e57f58b184b2305ace192e02496bb89f6fd8cb",
}


def locked():
    path = HERE / "holdout.json"
    if sha(path.read_bytes()) != LOCK:
        raise ValueError("Changed holdout manifest")
    return json.loads(path.read_text())


def dev():
    yield from cohort()
    for row, query in tasks("heldout-go"):
        yield row["id"], row["repo"], row["base_commit"], query, row["gold_spans"]


def transfer():
    samples = {r["id"]: r for r in arb_rows("benchmark/v2_trace2code/samples.jsonl")}
    for key, commit in TRANSFER.items():
        row = samples[key]
        query = json.dumps(row["query"], sort_keys=True, ensure_ascii=False)
        if row["base_commit"] != commit or re.search(locked()["exclude_case_insensitive"], query, re.I):
            raise ValueError("Unexpected transfer task")
        yield key, row["repo"], commit, query, row["gold_spans"]


def issues():
    spec = locked()
    dataset = get(spec["file"], CB)
    # Round-robin by repository, the first six from #24 first.
    for row in (r for i in range(4) for r in spec["tasks"][i::4]):
        fields = duckdb.execute("""
            SELECT repo, base_commit, problem_statement, gold_context FROM read_parquet(?)
            WHERE original_inst_id=?
        """, [str(dataset), row["id"]]).fetchall()
        if len(fields) != 1 or fields[0][:2] != (row["repo"], row["base_commit"]):
            raise ValueError("Unexpected task")
        repo, commit, query, gold = fields[0]
        if re.search(spec["exclude_case_insensitive"], query, re.I):
            raise ValueError("Unexpected task text")
        yield row["id"], repo, commit, query, json.loads(gold)


def archive_for(repo, commit):
    path = Path(f"archives/{commit}.tgz")
    if not path.exists():
        path.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as temp:
            out = Path(temp) / "download"
            subprocess.run(["curl", "--proto", "=https", "-fsSL", "--max-time", "1800",
                            "--max-filesize", str(64 * MIB), "-o", str(out),
                            f"https://codeload.github.com/{repo}/tar.gz/{commit}"],
                           check=True, timeout=1810, stderr=subprocess.DEVNULL)
            out.replace(path)
    if path.stat().st_size > 64 * MIB:
        raise ValueError("Archive too large")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != PINS.get(str(path), digest):
        raise ValueError("Unexpected archive")
    return path, digest


def read_files(archive, commit):
    files = {}
    size = 0
    with tarfile.open(archive, mode="r|gz") as tar:
        if tar.pax_headers.get("comment") != commit:
            raise ValueError("Wrong archive commit")
        for i, member in enumerate(tar):
            size += member.size
            if i >= 50_000 or size > 512 * MIB or member.size < 0:
                raise ValueError("Expanded archive limit")
            if not member.isfile():
                continue
            prefix, name = member.name.split("/", 1)
            if (not prefix.endswith("-" + commit) or "\\" in name or name in files
                    or any(c in ("", ".", "..") for c in name.split("/"))):
                raise ValueError("Invalid or duplicate archive member")
            files[name] = tar.extractfile(member).read()
    return files


def environment(home, data):
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LD_LIBRARY_PATH")}
    env.update(HOME=str(home), VEKTOR__INDEX__DATA_DIR=str(data),
               VEKTOR__EMBEDDING__BACKEND="onnx", VEKTOR__EMBEDDING__ONNX_MODEL=MODEL,
               VEKTOR_LOG="warn", RAYON_NUM_THREADS="2",
               VEKTOR__EMBEDDING__FALLBACK_TO_ONNX="false", RUST_MIN_STACK="16777216")
    return env


def prepare(exe, models, home, files):
    root, data = home / "source", home / "data"
    if shutil.disk_usage(home).free < 1024 * MIB:
        raise OSError("Insufficient temporary space")
    data.mkdir()
    (data / "models").symlink_to(models)
    for name, body in files.items():
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
        os.utime(dest, (MTIME, MTIME))
    out = subprocess.run([exe, "index", str(root)], env=environment(home, data),
                         text=True, capture_output=True, timeout=3600, check=True).stdout
    return {k: int(v) for k, v in re.findall(r"^(\w+): (\d+)$", out, re.M)}


def source_lines(body):
    # Keep form feeds and other non-LF characters on their original source line.
    lines = body.decode(errors="replace").split("\n")
    if lines[-1] == "":
        lines.pop()
    return [line.removesuffix("\r") for line in lines]


def line_set(spans, source):
    lines = set()
    for span in spans:
        check_span(span, source)
        lines.update(span.lines())
    return lines


def check_packet(meta, hits, source, cap):
    rendered, spans = [], []
    normalized = 0
    for hit in hits:
        start, end = map(int, hit["lines"].split("-"))
        span = Span(hit["file"], start, end)
        check_span(span, source)
        expected = source[span.file][start-1:end]
        actual = hit["content"].split("\n")
        if actual != expected:
            # Tree-sitter may omit indentation before the node and trailing trivia.
            expected = expected.copy()
            if actual[0] != expected[0]:
                expected[0] = expected[0].lstrip(" \t")
            if actual[-1] != expected[-1]:
                expected[-1] = expected[-1].rstrip(" \t")
            if actual != expected:
                raise ValueError("Citation mismatch")
            normalized += 1
        spans.append(span)
        rendered.append(f"{span.file}:{start}-{end}\n{hit['content']}")
    packet = "\n\n".join(rendered)
    tokens = len(ENC.encode_ordinary(packet))
    files = len({s.file for s in spans})
    expected = dict(format="citation-lines-v1", tokenizer="cl100k_base",
                    limit=cap, total_tokens=tokens)
    if (meta["rendered_budget"] != expected or tokens > cap or files > MAX_FILES
            or files != meta["files_included"]):
        raise ValueError("Rendered count or file cap mismatch")
    return dict(tokens=tokens, sha256=sha(packet.encode()), normalized=normalized, spans=spans)


def trace(meta, source, needed, targets):
    stages = {}
    for key in ("ranked_spans", "threshold_spans", "prepack_spans"):
        spans = [Span(*s) for s in meta[key]]
        paths = list(dict.fromkeys(s.file for s in spans))
        rows = line_set(spans, source)
        stages[key] = dict(hits=len(needed & rows), files=len(paths), spans=len(spans),
                           file_recall20=len(set(paths[:20]) & targets) / len(targets),
                           sha256=sha(json.dumps(spans).encode()))
    return stages


def packet_score(meta, hits, source, cap, needed, shown):
    packet = check_packet(meta, hits, source, cap)
    novel = line_set(packet["spans"], source) - shown
    correct = len(novel & needed)
    return dict(**packet, hits=correct, unseen=len(novel), recall=correct / len(needed),
                precision=correct / len(novel) if novel else 0.0)


def baseline_only(exe, home, query, source, needed, shown):
    env = environment(home, home / "data")
    packets = {}
    for cap in BUDGETS:
        meta, hits = context(exe, home / "source", env, query, cap, budget_mode="rendered",
                             max_files=MAX_FILES, min_relevance=0.5, trace_candidates=False)
        if any(k in meta for k in ("ranked_spans", "prepack_spans", "benchmark_selector")):
            raise ValueError("Unexpected trace on the production path")
        packets[str(cap)] = packet_score(meta, hits, source, cap, needed, shown)
    return {"baseline": dict(packets=packets)}


def measure(exe, home, query, source, needed, shown, targets, arms):
    if arms == ("baseline",):
        return baseline_only(exe, home, query, source, needed, shown)
    root = home / "source"
    env = environment(home, home / "data")
    results = {}
    raw = None
    pools = {}
    survivors = {}
    stock = {}
    for arm in arms:
        selector = arm.removesuffix("-zero")
        threshold = 0.0 if arm.endswith("-zero") else 0.5
        opts = dict(budget_mode="rendered", max_files=MAX_FILES, min_relevance=threshold)
        if selector != "baseline":
            opts["benchmark_selector"] = selector
        packets = {}
        for cap in BUDGETS:
            meta, hits = context(exe, root, env, query, cap, **opts)
            if meta["benchmark_selector"] != selector:
                raise ValueError("Wrong selector")
            current = trace(meta, source, needed, targets)
            ranked = current["ranked_spans"]["sha256"]
            if raw is not None and raw != ranked:
                raise ValueError("Raw candidate order changed")
            raw = ranked
            pool = (current["threshold_spans"]["sha256"],
                    Counter(map(tuple, meta["prepack_spans"])))
            passing = Counter(map(tuple, meta["threshold_spans"]))
            if selector == "rescue":
                extra = Counter()
                for path, start, end, old, new in meta["rescued_spans"]:
                    if not 0 <= old < threshold <= new <= 1:
                        raise ValueError("Unexpected rescue scores")
                    extra[path, start, end] += 1
                if passing != survivors[threshold] + extra:
                    raise ValueError("Unexpected threshold change")
                pool_order = list(stock[threshold])
                by_file = Counter()
                for i, (path, lo, hi, _, _) in enumerate(meta["rescued_spans"]):
                    if i >= 8 or by_file[path] >= 2:
                        raise ValueError("Unbounded rescue")
                    if any(path == p and lo <= b and hi >= a for p, a, b in pool_order):
                        raise ValueError("Overlapping rescue")
                    by_file[path] += 1
                    pool_order.insert(2*i + 1, (path, lo, hi))
                if pool_order != list(map(tuple, meta["prepack_spans"])):
                    raise ValueError("Rescue changed the underlying order")
                current["rescued"] = dict(count=sum(extra.values()),
                                          sha256=sha(json.dumps(meta["rescued_spans"]).encode()))
            elif pools.setdefault(threshold, pool) != pool:
                raise ValueError("Unequal candidate pools")
            else:
                survivors[threshold] = passing
                if selector == "baseline":
                    stock[threshold] = list(map(tuple, meta["prepack_spans"]))
            if not passing <= Counter(map(tuple, meta["ranked_spans"])):
                raise ValueError("Candidates added before expansion")
            if packets and current != stages:
                raise ValueError("Ranking changed between budgets")
            stages = current
            packet = packet_score(meta, hits, source, cap, needed, shown)
            candidates = iter(meta["prepack_spans"])
            for path, start, end in packet["spans"]:
                if not any(p == path and lo == start and hi >= end for p, lo, hi in candidates):
                    raise ValueError("Packet is not a subsequence of prepack prefixes")
            packets[str(cap)] = packet
        results[arm] = dict(stages=stages, packets=packets)
    return results


def evaluate(exe, home, counts, files, query, gold, arms):
    index = home / "data" / sha(str(home / "source").encode())
    check_space(json.loads((index / "vector_meta.json").read_text()), "bge-cls")
    with sqlite3.connect(index / "state.db") as db:
        names = [p for p, in db.execute(
            "SELECT rel_path FROM file_hashes WHERE status='indexed' ORDER BY rel_path")]
    check_manifest(names, counts)
    labels = [Span(g.get("path") or g["file"], g["start_line"], g["end_line"]) for g in gold]
    targets = {s.file for s in labels}
    source = {p: source_lines(files[p]) for p in set(names) | targets}
    annotated = line_set(labels, source)
    shown = supplied(query, source)
    needed = annotated - shown
    if not needed:
        raise ValueError("No unseen labels")
    eligible = {p: source[p] for p in names}
    results = measure(exe, home, query, eligible, needed, shown, targets, arms)
    return dict(index=counts, eligible_sha256=sha(json.dumps(names).encode()),
                targets=len(targets), targets_outside_eligible=len(targets - set(names)),
                needed=len(needed), supplied=len(annotated & shown), arms=results)


def task_row(task, exe, indexer, models, arms, provenance):
    key, repo, commit, query, gold = task
    result = dict(id=key, repo=repo, base_commit=commit, query_sha256=sha(query.encode()),
                  model=MODEL, protocol=PROTOCOL, **provenance)
    stage = "archive"
    times = result["stage_seconds"] = {}
    start = time.monotonic()
    try:
        archive, result["archive_sha256"] = archive_for(repo, commit)
        files = read_files(archive, commit)
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            times[stage] = round(time.monotonic() - start, 3)
            start, stage = time.monotonic(), "index"
            counts = prepare(indexer, models, home, files)
            times[stage] = round(time.monotonic() - start, 3)
            start, stage = time.monotonic(), "query_or_validation"
            result.update(evaluate(exe, home, counts, files, query, gold, arms))
        result["status"] = "ok"
    except (subprocess.SubprocessError, OSError, ValueError, RuntimeError, KeyError,
            tarfile.TarError, sqlite3.Error) as error:
        result.update(status="unscored", stage=stage, reason=type(error).__name__)
        if isinstance(error, subprocess.CalledProcessError):
            result["exit_code"] = error.returncode
    times[stage] = round(time.monotonic() - start, 3)
    return result


def metrics(arm):
    packets = arm["packets"]
    return (packets["8000"]["recall"], packets["2000"]["recall"],
            packets["8000"]["precision"], packets["2000"]["precision"],
            arm["stages"]["prepack_spans"]["file_recall20"])


def report(rows, winner):
    expected = {r["id"]: (r["repo"], r["base_commit"]) for r in locked()["tasks"]}
    if (len(set(r["id"] for r in rows)) != len(rows) or
            any(expected.get(r["id"]) != (r["repo"], r["base_commit"]) for r in rows)):
        raise ValueError("Unknown or duplicate task")
    if (len({(r["binary_sha256"], r["indexer_sha256"]) for r in rows}) != 1 or
            any(r["protocol"] != PROTOCOL or r["model"] != MODEL
                or r["embedding_space"] != "bge-cls" for r in rows)):
        raise ValueError("Mixed provenance")
    paired = [r for r in rows if r["status"] == "ok"]
    if any(set(r["arms"]) != {"baseline", winner} for r in paired):
        raise ValueError("Run only the frozen baseline and one challenger")
    repos = sorted({repo for repo, _ in expected.values()})
    per_repo = {}
    for repo in repos:
        pairs = [r["arms"] for r in paired if r["repo"] == repo]
        def totals(key):
            return [sum(values) for values in zip(*(metrics(p[key]) for p in pairs))] if pairs else [0.] * 5
        n = len(pairs)
        delta = [a-b for a, b in zip(totals(winner), totals("baseline"))]
        per_repo[repo] = dict(scored=n, utility_delta=[v/4 for v in delta],
                              paired_delta=[v/n for v in delta] if n else None)
    macro = [statistics.mean(values) for values in zip(*(r["utility_delta"] for r in per_repo.values()))]
    comparable = [r["paired_delta"] for r in per_repo.values() if r["scored"]]
    paired_macro = [statistics.mean(v) for v in zip(*comparable)] if comparable else None
    improved = sum(r["utility_delta"][0] > 0 for r in per_repo.values())
    passed = (len(paired) == len(expected) and improved >= 3 and macro[0] >= .05
              and min(macro[1:]) >= 0)
    return dict(attempted=len(rows), scored=len(paired), planned=len(expected), winner=winner,
                metrics=["recall8k", "recall2k", "precision8k", "precision2k", "prepack_R20"],
                per_repo=per_repo, utility_macro_delta=macro, paired_macro_delta=paired_macro,
                repos_improved=improved,
                retrieval_gate_passed=passed)


def verify_checkpoint(row, task, manifest):
    # run.json describes a directory, not each individual copyable result.
    fields = ("protocol", "binary_sha256", "indexer_sha256", "embedding_space")
    if ((row["id"], row["repo"], row["base_commit"], row["query_sha256"])
            != (*task[:3], sha(task[3].encode()))
            or row["model"] != MODEL or any(row[k] != manifest[k] for k in fields)
            or row.get("run_sha256") != sha(json.dumps(manifest, sort_keys=True).encode())
            or row["status"] not in ("ok", "unscored")
            or row["status"] == "ok" and set(row["arms"]) != set(manifest["arms"])):
        raise ValueError("Mismatched checkpoint")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("models", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--indexer", type=Path, help="Use this Vektor build for indexing only")
    parser.add_argument("--resume", action="store_true", help="Continue the same trusted local run")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--baseline-only", action="store_true",
                       help="Unmodified Vektor on development. No trace feature required.")
    group.add_argument("--zero", action="store_true", help="Diagnostic threshold=0 on development only")
    group.add_argument("--transfer", choices=("lexical", "file", "rescue"),
                       help="Separate exploratory ARB transfer, not part of the holdout")
    group.add_argument("--holdout", choices=("lexical", "file", "rescue"),
                        help="Freeze a single challenger instead of running the development arena")
    args = parser.parse_args()
    exe = args.executable.resolve()
    indexer = (args.indexer or exe).resolve()
    models = args.models.resolve()
    provenance = identity(exe, "bge-cls")
    provenance["indexer_sha256"] = identity(indexer, "bge-cls")["binary_sha256"]
    for relative, expected in MODEL_HASHES.items():
        if sha((models / MODEL.replace("/", "--") / relative).read_bytes()) != expected:
            raise ValueError("Unexpected model artifact")
    winner = args.holdout or args.transfer
    arms = ("baseline", winner) if winner else DEV_ARMS
    if args.zero:
        arms = ZERO_ARMS
    if args.baseline_only:
        arms = ("baseline",)
    suite = issues if args.holdout else transfer if args.transfer else dev
    manifest = dict(**provenance, arms=list(arms), protocol=PROTOCOL, suite=suite.__name__,
                    model_hashes=MODEL_HASHES, python=platform.python_version(),
                    packages={name: version(name) for name in ("duckdb", "tiktoken")},
                    script_sha256={str(p.relative_to(HERE.parent)): sha(p.read_bytes()) for p in (
                        Path(__file__).resolve(), HERE / "live.py", HERE / "SHA256SUMS",
                        HERE.parent / "graph" / "SHA256SUMS", HERE.parent / "graph" / "capture.py",
                        HERE.parent / "graph" / "score.py")}, lock_sha256=LOCK)
    config = args.output / "run.json"
    if args.resume:
        if json.loads(config.read_text()) != manifest:
            raise ValueError("Different runner, build or protocol")
    else:
        args.output.mkdir(parents=True)
        config.write_text(json.dumps(manifest, sort_keys=True) + "\n")
    rows = []
    for task in suite():
        target = args.output / f"{task[0]}.json"
        row = None
        if args.resume and target.exists():
            row = json.loads(target.read_text())
            verify_checkpoint(row, task, manifest)
        if row is None or (row["status"] == "unscored" and row["stage"] == "archive"):
            attempt = task_row(task, exe, indexer, models, arms, provenance)
            attempt["run_sha256"] = sha(json.dumps(manifest, sort_keys=True).encode())
            if row is not None:
                prior = row.pop("previous_downloads", [])
                attempt["previous_downloads"] = [*prior, row]
            row = attempt
            tmp = target.with_suffix(".tmp")
            tmp.write_text(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
            tmp.replace(target)
        print(row["id"], row["status"], row.get("stage", ""), flush=True)
        rows.append(row)
    if args.holdout:
        print(json.dumps(report(rows, args.holdout), sort_keys=True, indent=2))
    if any(r["status"] != "ok" for r in rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
