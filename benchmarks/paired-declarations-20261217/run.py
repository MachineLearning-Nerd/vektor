import sys, json,time,hashlib,sqlite3,subprocess,os,select,re,statistics
from pathlib import Path
from collections import Counter
from contextlib import contextmanager
P=Path(os.environ['VEKTOR_BENCH_WORK']).resolve(); manifest=Path(__file__).with_name('frozen.json');F=json.loads(manifest.read_text());assert hashlib.sha256(manifest.read_bytes()).hexdigest()=='b7879371f7086b8b021cbc8d8698601e9a3daf9224c9a0d64b798b77414622c9'
MODELS=Path(os.environ['VEKTOR_BENCH_MODELS']).resolve()
import tiktoken
for relpath, expected in {
    "BAAI--bge-small-en-v1.5/onnx/model.onnx":"828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35",
    "BAAI--bge-small-en-v1.5/tokenizer.json":"d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
}.items():
    with (MODELS/relpath).open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise ValueError("Unexpected cached BGE artifact: "+relpath)
enc=tiktoken.get_encoding('cl100k_base');exe=lambda arm:str(Path(os.environ['VEKTOR_BENCH_'+arm.upper()]).resolve())
root=lambda k:P/'corpus'/k
for k,cor in F['corpora'].items():
    paths={cor['dir']+p:v for p,v in cor['files'].items()}; assert set(paths)=={p.relative_to(root(k)).as_posix() for p in root(k).rglob('*') if p.is_file()}
    for p,h in paths.items():
        s=(root(k)/p).read_bytes();assert hashlib.sha1(b'blob '+str(len(s)).encode()+b'\0'+s).hexdigest()==h
def setup(a,k):
    work=P/'runs'/k/a;work.mkdir(parents=True,exist_ok=True);data=work/'data';data.mkdir(exist_ok=True)
    if not (data/'models').exists():(data/'models').symlink_to(MODELS)
    cfg=work/'config.toml';cfg.write_text(f'[embedding]\nbackend="onnx"\nonnx_model="BAAI/bge-small-en-v1.5"\n[index]\ndata_dir="{data}"\n')
    env={'PATH':'/usr/local/bin:/usr/bin:/bin','HOME':str(work),'LD_LIBRARY_PATH':os.environ.get('VEKTOR_BENCH_ORT',''),'RUST_MIN_STACK':'16777216','RAYON_NUM_THREADS':'2','TOKENIZERS_PARALLELISM':'false','OMP_NUM_THREADS':'2','OPENBLAS_NUM_THREADS':'1'}
    return work,env,[exe(a),'--config',str(cfg)]
def index(a,k):
    work,env,argv=setup(a,k);assert not any(p.name!='models' for p in (work/'data').iterdir()),'Fresh indexes required'
    start=time.monotonic();r=subprocess.run([*argv,'index',str(root(k))],cwd=work,env=env,capture_output=True,text=True,timeout=240);sec=time.monotonic()-start
    (work/'index.log').write_text(r.stdout+'\n'+r.stderr); assert r.returncode==0,(a,k,r.returncode,r.stderr[-1000:])
    counts={n:int(v)for n,v in re.findall(r'^(\w+): (\d+)$',r.stdout,re.M)}
    assert counts['failed']==0 and counts['changed']==counts['files']==len(F['corpora'][k]['files'])and counts['chunks']>0, counts
    ds=[p for p in (work/'data').rglob('*') if p.is_file() and 'models' not in p.relative_to(work/'data').parts]
    rec={'arm':a,'repo':k,'cold_s':round(sec,5),'disk_bytes':sum(p.stat().st_size for p in ds),'file_count':len(ds),**counts}
    (work/'index.json').write_text(json.dumps(rec));print('INDEX',json.dumps(rec),flush=True)
