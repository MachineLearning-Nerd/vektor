"""Select issue *inputs only*. No patch field is read by the retriever."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import time
import duckdb

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "symbol"))
from bench import env, hash_file

DATA = "d4f5a245c75319fa8240c540674958c4d491e82edf274b144d43836bdcbc4567"
BASE = "16d78dfbc12370c2ba6ec9d28b7a17a618dbe0c8"
PACKAGES = ("pallets/flask", "psf/requests", "mwaskom/seaborn", "pylint-dev/pylint")
SKIP = r"\.py\b|traceback|^(?:FAILED|E\s{3,})|/blob/|/tree/"
PRIOR = {"psf__requests-1142", "pallets__flask-5014"}


def digest(s):
    return sha256(s.encode()).hexdigest()


def source():
    p = Path(os.environ['PARQUET']).resolve()
    if hash_file(p) != DATA:
        raise ValueError("unexpected SWE-bench release")
    return duckdb.read_parquet(str(p))


def select():
    locked = json.loads((HERE.parent / "ranking" / "holdout.json").read_text())
    excluded = {t['id'] for t in locked["tasks"]} | PRIOR
    bases = {t['base_commit'] for t in locked["tasks"]}
    for suite in ("graph", "ranking"):
        for line in (HERE.parent / suite / "SHA256SUMS").read_text().splitlines():
            if "archives/" in line:
                bases.add(Path(line.split()[1]).stem)
    issues = source().project("repo, instance_id, base_commit, problem_statement").fetchall()
    result = []
    for repo in PACKAGES:
        candidates = [(t,c,q) for r,t,c,q in issues if r == repo and t not in excluded
                      and c not in bases and 60 <= len(q) <= 3000
                      and not re.search(locked["exclude_case_insensitive"]+"|"+SKIP, q, re.I|re.M)]
        for t,c,q in sorted(candidates,key=lambda x:digest("vektor-unknown-v1:"+x[0]))[:3]:
            if not re.fullmatch(r'[a-zA-Z0-9_-]+', t) or not re.fullmatch(r'[0-9a-f]{40}', c):
                raise ValueError("malformed ID")
            result.append(dict(repo=repo,id=t,sha=c,query_sha=digest(q),query=q))
    if len(result)!=12 or len({r['sha'] for r in result})!=12:
        raise ValueError("incomplete or duplicate dev panel")
    return result


def inventory(root):
    files = {}
    for p in sorted(root.rglob("*")):
        if p.is_symlink():
            raise ValueError("unexpected link")
        if p.is_file():
            files[p.relative_to(root).as_posix()] = hash_file(p)
    return dict(files=len(files),tree=digest(json.dumps(files,sort_keys=True)))


def stage(row):
    t,c,repo = row["id"],row["sha"],row["repo"]
    archive = Path("archives",c+".tgz")
    archive.parent.mkdir(exist_ok=True)
    expected = row.get('archive')
    if not archive.exists():
        if not expected and not os.environ.get("DEVELOP"):
            raise ValueError("missing archive checksum")
        url=f"https://codeload.github.com/{repo}/tar.gz/{c}"
        subprocess.run(["curl","-fsSL","--proto","=https","--proto-redir","=https",
                        "--max-filesize","33554432","--max-time","75","--retry","2",
                        url,"-o",str(archive)], check=True)
    actual=hash_file(archive)
    if expected and actual != expected:
        raise ValueError("archive checksum mismatch")
    pkg = repo.split('/')[1]
    root = Path("roots",t)
    if not root.exists():
        total = 0
        with tarfile.open(archive,"r:gz") as bundle:
            if bundle.pax_headers.get("comment") != c:
                raise ValueError("wrong base commit")
            for m in bundle:
                f=PurePosixPath(m.name)
                if not m.isfile() or f.suffix!=".py":
                    continue
                if f.is_absolute() or ".." in f.parts or "\\" in m.name or f.parts[0]!=pkg+"-"+c:
                    raise ValueError("unsafe or inconsistent archive")
                p=PurePosixPath(*f.parts[1:])
                if not (p.parts[:1]==(pkg,) or p.parts[:2]==("src",pkg)):
                    continue
                if {"tests","test","vendor","_vendor","packages"} & set(p.parts):
                    continue
                total+=m.size
                if m.size>1024*1024 or total>8*1024*1024:
                    raise ValueError("source exceeded budget")
                raw=bundle.extractfile(m).read()
                raw.decode("utf8")
                out=root/p
                out.parent.mkdir(parents=True,exist_ok=True)
                with out.open("xb") as stream: stream.write(raw)
    tree=inventory(root)
    if not tree["files"] or (expected and tree!=row["inventory"]):
        raise ValueError("wrong source tree")
    print(t,actual,tree,flush=True)
    return dict(archive=actual,inventory=tree)


def index(t):
    root=Path('roots',t).resolve()
    start=time.monotonic()
    opts=env(t)
    opts.update(RAYON_NUM_THREADS="1",OMP_NUM_THREADS="1")
    r=subprocess.run([os.environ["STOCK"],"index",str(root)],capture_output=True,
                     text=True, timeout=600, env=opts)
    print(t,round(time.monotonic()-start,3),r.returncode,r.stdout[-380:],r.stderr[-80:],flush=True)
    r.check_returncode()
    counts={k:int(v) for k,v in re.findall(r"^(\w+): (\d+)$",r.stdout,re.M)}
    expected=inventory(root)["files"]
    if (counts["files"]!=expected or counts["failed"] or counts["skipped_secrets"]
            or counts["changed"]+counts["unchanged"]!=expected):
        raise ValueError("incomplete or partially secret-filtered index")


if __name__=="__main__":
    rows=select()
    path=Path("cases.json")
    tasks=[{k:v for k,v in r.items() if k!="query"} for r in rows]
    if os.environ.get("DEVELOP"):
        Path("selection.json").write_text(json.dumps(tasks,indent=2)+"\n")
        print("selected",hash_file("selection.json"),flush=True)
    else:
        saved=json.loads(path.read_text())
        if any(not a.items()<=b.items()
               for a,b in zip(tasks,saved,strict=True)):
            raise ValueError("unexpected panel")
        tasks=saved
    for task in tasks:
        task.update(stage(task))
        if "index" in sys.argv[1:]:
            index(task["id"])
    if os.environ.get("DEVELOP"):
        with path.open("x") as f: print(json.dumps(tasks,indent=2),file=f)
