import json,math,statistics,sys,hashlib
from pathlib import Path
root=Path(sys.argv[1]) if len(sys.argv)>1 else Path('.');rows=[json.loads(l)for l in(root/'events.jsonl').read_text().splitlines()];first=[r for r in rows if r['rep']==0];assert len(first)==60 and len(rows)==300,(len(first),len(rows));out={'manifest_sha256':hashlib.sha256(Path(__file__).with_name('frozen.json').read_bytes()).hexdigest(),'arms':{},'delta':{},'gate':{}}
def mean(x):return sum(x)/len(x) if x else None
def p95(x):return sorted(x)[math.ceil(.95*len(x))-1]
def round6(x):
    if isinstance(x,float):return round(x,6)
    if isinstance(x,dict):return {k:round6(v)for k,v in x.items()}
    if isinstance(x,(list,tuple)):return [round6(v)for v in x]
    return x
seq=[]
for a in 'ab':
    q=[r for r in rows if r['arm']==a];ini=[r for r in q if r['rep']==0];idx=[json.loads((root/'runs'/k/a/'index.json').read_text())for k in 'VGR'];arm={'index':idx,'budgets':{},'violations':dict(source=sum(len(r['bad'])for r in ini),boundary_trim=sum(len(r['edges'])for r in ini),scope=sum(r['scope']for r in ini),token_overrun=sum(r['over']for r in ini),token_count_mismatch=sum(r['rendered']!=r['reported']for r in ini)),'stability':{}}
    for b in (2000,8000):
        qb=[r for r in ini if r['budget']==b];bd={}
        for kind in ('p','o'):
            sub={};allrows=[r for r in qb if r['id'][1]==kind]
            for k in 'VGR':
                by=[r for r in allrows if r['repo']==k]
                sub[k]={'recall':mean([r['hit']/r['gold']for r in by]),'precision':mean([r['hit']/r['lines'] if r['lines'] else 0 for r in by]),'hits':sum(r['hit']for r in by),'gold':sum(r['gold']for r in by),'emitted':sum(r['lines']for r in by)}
            bd[kind]={'by_repo':sub,'macro_recall':mean([r['recall']for r in sub.values()]),'macro_precision':mean([r['precision']for r in sub.values()])}
        bd['neg_nonempty']=[r['id']for r in qb if r['id'][1]=='n'and r['lines']]
        for kind,sel in [('warm_bypass',lambda r:r['bypass']),('warm_cache',lambda r:r['rep']>0 and not r['bypass'])]:
            groups={r['id']:[] for r in qb};hits=0;total=0
            for r in q:
                if r['budget']==b and sel(r):groups[r['id']].append(r['ms']);hits+=r['cache_hit'];total+=1
            times=[statistics.median(v)for v in groups.values()]
            bd[kind]={'p95_ms':p95(times),'median_ms':statistics.median(times),'cache_hits':hits,'timings':total}
        arm['budgets'][b]=bd
    arm['stability']={k:v for (k,v) in [(str(r['id'])+'/'+str(r['budget']),len({x['sha']for x in q if x['id']==r['id']and x['budget']==r['budget']}))for r in ini] if v>1};out['arms'][a]=arm
    seq.extend([{k:r[k] for k in ['arm','repo','id','budget','gold','hit','lines','rendered','bad','edges','over','scope','sha']}for r in ini])
for b in (2000,8000):
    ab=[out['arms'][a]['budgets'][b]for a in 'ab'];d={}
    for kind in 'po':
        one,two=[r[kind]for r in ab]
        d[kind]={f'macro_{m}_pp':100*(two[f'macro_{m}']-one[f'macro_{m}'])for m in ['recall','precision']};d[kind]['repo_recall_delta_pp']={k:100*(two['by_repo'][k]['recall']-one['by_repo'][k]['recall'])for k in 'VGR'}
    d['new_noanswer_nonempty']=sorted(set(ab[1]['neg_nonempty'])-set(ab[0]['neg_nonempty']))
    d['warm_bypass_p95_pct']=100*(ab[1]['warm_bypass']['p95_ms']/ab[0]['warm_bypass']['p95_ms']-1)
    d['warm_cache_p95_pct']=100*(ab[1]['warm_cache']['p95_ms']/ab[0]['warm_cache']['p95_ms']-1)
    out['delta'][b]=d
for m in ['chunks','embeddings','disk_bytes','cold_s']:
    vs=[sum(r[m] for r in out['arms'][a]['index']) for a in 'ab'];out['delta'][m]={'values':vs,'pct':100*(vs[1]/vs[0]-1)}
out['gate']={'targeted_all_three_both':all(all(x>0 for x in out['delta'][b]['p']['repo_recall_delta_pp'].values())for b in [2000,8000]),'ordinary_noreg_gt2pp':all(out['delta'][b]['o'][m]>=-2 for b in [2000,8000]for m in ['macro_recall_pp','macro_precision_pp']),'no_new_negatives':all(not out['delta'][b]['new_noanswer_nonempty']for b in [2000,8000]),'valid_ranges_token_scope':not any(out['arms'][a]['violations'][m]for a in 'ab'for m in ['source','scope','token_overrun','token_count_mismatch']),'strict_full_line_fidelity':not any(out['arms'][a]['violations']['boundary_trim'] for a in 'ab'),'size_threshold':max(out['delta']['chunks']['pct'],out['delta']['disk_bytes']['pct'])<=10,'timing_threshold_observed':max(out['delta']['cold_s']['pct'],*(out['delta'][b][m]for m in ['warm_bypass_p95_pct','warm_cache_p95_pct']for b in [2000,8000]))<=20}
(root/'summary.json').write_text(json.dumps(round6(out),indent=2)+'\n');(root/'cases-result.json').write_text(json.dumps(seq,indent=2)+'\n')
print(json.dumps(round6({k:out[k]for k in ['delta','gate']}),indent=2))
