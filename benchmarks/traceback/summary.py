"""Produce a compact checked receipt: counts and packet digests, no repository text."""

import collections
import hashlib
import json
import sys


def summary(paths):
    groups = collections.defaultdict(list)
    versions = set()
    for p in paths:
        for x in map(json.loads, open(p)):
            assert "error" not in x, (x["id"], x.get("error"))
            assert x["stock"]["sha"] == x["default"]["sha"]
            groups[(x["kind"], x["cap"])].append(x)
            versions.add((x["stock_bin"], x["candidate_bin"]))
    assert len(versions) == 1
    old, new = next(iter(versions))
    out = {"stock": old, "candidate": new, "cohorts": {}}
    expected = {
        "native": 20,
        "native-familiar": 7,
        "dev": 16,
        "dev-aligned": 16,
        "control": 20,
        "fresh": 6,
    }
    assert set(groups) == {(k, b) for k in expected for b in (2000, 8000)}
    for (kind, cap), rows in sorted(groups.items()):
        assert len(rows) == len({x["id"] for x in rows}) == expected[kind]
        stats = dict(
            cases=len(rows),
            inputs=hashlib.sha256(
                "".join(sorted(x["input_sha"] for x in rows)).encode()
            ).hexdigest(),
        )
        for arm in ("stock", "literal", "linked"):
            entries = [x[arm] for x in rows]
            stats[arm] = dict(
                **{
                    k: sum(r[k] for r in entries)
                    for k in (
                        "calls",
                        "links",
                        "wrong",
                        "unverified",
                        "moved_match",
                        "file_hit",
                        "span_hit",
                        "hits",
                        "needed",
                        "returned",
                        "tokens",
                        "request_tokens",
                        "reply_tokens",
                        "result_bytes",
                        "metadata_tokens",
                    )
                },
                statuses=dict(sorted(collections.Counter(r["status"] for r in entries).items())),
                context_sha=hashlib.sha256(
                    "".join(x[arm]["sha"] for x in sorted(rows, key=lambda x: x["id"])).encode()
                ).hexdigest(),
            )
        out["cohorts"][kind + "/" + str(cap)] = stats
    return out


if __name__ == "__main__":
    print(json.dumps(summary(sys.argv[1:]), indent=2))
