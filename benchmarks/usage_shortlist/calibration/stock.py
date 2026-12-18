import collections,hashlib,json,os,re,select,subprocess,time
from pathlib import Path
from replay import qmap,here,files,meter,j,save
exe=os.environ['SHORTLIST_STOCK']
def invoke(p,method,params,ID=0):
 q={'jsonrpc':'2.0','method':method,'params':params}
 if ID:q['id']=ID
 p.stdin.write(json.dumps(q)+'\n');p.stdin.flush()
 if not ID:return
 while select.select([p.stdout],[],[],180)[0]:
  s=p.stdout.readline()
  if not s:raise RuntimeError('ended')
  r=json.loads(s)
  if r.get('id')==ID:
   assert 'error' not in r,r
   return r['result']
 raise TimeoutError('timeout')
def get(c,p,idx,cap):
 root,paths=files(c);res=invoke(p,'tools/call',{'name':'get_context_for_prompt','arguments':{'path':str(root),'query':c['prompt'],'budget_mode':'rendered','token_budget':cap}},idx)
 assert not res.get('isError'),str(res)[:400]
 m=res['structuredContent']['metadata'];ctx=res['structuredContent']['context'];ranges=collections.defaultdict(set);blocks=[];seen=[];degraded=0
 for ch in ctx:
  f,cited,text=ch['file'],ch['lines'],ch['content']; assert f in paths and cited is not None,(f,cited)
  l,h=map(int,cited.split('-')); blocks.append(f'{f}:{l}-{h}\n{text}');src=(root/f).read_text().splitlines();expected=src[l-1:h];got=text.split('\n')
  if len(expected)!=len(got): raise ValueError(('span',f,l,h))
  for n,(x,y) in enumerate(zip(got,expected),l):
   if x==y: ranges[f].add(n);seen.append((f,n,x))
   elif x.strip(' \t')==y.strip(' \t'):degraded+=1
   else: raise ValueError(('mismatched source line',f,n))
 packet='\n\n'.join(blocks);t=meter(packet)
 assert m['index_status']=='full' and t==m['rendered_budget']['total_tokens'] and t<=cap,(m,t)
 hit0=sorted(set(c['gold'])&ranges[c['path']]);body=None
 # Secondary deterministic same-turn protocol: one visible actual named line, no oracle.
 if cap==400 and c['identifier']:
  pattern=re.compile(r'(?<!\w)'+re.escape(c['identifier'])+r'(?!\w)')
  anchor=next(((f,n)for f,n,x in seen if pattern.search(x)),None)
  if anchor:
   f,n=anchor;ls=(root/f).read_text().splitlines(keepends=True);lo=max(1,n-16);hi=min(len(ls),n+16)
   body=dict(status='ok',path=f,start=lo,end=hi,source=''.join(ls[lo-1:hi]));ranges[f].update(range(lo,hi+1))
 bt=meter(j(body)+'\n') if body else 0
 assert t+bt<=2000,(t,bt)
 hit=sorted(set(c['gold'])&ranges[c['path']])
 return dict(id=c['id'],cap=cap,tokenizer='cl100k_base',status=m['index_status'],reported=m['rendered_budget']['total_tokens'],mt=t,bt=bt,total=t+bt,verbatim_gold_first=hit0,verbatim_gold=hit,full=bool(c['gold'] and hit==c['gold']),nonempty=bool(ctx),boundary_whitespace_only_lines_not_credited=degraded,packet_sha256=hashlib.sha256(packet.encode()).hexdigest(),native_ranges=[(x['file'],x['lines'])for x in ctx],followup=({k:v for k,v in body.items() if k!='source'} if body else None))
def run():
 rows=[]
 with open(here/'stock.stderr','w') as err:
  p=subprocess.Popen([exe,'serve','--transport','stdio'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=err,text=True)
  try:
   invoke(p,'initialize',{'protocolVersion':'2024-11-05','capabilities':{},'clientInfo':{'name':'usage-calibration','version':'1'}},1);invoke(p,'notifications/initialized',{})
   for ix,c in enumerate(qmap.values()):
    for i,cap in enumerate((2000,400)):
     row=get(c,p,10+2*ix+i,cap);rows.append(row); print(row['id'],cap,row['mt'],row['bt'],len(row['verbatim_gold']),row['full'],flush=True)
  finally:
   p.stdin.close();p.wait(20)
 save('stock.json',rows)
if __name__=='__main__': run()
