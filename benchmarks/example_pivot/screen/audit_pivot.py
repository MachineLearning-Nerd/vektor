#!/usr/bin/env python3
"""Posthoc mechanism audit; read-only. No gold, code snippets, or model calls."""
import argparse,hashlib,importlib.util,json
from pathlib import Path

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--candidate',type=Path,required=True)
    p.add_argument('--panel',type=Path,required=True)
    p.add_argument('--snapshots',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    code=a.candidate.read_bytes()
    spec=importlib.util.spec_from_file_location('pivot_candidate',a.candidate)
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
    qs=json.loads((a.panel/'queries.json').read_text()); out=[]
    for q in qs:
        st=mod.Store((a.snapshots/q['id']).resolve(),q['base'])
        rr=mod.rank(mod.examples(st),q['query'],st,lexical=False)
        per=[]
        for row in rr:
            names=set(mod.calls(st,row)); solved=set()
            for name in names:
                result=mod.resolve(st,name)
                if result:solved.add(result[0])
            per.append(dict(path=row[0],line=row[1],candidate_calls=len(names),resolved_spans=[list(x) for x in sorted(solved)]))
        out.append(dict(id=q['id'],top_examples=per))
    a.output.write_text(json.dumps(dict(candidate_sha256=hashlib.sha256(code).hexdigest(),rows=out),indent=2)+'\n')
if __name__=='__main__':main()
