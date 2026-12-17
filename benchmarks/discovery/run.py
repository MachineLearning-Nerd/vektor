"""Blind capture. No patch or changed-line label is loaded in this process."""
from collections import Counter
import json
import os
from pathlib import Path
import sys
import time
from adapters import codanna, grep, indexed, lane, native
from bench import Session, compact, hash_file
from discovery import (Library, bm25, choose, deliver, distinct, fuse, tokens,
                       verify, words)
from stage import digest, inventory, select

ARMS=("stock","grep","codanna","bm25","dense","hybrid","fusion","regions","slack")
BUDGETS=(2000,8000)


def frozen():
    for line in Path("freeze.sha256").read_text().splitlines():
        checksum,path=line.split()
        if hash_file(path)!=checksum:
            raise ValueError("manifest mismatch: "+path)
    return hash_file("freeze.sha256")


def timed(fn,*args):
    start=time.monotonic()
    out=fn(*args)
    return out,1000*(time.monotonic()-start)


def read(session,root,lib,ref,expected,cost):
    if verify(root,lib,ref)!=expected:
        raise ValueError("reader lost source identity")
    if not ref.name:
        cost["range_reads"]+=1
        return True
    # Real #27 resolver, never supply a reference name from evaluation labels.
    answer,usage=session.call("resolve_python_symbol",dict(
        path=str(root),file=ref.file,symbol=ref.name,token_budget=tokens(expected)))
    cost.update(usage)
    result=answer["structuredContent"]
    if result["status"] in ("ambiguous","not_found","over_budget"):
        if result["context"]:
            raise ValueError("resolver returned evidence while abstaining")
        cost[result["status"]]+=1
        return False
    if result["status"]!="resolved" or len(result["context"])!=1:
        raise ValueError("unexpected resolver status")
    row=result["context"][0]
    if (f"{row['file']}:{row['lines']}\n{row['content']}"!=expected or
            result["metadata"]["total_tokens"]!=tokens(expected)):
        raise ValueError("resolver citation mismatch")
    cost["symbols"]+=1
    return True


def result(arm,cap,top,menu,text,refs,cost,ms):
    rendered=tokens(menu)+tokens(text)
    if rendered>cap:
        raise ValueError("cumulative visible budget exceeded")
    return dict(arm=arm,cap=cap,files=top[:20],menu_tokens=tokens(menu),
                visible=rendered,menu_sha=digest(menu),source_sha=digest(text),
                refs=[[r.file,r.start,r.end] for r in refs],
                cost=dict(cost),modeled_ms=round(ms,2))


def measure(task,query,session):
    root=Path("roots",task["id"]).resolve()
    source=indexed(root,task)
    lib,setup_ms=timed(Library,source)
    regions,rank_ms=timed(bm25,lib.regions,query)
    lex,lex_ms=timed(lib.rank_files,query)
    local=distinct(r.file for r in regions)
    (matches,rg),rg_ms=timed(grep,root,query)
    (symbols,cli),_=timed(codanna,task,query)
    (baseline,h),hybrid_ms=timed(lane,session,root,query,lib,"hybrid")
    (semantic,d),dense_ms=timed(lane,session,root,query,lib,"semantic")
    hybrid=distinct(r.file for r in baseline)
    dense=distinct(r.file for r in semantic)
    fused,fuse_ms=timed(fuse,lex,dense)
    channels={
        "grep": (matches,rg,rg_ms),
        "codanna": (symbols,cli,cli["ms"]),
        "bm25": (lex,Counter(),lex_ms),
        "dense": (dense,d,dense_ms),
        "hybrid": (hybrid,h,hybrid_ms),
        "fusion": (fused,h+d,hybrid_ms+dense_ms+lex_ms+fuse_ms),
        "regions": (local,Counter(),0),
    }
    for cap in BUDGETS:
        (packet,refs,n),stock_ms=timed(native,session,root,query,lib,cap)
        ranked=distinct(r.file for r in refs)
        yield result("stock",cap,ranked,"",packet,refs,n,stock_ms)
        direct=next((r for r in baseline if tokens(lib.block(r))<=cap),None)
        for arm,(files,usage,discovery_ms) in channels.items():
            if set(files)-source.keys():
                raise ValueError("foreign path in candidate lane")
            cost=usage.copy()
            start=time.monotonic()
            protected=direct if arm in ("hybrid","fusion") else None
            menu,choices=choose(lib,query,files,protected,cap,regions)
            def reader(ref,block):
                return read(session,root,lib,ref,block,cost)
            text,selected=deliver(lib,menu,choices,cap,reader)
            if protected and (not selected or selected[0]!=protected):
                raise ValueError("direct hybrid evidence displaced")
            elapsed=setup_ms+rank_ms+discovery_ms+1000*(time.monotonic()-start)
            yield result(arm,cap,files,menu,text,selected,cost,elapsed)

        # Material alternative: never replace any native evidence. Only append
        # an exact, explicitly mentioned declaration when there is room.
        start=time.monotonic()
        cost=n.copy()
        remaining=cap-tokens(packet)
        menu=""
        extra=""
        chosen=[]
        mentioned=set(words(query))
        for ref in regions:
            if ((len(ranked)>=10 and ref.file not in ranked)
                    or not ref.name or ref.name.split(".")[-1].lower() not in mentioned
                    or any(x.file==ref.file and x.start<=ref.end and x.end>=ref.start for x in refs)):
                continue
            header=ref.address+" "+ref.name
            block=lib.block(ref)
            if tokens(header)+tokens(block)>remaining:
                continue
            menu=header
            if read(session,root,lib,ref,block,cost):
                extra=block
                chosen=[ref]
            break
        elapsed=stock_ms+setup_ms+rank_ms+1000*(time.monotonic()-start)
        # Two response boundaries: stock packet and optional exact appendix.
        out=result("slack",cap,distinct([*ranked,*[r.file for r in chosen]]),
                   menu,packet,refs+chosen,cost,elapsed)
        out["visible"]+=tokens(extra)
        out["extra_sha"]=digest(extra)
        if out["visible"]>cap:
            raise ValueError("additive budget exceeded")
        yield out
    if inventory(root)!=task["inventory"]:
        raise ValueError("source changed across arms")


def run(args):
    manifest=frozen()
    binary=hash_file(os.environ["STOCK"])
    tasks=json.loads(Path("cases.json").read_text())
    queries=select()
    for task,row in zip(tasks,queries,strict=True):
        if not {k:v for k,v in row.items() if k!="query"}.items()<=task.items():
            raise ValueError("selection drift")
        t=task["id"]
        if args and t not in args:
            continue
        dest=Path("runs",t+".json")
        dest.parent.mkdir(exist_ok=True)
        print("start",t,flush=True)
        if dest.exists():
            raise FileExistsError(dest)
        with Session(os.environ["STOCK"],t) as session:
            results=list(measure(task,row["query"],session))
        if len(results)!=len(ARMS)*len(BUDGETS) or frozen()!=manifest:
            raise ValueError("incomplete or modified trial")
        with dest.open("x") as f:
            print(compact(dict(id=t,freeze=manifest,binary=binary,results=results)),file=f)
        print("saved",t,hash_file(dest),flush=True)


if __name__=="__main__":
    run(sys.argv[1:])
