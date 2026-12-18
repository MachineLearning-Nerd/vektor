#!/usr/bin/env python3
"""Score a frozen retrieval-only screen: no model, remote, writes to snapshots or test execution."""
import argparse, hashlib, io, json, re, subprocess, sys
from pathlib import Path, PurePosixPath
import tiktoken

CAP=2000
FROZEN_CANDIDATE='3ad81106b993807b1531ba57c0668c450850f728f5fff0d298b1e2acd5013662'
MODES=('pivot','lexical','example-only')
E=tiktoken.get_encoding("cl100k_base")
def tok(s):return len(E.encode(s,disallowed_special=()))
def sha(b):return hashlib.sha256(b).hexdigest()
def canonical(o):return json.dumps(o,ensure_ascii=False,separators=(',',':'))
def htext(s):return sha(s.encode())
def load(p):return json.loads(p.read_text())
def dump(p,d):p.write_text(json.dumps(d,ensure_ascii=False,indent=2)+'\n')
def git(repo,*args):return subprocess.check_output(['git','-C',str(repo),*args])
def physical(s,keepends=False):
    vals=io.StringIO(s,newline='').readlines()
    if keepends:return vals
    return [v[:-2] if v.endswith('\r\n') else (v[:-1] if v.endswith(('\r','\n')) else v) for v in vals]
def valid_path(p):
    return isinstance(p,str) and not p.startswith('/') and '..' not in PurePosixPath(p).parts and not any(ord(c)<32 for c in p)
def packet_text(b):
    return f"{b['path']}:{b['start']}-{b['end']}\n{b['text']}"
def wire(prefix,blocks):
    return '\n\n'.join(([prefix] if prefix else [])+[packet_text(b) for b in blocks])
def align(root,base,block):
    p=block['path']; beg=int(block['start']); end=int(block['end']); assert valid_path(p) and 0<beg<=end
    src=physical(git(root,'show',f'{base}:{p}').decode())[beg-1:end]; raw=physical(block['text'])
    assert len(src)==end-beg+1
    if not raw:return [],[],[]
    # No fuzzy anchoring or grader-gold matching. Accommodate only native renderer's
    # existing leading/trailing blank/indent trim, and count only unchanged lines.
    def eq(a,b,n):
        if len(raw)==1:return a.strip()==b.strip()
        if n==0:return a.lstrip()==b.lstrip()
        if n==len(raw)-1:return a.rstrip()==b.rstrip()
        return a==b
    poss=[i for i in range(len(src)-len(raw)+1) if all(not s.strip() for s in src[:i]+src[i+len(raw):]) and all(eq(a,b,n) for n,(a,b) in enumerate(zip(src[i:i+len(raw)],raw)))]
    if len(poss)!=1:return [],[],[]
    i=poss[0]
    exact=[beg+i+j for j,t in enumerate(raw) if src[i+j]==t]; near=[beg+i+j for j,t in enumerate(raw) if src[i+j]!=t]
    return exact,near,[beg+i+j for j in range(len(raw))]
def pack(blocks,prefix,cap=CAP):
    out=[]; dropped=0
    for ix,block in enumerate(blocks):
        b=dict(path=block['path'],start=int(block['start']),end=int(block['end']),text=block['text'])
        if tok(wire(prefix,out+[b]))<=cap:out.append(b);continue
        # Preserve original start. A partial native block is kept only when all original line
        # positions are accounted for (no reconstruction or source not present in the tool).
        lines=physical(b['text'],True)
        if len(lines)==b['end']-b['start']+1:
            for n in range(len(lines)-1,0,-1):
                trunc={**b,'end':b['start']+n-1,'text':''.join(lines[:n])}
                if tok(wire(prefix,out+[trunc]))<=cap:
                    out.append(trunc);break
        dropped=len(blocks)-ix;break
    rendered=wire(prefix,out)
    assert tok(rendered)<=cap
    return out,rendered,dropped
