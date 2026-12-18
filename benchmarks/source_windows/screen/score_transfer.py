"""Verify real receipts against immutable git bytes, score source evidence, write source-free metrics."""
import argparse,hashlib,importlib.util,json,subprocess,sys
from collections import Counter
from pathlib import Path
from prepare import QUERIES_SHA
FROZEN_SHA='6aa11e19892ede5294f8ea8571336b4c9e051e3e2de02026c23801c53674c4b1'
GOLD_SHA='754eed8b69f257a18c29b55b7a1b965d0e3d04dbee3f78b9fad4143847c9f542'
def sha(s):return hashlib.sha256(s).hexdigest()
def load(path,digest=None):
    b=path.read_bytes()
    if digest and sha(b)!=digest:raise ValueError('unexpected hash for '+str(path))
    return json.loads(b)
def lib(path):
    s=importlib.util.spec_from_file_location('candidate',path);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m
def validate_native(n,q):
    for key in ('id','base','tree'):
        if n.get(key)!=q[key]:raise ValueError('native receipt mismatch: '+key)
    if n.get('status')!='ok' or n.get('query_sha256')!=sha(q['query'].encode()):raise ValueError('failed or wrong query')
    if not isinstance(n.get('trace'),list) or not isinstance(n.get('indexed_paths'),list):raise ValueError('missing native trace or policy allowlist')
def hitset(x):return set((p,int(n)) for p,n in x['hits'])
def summarize(rows):
    arms={}
    for name in rows[0]['arms']:
        per={};gained_total=lost_total=0;complete=any_hit=tokens=lines=0;win=tie=lose=0;new_full=[];lost_full=[]
        for row in rows:
            stock=row['arms']['stock'];act=row['arms'][name];g=hitset(act)-hitset(stock);l=hitset(stock)-hitset(act)
            gained_total+=len(g);lost_total+=len(l);complete+=act['complete'];any_hit+=act['any'];tokens+=act['tokens'];lines+=act['hit_count']
            v=per.setdefault(row['project'],dict(lines=0,stock=0,gain=0,loss=0,complete=0,stock_complete=0));v['lines']+=act['hit_count'];v['stock']+=stock['hit_count'];v['gain']+=len(g);v['loss']+=len(l);v['complete']+=act['complete'];v['stock_complete']+=stock['complete']
            if len(g)>len(l):win+=1
            elif len(g)<len(l):lose+=1
            else:tie+=1
            if stock['complete'] and not act['complete']:lost_full.append(row['id'])
            if act['complete'] and not stock['complete']:new_full.append(row['id'])
        positive_projects=[p for p,x in per.items() if x['lines']>x['stock']]
        arms[name]=dict(lines=lines,any_cases=any_hit,complete=complete,tokens=tokens,new_lines=gained_total,lost_lines=lost_total,wl=[win,tie,lose],new_full=new_full,lost_full=lost_full,net_positive_projects=positive_projects,passes=len(positive_projects)>=2 and not lost_full,by_project=per)
    return arms
