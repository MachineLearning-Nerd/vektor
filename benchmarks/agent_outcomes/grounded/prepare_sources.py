#!/usr/bin/env python3
"""Copy frozen snapshots from local git checkouts, without executing source."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

REVISIONS = {
    "psf/requests": "0e322af87745eff34caffe4df68456ebc20d9068",
    "pallets/flask": "c12a5d874c5a014495eb2db8a73f40037bc813ac",
    "golang/go": "a10e42f219abb9c5bc4e7d86d9464700a42c7d57",
    "MachineLearning-Nerd/vektor": "dbfd9ae3cbf3760e4bd9e12d6bf825bdfd5cd0b4",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", required=True, type=Path)
    parser.add_argument("--flask", required=True, type=Path)
    parser.add_argument("--go", required=True, type=Path)
    parser.add_argument("--vektor", required=True, type=Path)
    parser.add_argument("--fixture-dir", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    source_dir = args.fixture_dir / "sources"
    manifest = json.loads((args.fixture_dir / "frozen.json").read_text(encoding="utf-8"))
    verified = {}
    for row in manifest["sources"]:
        repo = row["repo"]
        path = getattr(args, repo.split("/")[-1])
        blob = subprocess.check_output(
            ["git", "-C", str(path), "show", f'{REVISIONS[repo]}:{row["path"]}']
        )
        if hashlib.sha1(f"blob {len(blob)}\0".encode() + blob).hexdigest() != row["blob"]:
            raise ValueError(f'Incorrect blob for {row["id"]}')
        if not row["id"].isalnum():
            raise ValueError("Invalid fixture id")
        verified[row["id"]] = blob
    source_dir.mkdir(exist_ok=True)
    for name, blob in verified.items():
        (source_dir / name).write_bytes(blob)


if __name__ == "__main__":
    main()

