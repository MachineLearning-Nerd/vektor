import collections
import json
import os
import re
from pathlib import Path

import duckdb

base = Path(os.environ["REPO"]) / "benchmarks/ranking"
hold = json.load(open(base / "holdout.json"))
exclude = set(x["id"] for x in hold["tasks"])
exclude.update(("pallets__flask-5014", "psf__requests-1142"))
hashes = set(x["base_commit"] for x in hold["tasks"])
pkg = {
    "matplotlib": "lib/matplotlib",
    "pytest": "src/_pytest",
    "flask": "src/flask",
    "scikit-learn": "sklearn",
}


def pathify(repo, path):
    name = repo.split("/")[-1]
    source = pkg.get(name, name)
    path = path.strip().replace("\\", "/")
    if not path.endswith(".py") or "/.." in path:
        return None
    for marker in [source, source.split("/")[-1], "tests"]:
        m = re.search(r"^(?:.*/)?(" + re.escape(marker) + r"/[a-zA-Z_0-9./-]+?\.py)$", path)
        if m:
            return m[1] if marker in (source, "tests") else source + "/" + m[1].split("/", 1)[1]


def read():
    ds = duckdb.read_parquet("test.parquet").filter(
        "instance_id not in "
        + str(tuple(exclude))
        + " and base_commit not in "
        + str(tuple(hashes))
    )
    for repo, i, commit, diag in ds.project(
        "repo,instance_id,base_commit,problem_statement"
    ).fetchall():
        if (
            i in exclude
            or commit in hashes
            or re.search(hold["exclude_case_insensitive"], diag, re.I)
        ):
            continue
        lines = diag.splitlines()
        trace = []
        for k, l in enumerate(lines):
            m = re.fullmatch(
                r"""\s*(?:File ["'](.+?\.py)["'], line ([0-9]+), in (\w+)|([\w./-]+\.py):([0-9]+): in (\w+))\s*""",
                l,
            )
            if not m:
                continue
            path, line, fn = m.groups()[:3] if m[1] else m.groups()[3:]
            path = pathify(repo, path)
            nextline = lines[k + 1].strip() if k + 1 < len(lines) else ""
            trace.append((path, int(line), fn, nextline, k))
        pairs = []
        for a, b in zip(trace, trace[1:]):
            if not a[0] or not b[0] or a[4] + 2 != b[4] or a[0] == b[0]:
                continue
            if not a[3] or not b[3] or not "(" in a[3] or len(a[3]) > 256 or len(b[3]) > 256:
                continue
            if re.search(r"\b" + re.escape(b[2]) + r"\s*\(", a[3]):
                pairs.append((a, b))
        if pairs:
            yield {"repo": repo, "id": i, "commit": commit, "pairs": pairs}


def select():
    matched = []
    seen = set()
    for r in sorted(read(), key=lambda x: x["id"]):
        seq = []
        for j, (a, b) in enumerate(r["pairs"]):
            bare = bool(re.search(r"(?<!\.)\b" + re.escape(b[2]) + r"\s*\(", a[3]))
            group = (r["repo"], a[0], a[2], a[3])
            if group in seen:
                continue
            seq.append((not bare, j, group))
        if not seq:
            continue
        method, j, group = min(seq)
        seen.add(group)
        matched.append(dict(id=r["id"], repo=r["repo"], commit=r["commit"], pair=j, method=method))
    return matched


if __name__ == "__main__":
    q = select()
    print(collections.Counter((r["repo"], r["method"]) for r in q))


def freeze():
    dev = {"django/django", "psf/requests", "pydata/xarray", "pylint-dev/pylint"}
    seen = set()
    out = []
    for r in select():
        repo = r["repo"]
        if r["method"]:
            if repo not in dev | {"pytest-dev/pytest", "astropy/astropy"} or repo in seen:
                continue
            seen.add(repo)
        out.append(dict(split="dev" if repo in dev else "reserve", **r))
    assert len(set(r["commit"] for r in out)) == len(out)
    for split in ["dev", "reserve"]:
        print(split, collections.Counter(r["repo"] for r in out if r["split"] == split))
    Path("panel.json").write_text(json.dumps(out, indent=2) + "\n")