def main():
    if not __debug__:raise ValueError('Python -O not supported by inherited scorer')
    p=argparse.ArgumentParser();p.add_argument('--screen',type=Path,default=Path(__file__).parent);p.add_argument('--candidate',type=Path,required=True);p.add_argument('--ref55',type=Path,required=True);p.add_argument('--snapshots',type=Path,required=True);p.add_argument('--native',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    if sha(a.candidate.read_bytes())!=FROZEN_SHA:raise ValueError('unfrozen candidate')
    qs=load(a.screen/'queries.json',QUERIES_SHA);gs=load(a.screen/'anchors.json',GOLD_SHA)
    assert [x['id'] for x in qs]==[x['id'] for x in gs]
    candidate=lib(a.candidate);h,sc=candidate.helpers(a.ref55);rows=[]
    for q,g in zip(qs,gs):
        root=a.snapshots/q['id'];n_path=a.native/(q['id']+'.json');n=load(n_path);validate_native(n,q)
        out=json.loads(subprocess.check_output([sys.executable,'-B',str(a.candidate),'--ref55',str(a.ref55),'--repo',str(root),'--expected-head',q['base'],'--query',q['query'],'--stock',str(n_path)],timeout=300))
        arms=out['arms'];metrics=out['metrics'];expected={'stock','direct','mixed','scoped_postfilter','common_bm25','common_stock'}
        if set(arms)!=expected or not metrics['native_manifest_used']:raise ValueError('missing control or policy manifest')
        gold={(p,i) for p,li in g['gold'].items() for i in li}
        if not gold:raise ValueError('empty grader')
        if n.get('scoped') is None or n.get('scope')!=q['scope']:raise ValueError('scope mismatched')
        if n.get('trace_same_as_plain') is not True or n.get('index_summary',{}).get('failed')!=0:raise ValueError('failed index or unequal native trace control')
        arms['native_scope']=n['scoped']['blocks']
        scored={}
        for name,bs in arms.items():
            for b in bs:
                if b['path'] not in set(n['indexed_paths']):raise ValueError('native visibility mismatch')
                if not sc.align(root,q['base'],b)[2]:raise ValueError('invalid full citation '+name)
            x=sc.score(root,q['base'],bs,'',gold)
            if x['tokens']>2000 or x['unaligned_blocks'] or x['clipped_or_omitted_tail_blocks']:raise ValueError('render/scorer mismatch '+q['id']+' '+name)
            if name in metrics['tokens'] and x['tokens']!=metrics['tokens'][name]:raise ValueError('candidate token mismatch')
            if name=='stock' and x['tokens']!=n['tokens']:raise ValueError('native token mismatch')
            if name=='native_scope' and x['tokens']!=n['scoped']['tokens']:raise ValueError('native scoped token mismatch')
            if name in ('stock','native_scope'):
                raw=n if name=='stock' else n['scoped']
                if raw.get('source_mismatch')!=[] or raw.get('packet_sha256')!=x['render_sha256']:raise ValueError('native packet fidelity mismatch '+q['id']+' '+name)
            scored[name]=x
        store=h.Store(root,q['base']); fs,ranks,_=candidate.source_windows(store,q['query'],h,sc,set(n['indexed_paths']))
        pos={(path,line) for path,line in gold if any(p==path and lo<=line<=hi for _,p,lo,hi in ranks)}
        reachable=sum(path in fs for path,line in gold)
        common,_=candidate.common_orders(ranks,n['trace'],fs)
        def covered(ranking):
            return {(path,line) for path,line in gold if any(p==path and lo<=line<=hi for _,p,lo,hi in ranking)}
        first_ranks=[]
        for path,line in sorted(gold):
            first=next((i for i,(_,p,lo,hi) in enumerate(ranks,1) if p==path and lo<=line<=hi),None)
            first_ranks.append([path,line,first])
        stage=dict(native_manifest=sum(path in set(n['indexed_paths']) for path,line in gold),eligible_source=reachable,any_positive_window=len(pos),common_positive_window=len(covered(common)),first_positive_gold_ranks=first_ranks)
        rows.append(dict(gold_stage=stage,id=q['id'],project=q['project'],base=q['base'],tree=q['tree'],query_sha256=n['query_sha256'],gold_count=len(gold),metrics=metrics,arms=scored,query_tokens=sc.tok(sc.canonical({'query':q['query']}))))
    obj=dict(version=1,candidate_sha256=FROZEN_SHA,query_manifest_sha256=QUERIES_SHA,anchors_sha256=GOLD_SHA,cell='fresh-repo transfer',tokenizer='cl100k_base',cap=2000,rows=rows,summary=summarize(rows))
    a.output.write_text(json.dumps(obj,ensure_ascii=False,sort_keys=True,indent=2)+'\n')
if __name__=='__main__':main()
