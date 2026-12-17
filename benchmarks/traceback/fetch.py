import concurrent.futures
import hashlib
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


def digest(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def pins():
    return json.loads(Path(__file__).with_name("pins.json").read_text())


def verify(i):
    root = Path("roots", i)
    entries = {}
    for p in root.rglob("*"):
        assert not p.is_symlink()
        if p.is_file():
            entries[p.relative_to(root).as_posix()] = digest(p)
    assert (
        hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()
        == pins()[i]["universe"]
    ), "Changed source tree"


def main(r):
    i = r["id"]
    repo = r["repo"]
    sha = r["commit"]
    assert re.fullmatch("[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+", repo) and re.fullmatch("[0-9a-f]{40}", sha)
    assert re.fullmatch("[a-zA-Z0-9_-]+", i)
    root = Path("roots", i)
    arc = Path("cache", i + ".tgz")
    manifest = Path("cache", i + ".json")
    if manifest.exists() and root.exists():
        return
    if not arc.exists():
        tmp = arc.with_suffix(".tmp")
        subprocess.run(
            [
                "curl",
                "--fail",
                "--location",
                "--max-time",
                "185",
                "--proto",
                "=https",
                "--max-filesize",
                "100000000",
                "-sS",
                f"https://codeload.github.com/{repo}/tar.gz/{sha}",
                "-o",
                str(tmp),
            ],
            check=True,
        )
        tmp.rename(arc)
    assert digest(arc) == pins()[i]["archive"], "Changed source archive"
    with tempfile.TemporaryDirectory(dir="roots") as temp, tarfile.open(arc, "r|gz") as tar:
        n = 0
        size = 0
        files = {}
        skipped = []
        for item in tar:
            n += 1
            size += item.size
            if n > 50000 or size > 512000000:
                raise ValueError("archive cap")
            if not item.isfile():
                continue
            top, sep, path = item.name.partition("/")
            assert top == repo.split("/")[1] + "-" + sha and sep
            if not (
                path.endswith(".py")
                or path.split("/")[-1]
                in [".gitignore", ".ignore", ".vektorignore", ".vektor-ignore"]
            ):
                continue
            if (
                not re.fullmatch(r"[a-zA-Z0-9_./ -]+", path)
                or set(path.split("/")) & {"", ".", "..", ".git"}
                or item.size > 2097152
            ):
                skipped.append(path)
                continue
            out = Path(temp, path)
            out.parent.mkdir(exist_ok=True, parents=True)
            with out.open("xb") as f:
                f.write(tar.extractfile(item).read())
            files[path] = digest(out)
        assert files
        Path(temp).rename(root)
    row = dict(
        id=i,
        sha=sha,
        archive=digest(arc),
        n=len(files),
        skipped=skipped,
        universe=hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
    )
    manifest.write_text(json.dumps(row) + "\n")
    print(i, row["n"], len(skipped), arc.stat().st_size, flush=True)


def safe(r):
    try:
        main(r)
    except Exception as e:
        raise RuntimeError(r["id"]) from e


if __name__ == "__main__":
    assert sys.argv[1] in ("dev", "fresh")
    rows = [r for r in json.load(open("panel.json")) if r["split"] == "dev"]
    if sys.argv[1] == "fresh":
        rows = json.load(open("fresh.json"))
    for d in ("cache", "roots"):
        Path(d).mkdir(exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(3) as t:
        list(t.map(safe, rows))
