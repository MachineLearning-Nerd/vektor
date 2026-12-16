import concurrent.futures, hashlib, json, os, subprocess, tarfile
from pathlib import Path
spec=Path(__file__).resolve().with_name("holdout.json")
assert hashlib.sha256(spec.read_bytes()).hexdigest()=="5fd76b9a8a34f8376471848323c03ac619e779629cde87c9d2fdc90beb1f3df4"
chosen={}
for row in sorted(json.loads(spec.read_text())["tasks"],key=lambda x:x["id"]):
    chosen.setdefault(row["repo"],row)
assert len(chosen)==6
data=Path("archives");data.mkdir(exist_ok=True)
def inspect(row):
    target=data/(row["base_commit"]+".tgz")
    command=["curl","--proto","=https","--proto-redir","=https","--max-time","90","--max-filesize",str(2*1024*1024),
             "-fsSL",f"https://codeload.github.com/{row['repo']}/tar.gz/{row['base_commit']}","-o",str(target)]
    p=subprocess.run(command,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=100)
    size=target.stat().st_size if target.exists() else 0
    if p.returncode != 0:
        return dict(**row, bytes=size,status={28:"time_limit",63:"compressed_size_limit"}.get(p.returncode,"download_error"),curl_exit=p.returncode)
    if size>2*1024*1024:
        return dict(**row,bytes=size,status="compressed_size_limit")
    files=set()
    try:
        with tarfile.open(target) as tar:
            for member in tar:
                if member.isfile():
                    prefix, sub = member.name.split("/", 1)
                    if not prefix.endswith("-"+row["base_commit"]) or Path(sub).is_absolute() or ".." in Path(sub).parts or sub in files:
                        raise ValueError("invalid entry")
                    files.add(sub)
    except (ValueError,tarfile.TarError):
        return dict(**row,bytes=size,status="invalid_archive")
    return dict(**row,bytes=size,status="ready",archive_sha256=hashlib.sha256(target.read_bytes()).hexdigest(),file_count=len(files))
with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
    for outcome in pool.map(inspect,chosen.values()):
        print(json.dumps(outcome,sort_keys=True),flush=True)