class Session:
    def __init__(self,a,k):
        self.work,env,argv=setup(a,k);self.log=(self.work/'stdio.err').open('w');self.p=subprocess.Popen([*argv,'serve','--transport','stdio'],cwd=self.work,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=self.log,text=True);self.id=0;self.rpc('initialize',{'protocolVersion':'2024-11-05','capabilities':{},'clientInfo':{'name':'paired-offline-44','version':'1'}}); self.rpc('notifications/initialized',{},False)
    def rpc(self,method,params,ask=True):
        req={'jsonrpc':'2.0','method':method,'params':params}
        if ask:self.id+=1;req['id']=self.id
        self.p.stdin.write(json.dumps(req)+'\n');self.p.stdin.flush()
        if not ask:return
        while True:
            assert select.select([self.p.stdout],[],[],90)[0],('timeout',self.id,method)
            s=self.p.stdout.readline(); assert s,('closed',self.p.poll(),self.work)
            v=json.loads(s)
            if v.get('id')==self.id:break
        assert 'error' not in v,v
        return v['result']
    def query(self,a,k,case,cap,bypass):
        args={'path':str(root(k)),'query':case['query'],'token_budget':cap,'budget_mode':'rendered','bypass_cache':bypass}
        start=time.monotonic_ns();res=self.rpc('tools/call',{'name':'get_context_for_prompt','arguments':args});ms=(time.monotonic_ns()-start)/1e6;assert not res.get('isError'),res
        v=res['structuredContent'];meta=v['metadata'];assert meta['index_status']=='full',(k,meta)
        lines=set();blocks=[];bad=[];edges=[];trims=[];scope=0;cor=F['corpora'][k]; valid={cor['dir']+p for p in cor['files']}
        for ch in v['context']:
            f=ch['file'];start,end=map(int,ch['lines'].split('-'));c=ch['content'];blocks.append(f'{f}:{start}-{end}\n{c}')
            if f not in valid:scope+=1;continue
            src=(root(k)/f).read_bytes().decode().replace('\r\n','\n').split('\n');expected='\n'.join(src[start-1:end]);ok=start>=1 and end>=start and end<=len(src)
            if ok and c!=expected:
                if c.count('\n')==expected.count('\n') and c.strip(' \t')==expected.strip(' \t'):edges.append((f,start,end))
                else:ok=False
            if not ok:bad.append((f,start,end))
            else:lines.update((f,i) for i in range(start,end+1))
        tok=len(enc.encode_ordinary('\n\n'.join(blocks)));gold=set()
        if case['gold']:
            for item in case['gold'].split(';'):
                f,rs=item.split(':')
                for rng in rs.split(','):
                    l,r=map(int,rng.split('-'));gold.update((cor['dir']+f,i)for i in range(l,r+1))
        hit=len(lines&gold)
        row={'arm':a,'repo':k,'id':case['id'],'budget':cap,'ms':ms,'cache_hit':meta['cache_hit'],'rendered':tok,'reported':meta['rendered_budget']['total_tokens'],'lines':len(lines),'gold':len(gold),'hit':hit,'bad':bad,'edges':edges,'scope':scope,'over':tok>cap,'sha':hashlib.sha256('\n\n'.join(blocks).encode()).hexdigest(),'ranges':[(ch['file'],ch['lines'])for ch in v['context']]}
        return row,v
    def close(self):
        self.p.stdin.close()
        try:self.p.wait(10)
        except subprocess.TimeoutExpired:self.p.terminate();self.p.wait(10)
        self.log.close()
out=P/'events.jsonl'; mode=sys.argv[1]
if mode=='index':
    for k,order in [('V','ab'),('G','ba'),('R','ab')]:
        for a in order:index(a,k)
elif mode=='query':
    with out.open('x') as fd:
        for k,order in [('V','ba'),('G','ab'),('R','ba')]:
            ss={a:Session(a,k)for a in order}
            try:
                cases=[c for c in F['cases']if c['id'][0]==k.lower()]
                for rep,bypass in enumerate([False,False,True,False,True]):
                    for i,case in enumerate(cases):
                        for cap in ([2000,8000] if (rep+i)%2==0 else [8000,2000]):
                            for a in (order if (i+rep)%2==0 else order[::-1]):
                                row,v=ss[a].query(a,k,case,cap,bypass);row.update(rep=rep,bypass=bypass)
                                if rep==0:(ss[a].work/f'{case["id"]}-{cap}.json').write_text(json.dumps(v))
                                fd.write(json.dumps(row)+'\n');fd.flush()
                    print('QUERY',k,'pass',rep,flush=True)
            finally:
                for ses in ss.values():ses.close()
