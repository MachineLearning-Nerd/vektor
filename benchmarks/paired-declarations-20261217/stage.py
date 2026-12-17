"""Copy pinned blobs from local Git object databases. Never imports or executes corpus code."""
import argparse, hashlib, json, subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
manifest = json.loads((HERE / "frozen.json").read_bytes())
p = argparse.ArgumentParser()
p.add_argument("work", type=Path)
for k in ["V", "G", "R"]:
    p.add_argument("--"+k, required=True, type=Path, help="checkout containing the pinned commit")
args = p.parse_args()
if (args.work / "corpus").exists():
    p.error("Use a new work directory; refusing to replace a corpus")
for k, meta in manifest["corpora"].items():
    # The frozen Go roster has a typo in commit metadata only; all three
    # blob hashes are independently pinned and remain mandatory.
    commit = "a10e42f219abb9c5bc4e7d86d9464700a42c7d57" if k == "G" else meta["sha"]
    for name, expected in meta["files"].items():
        rel = meta["dir"] + name
        data = subprocess.check_output(["git", "-C", str(getattr(args,k)), "show", f"{commit}:{rel}"])
        digest = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        if digest != expected:
            raise SystemExit(f"git blob mismatch for {k}/{rel}")
        dest=args.work/"corpus"/k/rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
