import json, time, statistics
from pathlib import Path
from anchors import anchor_terms, canonical, lexical_order, prefix, relocate
from driver import graph_input,validate
from score import render,Span,supplied
rows=[]
for revision,row,raw in graph_input():
    if revision!="graph-cls": continue
    ident,q,gold,source,ranks=validate(revision,row,raw)
    need=set().union(*(Span(g.get("path") or g["file"],g["start_line"],g["end_line"]).lines() for g in gold))-supplied(q,source)
    ranks=ranks[:64]
    pairs={}
    equal={}
    for cap in (2000,8000):
        stats=[]
        for _ in range(3):
            t=time.perf_counter_ns(); base,parents=prefix(source,ranks,cap); cap_actual=canonical(source,base); p=time.perf_counter_ns()-t
            t=time.perf_counter_ns(); strength=anchor_terms(q,source,ranks); prep=time.perf_counter_ns()-t
            t=time.perf_counter_ns(); order=lexical_order(ranks,strength); delta_order=time.perf_counter_ns()-t
            t=time.perf_counter_ns(); shifted,_=relocate(source,ranks,base,parents,strength,cap_actual); delta_anchor=time.perf_counter_ns()-t
            t=time.perf_counter_ns(); reordered,_=prefix(source,order,cap); comparison_ns=time.perf_counter_ns()-t
            assert canonical(source,shifted)<=cap_actual and canonical(source,reordered)<=cap
            stats.append(dict(prefix_ns=p,feature_ns=prep,sort_ns=delta_order,relocate_ns=delta_anchor,reranked_prefix_ns=comparison_ns))
        pairs[cap]={k:statistics.median(x[k] for x in stats) for k in stats[0]}
        equal_ranked,_=prefix(source,order,cap_actual)
        score=lambda s:len(set().union(*(p.lines() for p in s))&need)
        equal[cap]=dict(prefix_hits=score(base),lexical_hits=score(equal_ranked),prefix_tokens=cap_actual,lexical_tokens=canonical(source,equal_ranked))
    print(json.dumps(dict(id=ident,medians=pairs,equal_spend_sensitivity=equal),sort_keys=True),flush=True)
