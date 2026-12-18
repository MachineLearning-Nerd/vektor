from pathlib import Path
import os,sys,ast,json,subprocess,hashlib,importlib.util,types,collections
base=Path(__file__).resolve().parent
sys.path.insert(0, str(base.parent))
import tiktoken,shortlist
here=Path(os.environ['VEKTOR_USAGE_WORK']).resolve()
if here==base or base in here.parents: raise ValueError('use a temporary workspace outside this directory')
freeze=json.loads((base/'freeze.json').read_text())
qmap={c['id']:c for c in freeze['cases']}
enc=tiktoken.get_encoding('cl100k_base')
def meter(t):return len(enc.encode(t,disallowed_special=()))
def j(o): return json.dumps(o,ensure_ascii=True,separators=(',',':'))
def save(name,o):
 (here/name).write_text(json.dumps(o,indent=2,sort_keys=False,ensure_ascii=True)+'\n')
def files(c):
 root=here/'fixtures'/c['corpus']; paths=subprocess.check_output(['git','-C',str(root),'ls-files','-z']).decode().strip('\0').split('\0')
 return root,paths

def prepare():
 import importlib.metadata as md,shutil
 from importlib.util import find_spec
 for spec in freeze['corpora']:
  name=spec['files'][0][0].split('/')[0];dist=spec['package'];assert md.version(dist)==spec['version']
  installed=Path(find_spec(name).origin).parent;expected=dict(spec['files'])
  scanned={p.relative_to(installed.parent).as_posix() for p in installed.rglob('*.py')}
  if scanned!=set(expected): raise AssertionError(f'production source manifest mismatch: {dist}')
  root=here/'fixtures'/name
  if root.exists(): raise FileExistsError('use new VEKTOR_USAGE_WORK')
  root.mkdir(parents=True)
  for rel,h in expected.items():
   src=installed.parent/rel; data=src.read_bytes()
   if hashlib.sha256(data).hexdigest()!=h: raise ValueError(f'source mismatch: {rel}')
   out=root/rel;out.parent.mkdir(parents=True,exist_ok=True);out.write_bytes(data)
  subprocess.run(['git','-C',str(root),'init','-q'],check=True)
  subprocess.run(['git','-C',str(root),'add','--',name],check=True)

def fetch(c):
 root,paths=files(c)
 if not c['identifier']:
  try:shortlist.Session(root,'',paths,meter=meter)
  except ValueError as e: error=str(e)
  else:raise RuntimeError('no identifier accepted')
  return None,error,[], 'No literal identifier supplied; literal search not attempted.'
 s=shortlist.Session(root,c['identifier'],paths,meter=meter,budget=2000,menu_budget=400)
 rg=subprocess.run(['rg','--no-config','-n','-H','--sort','path','-F','-w','--',c['identifier'],*paths],cwd=root,text=True,capture_output=True)
 assert rg.returncode in (0,1),rg.stderr
 rows=rg.stdout.splitlines()
 kept=[]
 for row in rows:
  if meter('\n'.join(kept+[row])+'\n')>400: break
  kept.append(row)
 return s,s.menu,kept,'\n'.join(kept) if kept else '[no matching lines]'
def bodies(c,s,rows,arm,choice):
 if not choice: return None
 if arm=='owner':
  k,a=choice
  return json.loads(s.read(k,a,radius=16))
 path,line=choice
 assert any(row.split(':',2)[:2]==[path,str(line)] for row in rows),(choice,rows)
 root,_=files(c); ls=(root/path).read_text().splitlines(keepends=True);menu='\n'.join(rows)
 for r in range(16,-1,-1):
  lo=max(1,line-r);hi=min(len(ls),line+r)
  out=dict(status='ok',path=path,start=lo,end=hi,source=''.join(ls[lo-1:hi]))
  if meter(menu+'\n')+meter(j(out)+'\n')<=2000:return out
 return {'status':'line_does_not_fit'}
def menus():
 allrows=[]
 for c in qmap.values():
  s,om,rows,rm=fetch(c)
  allrows.append(dict(id=c['id'],q=c['prompt'],owner=om,rg=rm))
 save('menus.json',allrows)
 for ix,who in enumerate(('X','Y')):
  bundle=[]
  for i,r in enumerate(allrows):
   arm='owner' if ((i+ix)%2==0) else 'rg'
   bundle.append(dict(id=r['id'],q=r['q'],m=r[arm]))
  save('menu-'+who+'.json',bundle)
 print('Menus saved')
def score():
 chosen=json.loads((base/'decisions.json').read_text())
 raw=[]
 for c in qmap.values():
  for policy in ('blind','first'):
   for arm in ('owner','rg'):
    s,om,rows,rm=fetch(c)
    m=om if arm=='owner' else rm
    if policy=='blind': pick=chosen.get(c['id'],{}).get(arm)
    elif not s: pick=None
    elif arm=='owner':pick=([1,1] if json.loads(om)['items'] else None)
    else:pick=([rows[0].split(':',2)[0],int(rows[0].split(':',2)[1])] if rows else None)
    b=bodies(c,s,rows,arm,pick); mt=meter(m+'\n');bt=meter(j(b)+'\n') if b else 0
    if b and b['status']=='ok':
     expected=(files(c)[0]/b['path']).read_text().splitlines(keepends=True)
     assert ''.join(expected[b['start']-1:b['end']])==b['source']
    assert mt<=400 and mt+bt<=2000
    ranges=collections.defaultdict(set)
    if arm=='rg':
     for row in rows:
      f,n,t=row.split(':',2)
      txt=(files(c)[0]/f).read_text().splitlines()[int(n)-1]
      assert txt==t
      ranges[f].add(int(n))
    if b and b['status']=='ok':ranges[b['path']].update(range(b['start'],b['end']+1))
    hit=[n for n in c['gold'] if n in ranges[c['path']]]
    raw.append(dict(id=c['id'],arm=arm,policy=policy,choice=pick,menu=m,body=b,gold=c['gold'],gold_returned=hit,full=bool(c['gold'] and hit==c['gold']),mt=mt,bt=bt,total=mt+bt))
 save('raw.json',raw)
 for p in ('blind','first'):
  for a in ('owner','rg'):
   sub=[r for r in raw if r['arm']==a and r['policy']==p and r['id'] in ('Y1','H1','M1','Y2','H2','M2')]
   print(p,a,[(v['id'],len(v['gold_returned']),v['full'],v['total']) for v in sub],sum(v['full'] for v in sub),sum(v['total'] for v in sub))
if __name__=='__main__':
 {'prepare':prepare,'menu':menus,'score':score}[sys.argv[1]]()
