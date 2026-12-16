"""Local explicit Python symbol evaluation; requires pinned tiktoken and BGE models."""
import os, json, sys, time, subprocess, selectors, signal, re, hashlib
from pathlib import Path
import tiktoken
from fixtures import sha

if not __debug__:
    raise RuntimeError("Run this benchmark with Python assertions enabled.")


def hash_file(p):
    with open(p,'rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()

def verify():
    for line in Path('freeze.sha256').read_text().splitlines():
        digest,name = line.split()
        assert hash_file(name)==digest
    frozen = json.loads(Path('freeze.json').read_text())
    for proj, files in frozen['fingerprints'].items():
        for f,h in files.items(): assert hash_file(Path('roots',proj,f))==h
    return frozen

def env(proj):
    data = Path('state',proj).resolve()
    data.mkdir(parents=True,exist_ok=True)
    model = Path(os.environ['MODELS']).resolve()
    base = model/'BAAI--bge-small-en-v1.5'
    assert hash_file(base/'onnx/model.onnx')=='828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35'
    assert hash_file(base/'tokenizer.json')=='d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66'
    if not (data/'models').exists(): (data/'models').symlink_to(model)
    assert (data/'models').resolve()==model
    return dict(HOME=str(data),PATH='/usr/bin:/bin',LANG='C.UTF-8',LD_LIBRARY_PATH=os.environ['LD_LIBRARY_PATH'],
        VEKTOR__INDEX__DATA_DIR=str(data),VEKTOR__EMBEDDING__BACKEND='onnx',
        VEKTOR__EMBEDDING__ONNX_MODEL='BAAI/bge-small-en-v1.5',VEKTOR__EMBEDDING__FALLBACK_TO_ONNX='false',
        VEKTOR_LOG='warn',RUST_MIN_STACK='16777216',RAYON_NUM_THREADS='2',OMP_NUM_THREADS='2',TOKENIZERS_PARALLELISM='false')

def index(exe):
    frozen=verify()
    print('binary',hash_file(exe),flush=True)
    for proj in frozen['fingerprints']:
        root=Path('roots',proj).resolve()
        t=time.monotonic()
        run=subprocess.run([exe,'index',str(root)],capture_output=True,text=True,timeout=600,env=env(proj))
        print(proj,round(time.monotonic()-t,3),run.returncode,run.stdout[-800:],run.stderr[-400:],flush=True)
        run.check_returncode()
TOK=tiktoken.get_encoding('cl100k_base')

def tokens(text): return len(TOK.encode_ordinary(text))
def compact(o): return json.dumps(o,separators=(',',':'),ensure_ascii=False)
def alarm(*_): raise TimeoutError("MCP timeout")

class Session:
    def __init__(self,exe,proj):
        self.proc=subprocess.Popen([exe,'serve','--transport','stdio'],env=env(proj),
                       stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
        self.i=0
    def __enter__(self):
        self.rpc("initialize",dict(protocolVersion="2024-11-05",capabilities={},clientInfo=dict(name="symbol-dev",version="1")))
        self.rpc("notifications/initialized",{},False)
        return self
    def __exit__(self,*args):
        self.proc.stdin.close()
        try:self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill();self.proc.wait()
    def rpc(self,method,params,expect=True):
        m=dict(jsonrpc='2.0',method=method,params=params)
        if expect:
            self.i+=1;m["id"]=self.i
        request=compact(m)
        t=time.monotonic()
        signal.signal(signal.SIGALRM,alarm)
        signal.alarm(90)
        try:
            print(request,file=self.proc.stdin,flush=True)
            if not expect:return
            reply=self.proc.stdout.readline()
        finally: signal.alarm(0)
        ms=round((time.monotonic()-t)*1000,2)
        msg=json.loads(reply)
        assert msg.get('id')==self.i and 'error' not in msg
        return msg['result'], dict(calls=1,request_tokens=tokens(request),reply_tokens=tokens(reply.rstrip('\n')),ms=ms)
    def call(self,method,args):return self.rpc('tools/call',dict(name=method,arguments=args))

def compare(task,result,cap,stock,root):
    if 'structuredContent' not in result: raise ValueError(('invalid reply',str(result)[:120]))
    out=result['structuredContent']; meta=out['metadata']; rows=out["context"]
    if stock:
        assert meta["index_status"]=='full'
        count=meta['rendered_budget']['total_tokens']
    else:
        count=meta['total_tokens']
    path=task['file']; source=(root/path).read_text().split('\n')
    fields=[]; observed=set(); ranges=[]; trimmed=0
    for row in rows:
        assert row['file']==path, 'scope'
        a,b=map(int,row['lines'].split('-'))
        assert 1<=a<=b<=len(source)
        content=row['content']; exact='\n'.join(source[a-1:b])
        if content!=exact:
            assert stock and len(content.split('\n'))==len(exact.split('\n')) and content.strip(' \t')==exact.strip(' \t'), ('invalid citation',a,b)
            trimmed+=1
        observed.update(range(a,b+1));ranges.append([a,b])
        fields.append(f"{path}:{a}-{b}\n{content}")
    packet='\n\n'.join(fields)
    assert tokens(packet)==count<=cap, 'rendered budget'
    targets=task['targets']
    gold=set(range(targets[0][1],targets[0][2]+1)) if len(targets)==1 else set()
    status=out.get('status','stock')
    choices=[[c['qualified_name'],*map(int,c['lines'].split('-'))] for c in out.get('choices',[])]
    if not stock:
        for c in out['choices']: assert c['file']==path and re.fullmatch('[0-9a-f]{64}',c['handle'])
    good=None
    if not stock:
        if len(targets)==1:
            _,a,b=targets[0];size=tokens(f"{path}:{a}-{b}\n"+'\n'.join(source[a-1:b]))
            good=(status=='resolved' and ranges==[[a,b]] and choices==targets) if size<=cap else status=='over_budget' and not rows
        elif len(targets)>1: good=status=='ambiguous' and not rows and sorted(choices)==sorted(targets)
        else:good=status=='not_found' and not rows
    return dict(status=status,success=good,needed=len(gold),hits=len(gold&observed),
               returned=len(observed),complete=bool(gold) and gold<=observed,
               exact=bool(gold) and ranges==[targets[0][1:]],trimmed=trimmed,
               ranges=ranges,choices=choices,packet_tokens=count,packet_sha256=sha(packet.encode()))

def evaluate(exe,arm,dest):
    frozen=verify();version=hash_file(exe)
    with Path(dest).open('x') as f:
        for proj in frozen['fingerprints']:
            root=Path('roots',proj).resolve()
            with Session(exe,proj) as session:
                for idx,task in enumerate(frozen['tasks']):
                    if task['project']!=proj: continue
                    for cap in frozen['budgets']:
                        is_stock=arm=='stock' or task["kind"]=="unanchored"
                        args=dict(path=str(root),token_budget=cap)
                        if is_stock:
                            method='get_context_for_prompt'
                            args.update(scope=task['file'],query=task['query'],budget_mode='rendered',max_files=1,include_docs=False,include_related=False)
                        else:
                            method='resolve_python_symbol'
                            args.update(file=task['file'],symbol=task['query'])
                        row=dict(binary=version,arm=arm,tool=method,id=idx,project=proj,kind=task['kind'],cap=cap)
                        try:
                            result,counts=session.call(method,args)
                            row.update(counts)
                            row.update(compare(task,result,cap,is_stock,root))
                        except Exception as e:
                            print('ERROR',idx,cap,repr(e),flush=True)
                            row['error']=type(e).__name__
                        print(compact(row),file=f,flush=True)
                        print(proj,idx,cap,row.get('status'),row.get('success'),row.get('hits'),row.get('needed'),flush=True)
    verify()
if __name__=='__main__':evaluate(*sys.argv[1:])
