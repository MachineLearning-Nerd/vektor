"""Check a private direct-only stage capture against independently pinned source."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import sys


STAGES = ("scoped", "admitted", "prepack", "emitted")
MAX_BYTES = 1 << 20
MAX_ROWS = 512


def require(ok):
    if not ok:
        raise ValueError("invalid capture")


def unique(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs))
    return data


def parse(data):
    require(len(data) <= MAX_BYTES)
    obj = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    require(type(obj) is dict and type(obj.get("version")) is int and obj["version"] == 1)
    return obj


def physical(source):
    # Rust str::lines: only LF and CRLF terminate lines, never a lone CR.
    *ends, tail = source.split("\n")
    return [s.removesuffix("\r") for s in ends] + ([tail] if tail else [])


def snapshot(raw, pin):
    require(sha256(raw).hexdigest() == pin)
    doc = parse(raw)
    require(set(doc) == {"version", "files", "probes"} and type(doc["files"]) is dict)
    files = {}
    for path, source in doc["files"].items():
        require(len(path) <= 256 and all(part not in {".", ".."} and
                re.fullmatch(r"[-.a-zA-Z0-9_]+", part) for part in path.split("/")))
        require(type(source) is str and "\x00" not in source)
        source.encode("utf-8")  # Reject lone surrogates.
        files[path] = physical(source)
    probes = doc["probes"]
    require(type(probes) is list and 0 < len(probes) <= MAX_ROWS)
    for p in probes:
        require(type(p) is list and len(p) == 2 and p[0] in files
                and type(p[1]) is int and 1 <= p[1] <= len(files[p[0]]))
    require(len(set(map(tuple, probes))) == len(probes))
    return files, probes


def rows(stage, files, emitted):
    if stage is None:
        return None
    require(type(stage) is dict and set(stage) <= {"count", "rows"})
    n = stage["count"]
    require(type(n) is int and 0 <= n <= MAX_ROWS)
    if "rows" not in stage:
        return None
    data = stage["rows"]
    require(type(data) is list and len(data) <= n)
    out = []
    for row in data:
        require(type(row) is list and len(row) == 4)
        path, first, last, body = row
        require(path in files and type(first) is int and type(last) is int
                and 1 <= first <= last <= len(files[path]))
        require(body == "\n".join(files[path][first-1:last]))
        require(not emitted or body.strip())
        out.append((path, first, last))
    return out if len(out) == n else None


def prefix(parent, child):
    # Both bodies were verified against the same trusted source and start.
    return parent[:2] == child[:2] and parent[2] >= child[2]


def origins(scoped, admitted, prepack, emitted):
    # Check ordered multiplicity, NOT lineage. An earliest match is not an ID.
    remaining = iter(scoped)
    require(all(s in remaining for s in admitted))
    require(Counter(prepack) <= Counter(admitted))
    remaining = iter(prepack)
    require(all(any(prefix(p, e) for p in remaining) for e in emitted))

    stages = (scoped, admitted, prepack)
    result = []
    for e in emitted:
        parents = [p for p in prepack if prefix(p, e)]
        if len(parents) != 1 or any(stage.count(parents[0]) != 1 for stage in stages):
            result.append("unknown")
        else:
            p = parents[0]
            result.append(dict(scoped=scoped.index(p), admitted=admitted.index(p),
                               prepack=prepack.index(p), trimmed_lines=p[2] - e[2]))
    return result


def observe(probe, stages, lineage):
    path, line = probe
    def covers(row):
        return row[0] == path and row[1] <= line <= row[2]

    for stage, absent in zip(stages, ("not_in_captured_scoped_candidates",
                                      "absent_after_admission", "absent_before_pack")):
        if not any(map(covers, stage)):
            return absent
    if any(map(covers, stages[3])):
        return "emitted"
    candidates = [i for i, p in enumerate(stages[2]) if covers(p)]
    if len(candidates) == 1 and any(o != "unknown" and o["prepack"] == candidates[0]
                                    and o["trimmed_lines"] for o in lineage):
        return "prefix_omission"
    return "not_emitted"


def verify(manifest, pin, raw):
    files, probes = snapshot(manifest, pin)
    trace = parse(raw)
    require(set(trace) == {"version", "manifest_sha256", "full_index", "related",
                           "excluded_count", "stages"} and trace["manifest_sha256"] == pin)
    require(type(trace["full_index"]) is bool and type(trace["related"]) is bool)
    require(type(trace["excluded_count"]) is int and 0 <= trace["excluded_count"] < 2**32)
    captured = trace["stages"]
    require(type(captured) is dict and set(captured) <= set(STAGES))
    stages = [rows(captured.get(k), files, k == "emitted") for k in STAGES]
    result = dict(version=1, excluded_count=trace["excluded_count"], token_check="unknown")
    if not trace["full_index"] or trace["related"] or None in stages:
        return dict(result, observations=["unknown"] * len(probes), origins="unknown")
    lineage = origins(*stages)
    return dict(result, observations=[observe(p, stages, lineage) for p in probes],
                origins=lineage)


def read(path):
    with Path(path).open("rb") as stream:
        return stream.read(MAX_BYTES + 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--pin", required=True)
    parser.add_argument("--trace", required=True, help="Trace JSON path, or '-' for stdin.")
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(MAX_BYTES + 1) if args.trace == "-" else read(args.trace)
        report = verify(read(args.manifest), args.pin, raw)
    except (ValueError, TypeError, KeyError, OSError, RecursionError):
        print("invalid ledger input", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
