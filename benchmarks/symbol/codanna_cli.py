"""Optional Linux comparator; run only with the trusted official executable."""
from pathlib import Path
import json, subprocess, os, time, shutil, re
from bench import compact, verify, tokens, hash_file, sha

def run(proj,args):
    executable = Path(os.environ["CODANNA"]).resolve()
    if hash_file(executable) != "b96f6768ed5255778bdc3d03b9660b93a309d3c8686d5322d94b2d8a75f8b60d":
        raise ValueError("Expected verified v0.18.0 Linux x64 binary")
    root = Path("codanna-index",proj).resolve()
    home = root.parent / "home"
    home.mkdir(parents=True, exist_ok=True)
    return subprocess.run([str(executable), *args[1:]], cwd=root, capture_output=True,
                          text=True,timeout=45,
                          env=dict(PATH="/usr/bin:/bin",HOME=str(home),LANG="C.UTF-8",
                                   RAYON_NUM_THREADS="2",RUST_LOG="warn"))

def prepare(project):
    root = Path("codanna-index",project).resolve()
    root.mkdir(parents=True,exist_ok=False)
    shutil.copytree(Path("roots",project),root / "files")
    run(project,["/codanna","init"]).check_returncode()
    settings = root / ".codanna/settings.toml"
    text = settings.read_text()
    for section in ["semantic_search","file_watch"]:
        text,n = re.subn(r"(?m)(^\["+section+r"\]\n(?:#.*\n)*enabled = )(true|false)",r"\1false",text)
        assert n==1
    settings.write_text(text)
    run(project,["/codanna","index","files","--threads","2","--no-progress"]).check_returncode()


def collect(dest):
    frozen=verify()
    with Path(dest).open('x') as f:
        for idx,task in enumerate(frozen['tasks']):
            if task['kind']=='unanchored': continue
            project=task['project']; path=task['file']
            args=['/codanna','mcp','find_symbol',task['query'],'--json']
            t=time.monotonic()
            r=run(project,args)
            elapsed=round((time.monotonic()-t)*1000,2)
            reply=json.loads(r.stdout)
            state = (r.returncode, reply.get("status"), reply.get("code"))
            if state == (1, "not_found", "NOT_FOUND") and reply.get("data") is None:
                rows = []
            elif state == (0, "success", "OK") and isinstance(reply.get("data"), list):
                rows = reply["data"]
            else:
                raise ValueError(f"Unscored Codanna response for task {idx}: {state}")
            if reply.get("meta", {}).get("query") != task["query"]:
                raise ValueError(f"Wrong Codanna query for task {idx}")
            candidates=[]
            for result in rows:
                s=result['symbol']
                if s['file_path']!='files/'+path:continue
                span=s['range']
                candidates.append([span['start_line']+1,span['end_line']+1])
            for cap in frozen['budgets']:
                ranges=[];cost=0;text='';read_calls=0
                if len(candidates)==1:
                    a,b=candidates[0]
                    lines=Path('roots',project,path).read_text().split('\n')
                    assert 1<=a<=b<=len(lines)
                    read_calls=1
                    packet=f'{path}:{a}-{b}\n'+'\n'.join(lines[a-1:b])
                    if tokens(packet)<=cap:
                        ranges=candidates;cost=tokens(packet);text=packet
                targets=task['targets']
                gold=set(range(targets[0][1],targets[0][2]+1)) if len(targets)==1 else set()
                observed=set(range(a,b+1)) if ranges else set()
                stats=dict(id=idx,cap=cap,project=project,kind=task['kind'],ranges=ranges,candidates=candidates,
                        calls=1,reader_calls=read_calls,total_matches=len(rows),packet_tokens=cost,packet_sha256=sha(text.encode()),
                        needed=len(gold),hits=len(gold&observed),returned=len(observed),complete=bool(gold) and gold<=observed,
                        exact=bool(gold) and ranges==[targets[0][1:]],ms=elapsed,
                        cli_json_tokens=tokens(r.stdout.rstrip('\n')),argv_tokens=tokens(compact(args)))
                print(compact(stats),file=f,flush=True)
                print(idx,cap,stats['exact'],stats['hits'],stats['needed'],candidates,flush=True)

if __name__=="__main__":
    for project in verify()["fingerprints"]:
        prepare(project)
    collect("codanna.jsonl")
