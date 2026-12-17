"""Run pinned tools on immutable, package-only fixtures. No embedded solutions."""
from collections import Counter
from pathlib import Path
import json
import sqlite3
import subprocess
import time

from stage import digest,inventory
from discovery import Ref,distinct,words,tokens,physical_lines
from bench import compact,hash_file
import codanna_cli


def indexed(root,task):
    if inventory(root)!=task['inventory']:
        raise ValueError("source manifest changed")
    state=Path("state",task["id"],digest(str(root)))
    meta=json.loads((state/"vector_meta.json").read_text())
    if meta["model_name"]!="BAAI/bge-small-en-v1.5#onnx-cls-v1" or not meta["last_full_index_at"]:
        raise ValueError("unexpected model or incomplete index")
    with sqlite3.connect((state/"state.db").resolve().as_uri()+"?mode=ro",uri=True) as db:
        rows=db.execute("select rel_path,hash,status from file_hashes order by rel_path").fetchall()
    files=sorted(p.relative_to(root).as_posix() for p in root.rglob("*.py"))
    if not files or rows!=[(p,hash_file(root/p)[:16],"indexed") for p in files]:
        raise ValueError("index and reader universe differ")
    return {p:physical_lines((root/p).read_bytes().decode("utf8")) for p in files}


def checked(ctx):
    response,cost=ctx
    result=response["structuredContent"]
    if result["metadata"]["index_status"]!="full" or result["metadata"]["cache_hit"]:
        raise ValueError("unverified or cached response")
    return result,Counter(cost)


def span(r):
    a,b=map(int,r["lines"].split("-"))
    return Ref(r["file"],a,b)


def native(session,root,query,lib,cap):
    result,cost=checked(session.call("get_context_for_prompt",dict(
        path=str(root),query=query,bypass_cache=True,token_budget=cap,budget_mode="rendered")))
    refs=[]
    fields=[]
    for row in result["context"]:
        ref=span(row)
        expected=lib.block(ref).partition("\n")[2]
        actual=row["content"]
        if (actual!=expected and (actual.count("\n")!=expected.count("\n")
                                 or actual.strip(" \t")!=expected.strip(" \t"))):
            raise ValueError("native citation mismatch")
        fields.append(ref.address+"\n"+actual)
        refs.append(ref)
    packet="\n\n".join(fields)
    if tokens(packet)!=result["metadata"]["rendered_budget"]["total_tokens"] or tokens(packet)>cap:
        raise ValueError("native budget mismatch")
    return packet,refs,cost


def lane(session,root,query,lib,mode):
    result,cost=checked(session.call("search_code",dict(
        path=str(root),query=query,bypass_cache=True,mode=mode,top_k=64)))
    hits=[span(r) for r in result["results"]]
    for ref in hits:
        lib.block(ref)  # range and scope only; never replay a stored snippet
    return hits,cost


def shell_cost(args,r,t):
    return Counter(calls=1,request_tokens=tokens(compact(args)),reply_tokens=tokens(r.stdout.rstrip("\n")),
                   ms=round(1000*(time.monotonic()-t),2))


def grep(root,query):
    # Exact matching words, simple line count. No never-public task paths supplied.
    terms=distinct(words(query))[:64]
    if not terms:
        return [],Counter()
    args=["rg","--no-config","--no-ignore","--hidden","--sort","path","-i","-F","-w","-c"]
    for word in terms:
        args+=["-e",word]
    args+=["--","."]
    t=time.monotonic()
    r=subprocess.run(args,capture_output=True,cwd=root,text=True,timeout=15)
    if r.returncode not in (0,1) or r.stderr:
        raise ValueError("grep failed")
    counts={}
    for line in r.stdout.splitlines():
        path,n=line.rsplit(":",1)
        counts[path.removeprefix("./")]=int(n)
    return sorted(counts,key=lambda p:(-counts[p],p)),shell_cost(args,r,t)


def codanna(task,query):
    project=task['id']
    root=Path("codanna-index",project)
    if not root.exists():
        codanna_cli.prepare(project)
    if inventory(root/"files")!=task["inventory"]:
        raise ValueError("Codanna source mismatch")
    terms=" ".join(distinct(words(query))[:64])
    if not terms:
        return [],Counter()
    args=["/codanna","mcp","search_symbols","--args",compact(dict(query=terms,limit=64)),"--json"]
    t=time.monotonic()
    r=codanna_cli.run(project,args)
    result=json.loads(r.stdout)
    status=(r.returncode,result["status"],result["code"])
    if result.get("meta",{}).get("query")!=terms:
        raise ValueError("Codanna query mismatch")
    if status==(1,"not_found","NOT_FOUND") and result["data"] is None:
        return [],shell_cost(args,r,t)
    if status!=(0,"success","OK") or not isinstance(result["data"],list):
        raise ValueError("Codanna returned an error")
    paths=[x["symbol"]["file_path"] for x in result["data"]]
    if not all(p.startswith("files/") for p in paths):
        raise ValueError("Codanna path escaped package")
    return distinct(p[6:] for p in paths),shell_cost(args,r,t)
