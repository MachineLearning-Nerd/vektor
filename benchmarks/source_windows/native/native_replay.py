"""Run unmodified local Vektor MCP over frozen clean Git checkouts; no oracle inputs."""
import argparse, concurrent.futures, hashlib, json, os, pathlib, re, select, subprocess, tempfile, time, sqlite3, shutil
import tiktoken
P=pathlib.Path
def sha(b):return hashlib.sha256(b).hexdigest()
def compact(x):return json.dumps(x,ensure_ascii=False,separators=(',',':'))
def git(root,*args):return subprocess.check_output(['git','-C',str(root),*args],text=True).strip()
def idxq(c,A):
    enc=tiktoken.get_encoding('cl100k_base')
    nt=lambda s:len(enc.encode_ordinary(s))
    k=c['id']; assert re.fullmatch(r'[A-Za-z0-9_-]+',k)
    root=(A.snapshots/k).resolve(); work=A.work/k;work.mkdir(parents=True,exist_ok=True)
    assert git(root,'rev-parse','HEAD')==c['base'] and git(root,'rev-parse','HEAD^{tree}')==c['tree']
    assert not git(root,'status','--porcelain','--untracked-files=all')
    data=work/'data';data.mkdir(exist_ok=True)
    if not (data/'models').exists(): (data/'models').symlink_to(A.models.resolve())
    cfg=work/'cfg.toml';cfg.write_text('[embedding]\nbackend="onnx"\nonnx_model="BAAI/bge-small-en-v1.5"\n[index]\ndata_dir='+json.dumps(str(data.resolve()))+'\n')
    env={'HOME':str(work.resolve()),'PATH':os.environ['PATH'],'RUST_MIN_STACK':'16777216','LD_LIBRARY_PATH':str(A.ort.resolve()),'OMP_NUM_THREADS':'2','RAYON_NUM_THREADS':'2','OPENBLAS_NUM_THREADS':'1','TOKENIZERS_PARALLELISM':'false'}
    argv=[str(A.binary.resolve()),'--config',str(cfg.resolve())]
    allowed=sorted(os.sched_getaffinity(0))
    pair=int.from_bytes(hashlib.sha256(k.encode()).digest()[:2],'big') % max(1,len(allowed)//2)
    cpus=allowed[2*pair:2*pair+2]
    if shutil.which('taskset') and cpus:argv=['taskset','-c',','.join(map(str,cpus)),*argv]
    start=time.monotonic()
    cp=subprocess.run([*argv,'index',str(root)],env=env,cwd=work,capture_output=True,text=True,timeout=900)
    (work/'index.log').write_text(cp.stdout+'\n'+cp.stderr)
    assert cp.returncode==0,(cp.returncode,cp.stderr[-600:])
    counts={n:int(v) for n,v in re.findall(r'^(\w+): (\d+)$',cp.stdout,re.M)}
    assert counts['failed']==0 and counts['files']>0,counts
    idx_s=time.monotonic()-start
    with (work/'serve.log').open('wb') as log,subprocess.Popen([*argv,'serve','--transport','stdio'],cwd=work,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=log,bufsize=0) as p:
        def rpc(method,params,i=None):
            msg={'jsonrpc':'2.0','method':method,'params':params}
            if i is not None:msg['id']=i
            line=compact(msg);p.stdin.write((line+'\n').encode());p.stdin.flush()
            if i is None:return
            while True:
                assert select.select([p.stdout],[],[],120)[0], 'MCP timeout'
                raw=p.stdout.readline().decode().rstrip('\r\n')
                assert raw,'MCP EOF'
                resp=json.loads(raw)
                if resp.get('id')==i:
                    assert 'error' not in resp, resp.get('error')
                    return resp['result'],nt(line),nt(raw)
        try:
            rpc('initialize',{'protocolVersion':'2024-11-05','capabilities':{},'clientInfo':{'name':'example-pivot-stock','version':'1'}},1);rpc('notifications/initialized',{})
            start=time.monotonic()
            opts={'path':str(root),'query':c['query'],'token_budget':A.cap,'budget_mode':'rendered','bypass_cache':True}
            def ask(extra,n):
                result,rq,rs=rpc('tools/call',{'name':'get_context_for_prompt','arguments':{**opts,**extra}},n)
                assert not result.get('isError'),result.get('content')
                return result,rq,rs
            res,rq,rs=ask({},2)
            elapsed=time.monotonic()-start
            tr,_,_=ask({'trace_candidates':True},3)
            assert tr['structuredContent']['context']==res['structuredContent']['context'], 'trace changes output'
            scope=c['scope']
            assert (root/scope).is_dir() and (root/scope).resolve().is_relative_to(root) and scope not in {'','.','..'}
            scoped,srq,srs=ask({'scope':scope,'include_docs':False,'trace_candidates':True},4)
        finally:
            p.stdin.close()
            try:p.wait(timeout=15)
            except subprocess.TimeoutExpired:p.kill();p.wait()
    def audit(raw,rq,rs):
        pkg=raw['structuredContent'];meta=pkg['metadata']
        assert meta['index_status']=='full' and not meta['cache_hit'],meta
        blocks=[];fields=[];trims=[];mismatch=[]
        for row in pkg['context']:
            path=row['file'];lo,hi=map(int,row['lines'].split('-'));body=row['content']
            srcfile=root/path
            assert srcfile.resolve().is_relative_to(root) and not srcfile.is_symlink(),path
            expected='\n'.join(srcfile.read_bytes().decode('utf8').replace('\r\n','\n').split('\n')[lo-1:hi])
            if expected!=body:
                if expected.count('\n')==body.count('\n') and expected.strip(' \t')==body.strip(' \t'):trims.append([path,lo,hi])
                else:mismatch.append([path,lo,hi])
            blocks.append({'path':path,'start':lo,'end':hi,'text':body});fields.append(f'{path}:{lo}-{hi}\n{body}')
        packet='\n\n'.join(fields); tokens=nt(packet);assert tokens==meta['rendered_budget']['total_tokens']<=A.cap
        return dict(blocks=blocks,tokens=tokens,packet_sha256=sha(packet.encode()),rpc_request_tokens=rq,rpc_reply_tokens=rs,boundary_trim=trims,source_mismatch=mismatch)
    def ranges(x):
        rr=x['structuredContent']['metadata']['ranked_spans']
        return [dict(path=path,start=lo,end=hi) for path,lo,hi in rr if isinstance(lo,int) and isinstance(hi,int) and lo>=1 and hi>=lo],len(rr)
    result=audit(res,rq,rs);result['trace'],result['trace_reported']=ranges(tr)
    scope_out=audit(scoped,srq,srs);scope_out['trace'],scope_out['trace_reported']=ranges(scoped)
    assert all(b['path']==scope or b['path'].startswith(scope.rstrip('/')+'/') for b in scope_out['blocks'])
    databases=list(data.rglob('state.db'));assert len(databases)==1,databases
    with sqlite3.connect(databases[0].as_uri()+'?mode=ro',uri=True) as db:
        indexed=[r[0] for r in db.execute("select rel_path from file_hashes where status='indexed' order by rel_path")]
    assert indexed and all(not P(f).is_absolute() for f in indexed)
    result.update(query_sha256=sha(c['query'].encode('utf-8')),id=k,base=c['base'],tree=c['tree'],status='ok',scope=scope,scoped=scope_out,indexed_paths=indexed,index_summary=counts,index_seconds=round(idx_s,3),query_seconds=round(elapsed,3),trace_same_as_plain=True)
    A.output.mkdir(exist_ok=True,parents=True);(A.output/(k+'.json')).write_text(json.dumps(result,ensure_ascii=False)+'\n')
    print(k,counts,'tokens',result['tokens'],'trace',len(result['trace']),'scoped_tokens',scope_out['tokens'],'bad',len(result['source_mismatch']),flush=True)
def main():
    if not __debug__: raise SystemExit("Refusing Python -O: checks must be enabled")
    ap=argparse.ArgumentParser()
    for v in ['queries','snapshots','binary','models','ort','output','work']:ap.add_argument('--'+v,required=True,type=P)
    ap.add_argument('--workers',type=int,default=1);ap.add_argument('--cap',type=int,default=2000);ap.add_argument('--only',nargs='*')
    a=ap.parse_args()
    for name in ['queries','snapshots','binary','models','ort','output','work']:
        setattr(a,name,getattr(a,name).resolve())
    if a.work.exists() and any(a.work.iterdir()): raise SystemExit("Use a fresh empty work directory")
    if a.output.exists() and any(a.output.iterdir()): raise SystemExit("Use a fresh empty packet directory")
    cached=os.environ.get('TIKTOKEN_CACHE_DIR')
    if not cached: raise SystemExit('Set TIKTOKEN_CACHE_DIR to a local cl100k cache before replay')
    pins={P(cached)/'9b5ad71b2ce5302211f9c61530b329a4922fc6a4':'223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7',
          a.models/'BAAI--bge-small-en-v1.5/onnx/model.onnx':'828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35',
          a.models/'BAAI--bge-small-en-v1.5/tokenizer.json':'d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66'}
    for path,digest in pins.items():
        with path.open('rb') as f:
            if hashlib.file_digest(f,'sha256').hexdigest()!=digest: raise SystemExit('Resource pin mismatch: '+path.name)
    cases=json.loads(a.queries.read_text());cases=[c for c in cases if not a.only or c['id'] in a.only]
    with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as ex:
        fs={ex.submit(idxq,c,a):c['id'] for c in cases};errors=[]
        for f in concurrent.futures.as_completed(fs):
            try:f.result()
            except Exception as e:
                errors.append(fs[f]);print('ERROR',fs[f],repr(e),flush=True)
        if errors:raise SystemExit('failed: '+','.join(errors))
if __name__=='__main__':main()
