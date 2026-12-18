"""Run on a frozen checkout and explicit Vektor binary + BGE; never executes corpus code."""
from pathlib import Path
import contextlib,hashlib,json,os,shutil,signal,subprocess,sys,time
from delta import pack,unpack,dumps
HERE=Path(__file__).resolve().parent
WORK=Path(os.environ.get('VEKTOR_LAB_WORK',str(HERE)))
if os.environ.get('VEKTOR_LAB_DEPS') is not None:sys.path.insert(0,os.environ['VEKTOR_LAB_DEPS'])
else:sys.path.insert(0,str(WORK/'pooling/deps'))
import tiktoken
os.environ.setdefault('TIKTOKEN_CACHE_DIR',str(WORK/'pooling/tokens'))
enc=tiktoken.get_encoding('cl100k_base');T=lambda s:len(enc.encode_ordinary(s))
def digest(path):return hashlib.file_digest(path.open('rb'),'sha256').hexdigest()
def stamp(tree):
 h=hashlib.sha256()
 for f in sorted(tree.rglob('*')):
  if f.is_symlink():raise ValueError('symlink excluded from benchmark')
  if f.is_file():
   name=f.relative_to(tree).as_posix().encode(); h.update(len(name).to_bytes(4,'big'));h.update(name);h.update(bytes.fromhex(digest(f)))
 return h.hexdigest()
def env():
 b=Path(os.environ.get('VEKTOR_LAB_MODELS',str(WORK/'pooling/models')))
 assert digest(b/'BAAI--bge-small-en-v1.5/onnx/model.onnx')=='828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35'
 assert digest(b/'BAAI--bge-small-en-v1.5/tokenizer.json')=='d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66'
 data=HERE/'data';data.mkdir(exist_ok=True);l=data/'models'
 if not l.exists():l.symlink_to(b,target_is_directory=True)
 assert l.resolve()==b.resolve()
 return dict(HOME=str(data),PATH='/usr/bin:/bin',LANG='C.UTF-8',VEKTOR__INDEX__DATA_DIR=str(data),LD_LIBRARY_PATH=os.environ.get('VEKTOR_ORT_LIB',os.environ.get('LD_LIBRARY_PATH','')),VEKTOR__EMBEDDING__BACKEND='onnx',VEKTOR__EMBEDDING__ONNX_MODEL='BAAI/bge-small-en-v1.5',VEKTOR__EMBEDDING__FALLBACK_TO_ONNX='false',VEKTOR__WATCHER__ENABLED='false',HF_HUB_OFFLINE='1',VEKTOR_LOG='error',RUST_MIN_STACK='16777216',RAYON_NUM_THREADS='2',OMP_NUM_THREADS='2',TOKENIZERS_PARALLELISM='false',HTTP_PROXY='http://127.0.0.1:9',HTTPS_PROXY='http://127.0.0.1:9',ALL_PROXY='http://127.0.0.1:9',NO_PROXY='')