def score(root,base,blocks,prefix,gold):
    blocks,rendered,clip=pack(blocks,prefix); hits=set(); near_hits=set(); regions=[]; unaligned=0
    for b in blocks:
        exact,near,allpos=align(root,base,b)
        if b['text'].strip() and not allpos:unaligned+=1
        hits.update((b['path'],n) for n in exact); near_hits.update((b['path'],n) for n in near)
        regions.append(dict(path=b['path'],start=b['start'],end=b['end'],source_sha256=htext(b['text']),alignable=bool(allpos),boundary_trimmed=near))
    found=sorted(gold&hits); approx=sorted(gold&near_hits)
    return dict(tokens=tok(rendered),render_sha256=htext(rendered),support=regions,unaligned_blocks=unaligned,clipped_or_omitted_tail_blocks=clip,hit_count=len(found),complete=len(found)==len(gold),any=bool(found),hits=found,trimmed_gold_only=approx)
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--panel',type=Path,required=True);p.add_argument('--snapshots',type=Path,required=True);p.add_argument('--candidate',type=Path,required=True);p.add_argument('--native',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--local-only',action='store_true');a=p.parse_args()
    if not __debug__:raise SystemExit('Python -O disables grading checks; rerun without it')
    if sha(a.candidate.read_bytes())!=FROZEN_CANDIDATE:raise SystemExit('Candidate is not the frozen version')
    qs=load(a.panel/'queries.json'); anchors={x['id']:x for x in load(a.panel/'anchors.json')}; rows=[]
    assert htext((a.panel/'queries.json').read_text())=='7573b3d9a918ace77b8d0c2d15f9d3fa6703a2148f1e5a6535038970d31e3896'
    assert htext((a.panel/'anchors.json').read_text())=='1705fa47ccd4b4860b56cfeaee75c6acd72ec532809148cd52ef57cc39a6fc0b'
    for q in qs:
        case=q['id'];root=(a.snapshots/case).resolve();base=q['base'];assert git(root,'rev-parse','HEAD').decode().strip()==base;assert git(root,'rev-parse','HEAD^{tree}').decode().strip()==q['tree']
        if git(root,'status','--porcelain','--untracked-files=no').strip():raise ValueError('dirty snapshot '+case)
        gold={(path,line) for path,ls in anchors[case]['gold'].items() for line in ls}
        row=dict(id=case,gold=len(gold),neutral_query_tokens=tok(canonical({'query':q['query']})),arms={}); stock=None
        if not a.local_only:
            native=load(a.native/(case+'.json'));assert native['id']==case and native['status']=='ok' and native['base']==base and native['tree']==q['tree']
            stock=native['blocks'];row['stock_native_tokens']=native['tokens'];row['stock_wire_counts']={k:v for k,v in native.items() if ('token' in k or 'wire' in k) and isinstance(v,(int,float))};row['arms']['stock']=score(root,base,stock,'',gold)
        for mode in MODES:
            cmd=[sys.executable,str(a.candidate),'--repo',str(root),'--query',q['query'],'--expected-head',base,'--mode',mode,'--token-budget','2000']
            raw=subprocess.check_output(cmd,timeout=120);packet=json.loads(raw);blocks=packet['blocks'];miss=packet['fallback']
            if not isinstance(miss,bool) or bool(blocks)==miss: raise ValueError('invalid packet '+case)
            status=packet['status']
            primary=score(root,base,blocks,'',gold); att=raw.decode() if miss else ''
            charged=score(root,base,stock,att,gold) if miss and stock is not None else (primary if not miss else None)
            row['arms'][mode]=dict(status=status,fallback=miss,raw_output_tokens=tok(raw.decode()),attempt_receipt_tokens=tok(att),direct=primary,served=charged)
        # Matched policy control: on the exact same trigger, show the supporting example
        # instead of the verified implementation. On a miss, charge exactly the same
        # failed receipt and stock fallback as the pivot. Standalone example-only stays.
        pivot=row['arms']['pivot']; example=row['arms']['example-only']
        if not pivot['fallback'] and example['fallback']:raise AssertionError('example ablation unavailable')
        row['arms']['matched-no-follow']=dict(pivot if pivot['fallback'] else example)
        rows.append(row)
    result=dict(schema=1,cap=CAP,ranker_sha256=sha(a.candidate.read_bytes()),tokenizer='cl100k_base',manifest_sha256=sha((a.panel/'queries.json').read_bytes()),anchors_sha256=sha((a.panel/'anchors.json').read_bytes()),native_measured=not a.local_only,rows=rows)
    if result['ranker_sha256']!=FROZEN_CANDIDATE:raise SystemExit('Candidate changed during evaluation')
    dump(a.output,result)
    from collections import Counter
    for mode in MODES:
        arms=[r['arms'][mode] for r in rows]; direct=[x['direct'] for x in arms];served=[x['served'] for x in arms if x['served']];print(mode,'direct',sum(x['hit_count'] for x in direct),'served',sum(x['hit_count'] for x in served),'statuses',dict(Counter(x['status'] for x in arms)))
if __name__=='__main__':main()
