from pathlib import Path
import hashlib,json,statistics,sys
from capture import HERE,T
from delta import dumps,pack,unpack
from ablate import exact,restore
rows=[];blocked=0
for p in sorted((HERE/'outputs').glob('*.packets')):
 raw=json.loads(p.read_text());r=json.loads(p.with_suffix('.json').read_text());prev=raw['first'];nxt=raw['second'];cand=raw['candidate'];snap=r['snapshot'];w=exact(prev,nxt,snap,T)
 for arm in [cand,w]:assert restore(prev,arm,snap)==nxt
 assert unpack(prev,cand,snap,snap)==nxt
 # Negative controls pick each real returned pair and remove the retention/snapshot precondition.
 assert pack(prev,nxt,snap,'f'*64,T)==nxt
 # Same content, disjoint file names: sharing code outside the owned path is never eligible.
 from copy import deepcopy
 other=deepcopy(prev)
 for c in other['context']:c['file']='unrelated/'+c['file']
 assert pack(other,nxt,snap,snap,T)==nxt
 blocked+=2
 wc=T(dumps(w)); r.update(whole_second=wc,whole_saved=r['second']-wc,whole_payload=r['full_payload']-r['second']+wc,
   previous_digest=hashlib.sha256(dumps(prev).encode()).hexdigest(),full_second_digest=hashlib.sha256(dumps(nxt).encode()).hexdigest(),
   candidate_digest=hashlib.sha256(dumps(cand).encode()).hexdigest(),whole_digest=hashlib.sha256(dumps(w).encode()).hexdigest())
 rows.append(r)
agg=[]
for cap in [2000,8000]:
 g=[r for r in rows if r['budget']==cap]
 if not g:continue
 x={k:sum(i[k] for i in g) for k in ('full_payload','delta_payload','whole_payload','second','candidate_second','whole_second','saved','whole_saved','reused_spans')}
 x.update(cap=cap,n=len(g),gain_rows=sum(i['saved']>0 for i in g),partial_over_whole_rows=sum(i['saved']>i['whole_saved'] for i in g),partial_ties=sum(i['saved']==i['whole_saved'] for i in g),partial_loss_rows=sum(i['saved']<i['whole_saved'] for i in g),saved_pct=round(100*x['saved']/x['full_payload'],2),second_saved_pct=round(100*x['saved']/x['second'],2),whole_saved_pct=round(100*x['whole_saved']/x['full_payload'],2))
 agg.append(x)
report=dict(rows=rows,aggregate=agg,native_pairs=len(rows),negative_controls=blocked,calibration_only=True)
if __name__=='__main__':
 (HERE/'measurement.json').write_text(json.dumps(report,sort_keys=True,indent=2,allow_nan=False)+'\n')
 print(json.dumps(agg,indent=2),flush=True);print('negative',blocked)