class Session:
 def __enter__(self):
  self.idx=0;self.log=(HERE/'native.log').open('ab');self.env=env()
  self.p=subprocess.Popen([str(HERE/'bin/vektor'),'serve','--transport','stdio'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=self.log,env=self.env)
  self.rpc('initialize',dict(protocolVersion='2024-11-05',capabilities={},clientInfo=dict(name='paired-proof',version='1')))
  self.p.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized","params":{}}\n');self.p.stdin.flush()
  return self
 def __exit__(self,*a):
  self.p.stdin.close()
  try:self.p.wait(timeout=5)
  except subprocess.TimeoutExpired:self.p.kill();self.p.wait()
  self.log.close()
 def rpc(self,name,args):
  self.idx+=1;wire=dumps(dict(jsonrpc='2.0',id=self.idx,method=name,params=args))+'\n'
  self.p.stdin.write(wire.encode());self.p.stdin.flush()
  signal.alarm(480)
  try:raw=self.p.stdout.readline(2**23)
  finally:signal.alarm(0)
  if not raw:raise RuntimeError('empty native response: '+name)
  data=json.loads(raw);assert data['id']==self.idx and 'error' not in data,data.get('error')
  return data['result']
 def call(self,name,args):
  x=self.rpc('tools/call',{'name':name,'arguments':args});assert not x.get('isError'),x
  v=x['structuredContent'];assert 'error' not in v,str(v)[:250];return v
def capture(project,task_index,root,q,f,cap,native,snap):
 def args(query):return dict(path=str(root),query=query,token_budget=cap,budget_mode='rendered')
 first=native.call('get_context_for_prompt',args(q));second=native.call('get_context_for_prompt',args(f))
 assert first.get('metadata',{}).get('index_status')=='full' and second.get('metadata',{}).get('index_status')=='full'
 assert stamp(root)==snap
 candidate=pack(first,second,snap,snap,T);same=unpack(first,candidate,snap,snap)==second
 assert same
 for obj in (first,second):assert obj['metadata']['rendered_budget']['total_tokens']<=cap
 calls=[dumps({'name':'get_context_for_prompt','arguments':args(x)}) for x in [q,f]];p1=dumps(first);p2=dumps(second);pc=dumps(candidate)
 cost=lambda second:sum(map(T,[*calls,p1,second]))
 c_base,c_delta=cost(p2),cost(pc)
 ref=sum(isinstance(v,list) for c in candidate['context'] for v in c.get('content_pieces',[]))
 # Three illustration-only view points: after request1, after request2, after its result. Each repeated source counts again; excludes agent replies, arbitrary system/tool framing or provider-specific tokenization/caching.
 o1,o2=T(calls[0]),T(calls[1]);t1=T(p1)
 common=o1+(o1+t1+o2)+(o1+t1+o2)
 row=dict(project=project,id=task_index,budget=cap,first=T(p1),second=T(p2),candidate_second=T(pc),full_payload=c_base,delta_payload=c_delta,saved=c_base-c_delta,context_rows=[len(first['context']),len(second['context'])],reused_spans=ref,identical=same,snapshot=snap,estimated_three_input_boundaries_full=common+T(p2),estimated_three_input_boundaries_delta=common+T(pc))
 return row,dict(first=first,second=second,candidate=candidate,args=calls)
def main():
 def timeout(*a):raise TimeoutError
 signal.signal(signal.SIGALRM,timeout);plan=json.loads((HERE/'cases.json').read_text())
 rootdir=HERE/'roots';rootdir.mkdir(exist_ok=True);out=HERE/'outputs';out.mkdir(exist_ok=True)
 for k in plan:
  if k in sys.argv[1:] or len(sys.argv)==1:
   rr=rootdir/k
   if not rr.exists():
    if k.startswith('attrs-'):base=next(Path(os.environ.get('VEKTOR_ATTRS_PARENT',str(HERE/'source_archives'))).glob('attrs-3dca08ce*'))
    else:base=next(Path(os.environ.get('CARGO_REG_SRC',str(Path.home()/'.cargo/registry/src'))).glob('*/'+k))
    shutil.copytree(base,rr)
   snap=stamp(rr);start=time.monotonic()
   with Session() as s:
    index=s.call('index_codebase',{'path':str(rr)});(out/(k+'-index.json')).write_text(dumps(index))
    print(k,'index',str(index)[:250],round(time.monotonic()-start,1),flush=True)
    for i,(q,f) in enumerate(plan[k]):
     for cap in [2000,8000]:
      row,packets=capture(k,i,rr,q,f,cap,s,snap)
      (out/f'{k}-{i}-{cap}.json').write_text(dumps(row));(out/f'{k}-{i}-{cap}.packets').write_text(dumps(packets))
      print(k,i,cap,'first',row['first'],'second',row['second'],'saved',row['saved'],'refs',row['reused_spans'],flush=True)
if __name__=='__main__':main()

