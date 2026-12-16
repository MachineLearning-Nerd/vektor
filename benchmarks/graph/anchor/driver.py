"""Cohort driver: rank first (no labels), then calculate evidence deltas."""
from collections import Counter
import sys
from pathlib import Path
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from pathlib import Path
from statistics import mean,median
import hashlib,json,time
from anchors import anchor_terms,canonical,lexical_order,prefix,relocate
from capture import ARB,PINS,cohort,get,MODEL,snapshot,sha
import subprocess
from score import Span, pack, render, supplied
PINS.update({name:digest for digest,name in
             (line.split() for line in (HERE/'trace-archives.sha256').read_text().splitlines())})

def tasks(split):
    bundle=get('data/arb.tar.zst',ARB)
    records=subprocess.check_output(['tar','--zstd','-xOf',str(bundle),'./benchmark/v2_trace2code/samples.jsonl'])
    by_id={x['id']:x for x in map(json.loads,records.splitlines())}
    selected={'dev':['08d24e63e480c9447082ccfb'], 'heldout-go': ['035c3b77d35f10df09605eff','0765b7d2a08dd5736ac91857']}
    for id in selected[split]:
        row=by_id[id]
        yield row,json.dumps(row['query'],ensure_ascii=False,sort_keys=True)
def union(spans):
    return set().union(*(s.lines() for s in spans))
def graph_input():
    for row in cohort():
        k=row[0]
        for revision, folder in (("graph-cls",HERE.parent/"pooling/captures"),("graph-mean",HERE.parent/"captures")):
            yield revision,row,json.loads((folder/(k+".json")).read_text())
        if (HERE/"control-captures/preamble"/f"{k}.json").is_file():
            yield "preamble-cls-diagnostic",row,json.loads((HERE/"control-captures/preamble"/f"{k}.json").read_text())

def trace_input():
    for split in ("dev","heldout-go"):
        for task,q in tasks(split):
            k=task["id"]
            raw=json.loads((HERE/"control-captures/ranking"/f"{k}.json").read_text())
            assert raw["embedding_space"]=="bge-mean"
            row=k,task["repo"],task["base_commit"],q,task["gold_spans"]
            yield "ranktrace-mean-diagnostic",row,raw

def validate(revision,row,raw):
    key,repo,commit,q,gold=row
    assert (key,repo,commit,sha(q.encode()),MODEL)==tuple(raw[k] for k in
                         ("id","repo","base_commit","query_sha256","model"))
    files=snapshot(repo,commit)
    assert len(raw["eligible"])==len(set(raw["eligible"]))
    source={p:files[p].decode("utf-8",errors="replace").splitlines() for p in raw["eligible"]}
    if "hybrid" in raw:
        ranked=[Span(*s) for s in raw["hybrid"]]
    else:
        ranked=[Span(raw["eligible"][i],a,b) for i,a,b in raw["ranked_spans"]]
    for s in ranked:
        assert s.file in source and 1 <= s.start <= s.end <= len(source[s.file]),(revision,key)
    return key,q,gold,source,ranked

def measure(spans,source,need,shown,base_hits):
    lines=union(spans)
    novel=lines-shown
    hits=novel&need
    seen_files={p for p,n in novel if source[p][n-1].strip()}
    target_paths={p for p,n in need}
    file_hits=len(seen_files & target_paths)
    return dict(tokens=canonical(source,spans),novel=len(novel),hits=len(hits),
                recall=len(hits)/len(need), precision=len(hits)/len(novel) if novel else 0.0,
                file_hits=file_hits,file_recall=file_hits/len(target_paths),
                file_precision=file_hits/len(seen_files) if seen_files else 0.0,
                gained=len(hits-base_hits),evicted=len(base_hits-hits),
                packet_sha256=sha(render(source,spans).encode()))
def top20(ranked, target):
    return len(set(list(dict.fromkeys(x.file for x in ranked))[:20])&target)/len(target)
def run(revision,row,raw):
    ident,q,gold,source,full=validate(revision,row,raw)
    need0=union(Span(s.get("path") or s["file"],s["start_line"],s["end_line"]) for s in gold)
    # The score mask is never passed to the rankers.
    seen=supplied(q,source)
    need=need0-seen
    assert need and all(p in source and 1<=n<=len(source[p]) for p,n in need)
    target_paths={p for p,n in need}
    rows=[]
    for cap in [32,64]:
        ranked=full[:cap]
        started=time.perf_counter_ns()
        strength=anchor_terms(q,source,ranked)
        lex_ns=time.perf_counter_ns()-started
        for budget in [2000,8000]:
            start=time.perf_counter_ns()
            base, parents=prefix(source,ranked,budget)
            prefix_ns=time.perf_counter_ns()-start
            arg,_=pack(source,ranked,budget)
            tokens=arg["tokens"]
            assert arg["spans"]==base and canonical(source,base)==tokens
            start=time.perf_counter_ns()
            movable,counts=relocate(source,ranked,base,parents,strength,tokens)
            anchor_ns=time.perf_counter_ns()-start
            reranked=lexical_order(ranked,strength)
            lexed,_=pack(source,reranked,budget)
            buckets=Counter(parents)
            base_hit=union(base)&need
            a=measure(base,source,need,seen,base_hit)
            b=measure(movable,source,need,seen,base_hit)
            c=measure(lexed["spans"],source,need,seen,base_hit)
            assert a["tokens"]==tokens and b["tokens"]<=tokens<=budget and c["tokens"]<=budget
            assert [s.file for s in base]==[s.file for s in movable] and sum(counts.values())==len(base)
            rows.append(dict(id=ident,repo=row[1],revision=revision,limit=cap,budget=budget,
                annotated_needed=len(need),pool_hits=len(union(full)&need),
                cap_hits=len(union(ranked)&need),parent_oracle_hits=len(union(ranked[i] for i in buckets)&need),
                anchor=dict(**b,activation=dict(counts),file_at_20=top20(ranked,target_paths)),
                prefix=dict(**a,file_at_20=top20(ranked,target_paths)),
                lexical=dict(**c,file_at_20=top20(reranked,target_paths)),
                prefix_ns=prefix_ns, lexical_preprocessing_ns=lex_ns, anchor_ns=anchor_ns))
    return rows

if __name__=="__main__":
    import itertools
    for r,row,meta in itertools.chain(graph_input(),trace_input()):
        for ans in run(r,row,meta):
            print(json.dumps(ans,sort_keys=True),flush=True)
