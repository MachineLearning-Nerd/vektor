"""Independent exact-whole-chunk ablation and cross-check decoder for offline receipts."""
from copy import deepcopy
from delta import dumps, sha, snapshot_ok
def eligible(c):
 if c.get('source') not in ('search','related','dependency') or type(c.get('content')) is not str:return False
 try:
  a,b=map(int,c['lines'].split('-'));return type(c['file']) is str and a>0 and b>=a and b-a+1==len(c['content'].split('\n'))
 except (AttributeError,KeyError,TypeError,ValueError):return False
def exact(prev,cur,snapshot,count):
 m={}
 for i,c in enumerate(prev['context']):
  if eligible(c):m.setdefault((c['file'],c['lines'],c['content']),i)
 out=deepcopy(cur);changed=False
 for c in out['context']:
  if not eligible(c):continue
  k=(c['file'],c['lines'],c['content']);i=m.get(k)
  if i is None:continue
  del c['content'];c['content_from_previous_chunk']=i;changed=True
 if not changed:return cur
 out['previous_full']={'id':sha(prev),'snapshot':snapshot,'instructions':'content_from_previous_chunk copies content of that zero-based chunk from the previous full Vektor result; file and lines are unchanged.'}
 if count(dumps(out))>=count(dumps(cur)):return cur
 return out
def restore(prev,rep,snapshot):
 if 'previous_full' not in rep:return rep
 out=deepcopy(rep);pointer=out.pop('previous_full')
 assert pointer['id']==sha(prev) and pointer['snapshot']==snapshot
 for row in out['context']:
  if 'content_from_previous_chunk' in row:
   src=prev['context'][row.pop('content_from_previous_chunk')];assert src['file']==row['file'] and src['lines']==row['lines']
   row['content']=src['content']
  if 'content_pieces' in row:
   pieces=[];at=int(row['lines'].split('-')[0])
   for part in row.pop('content_pieces'):
    if isinstance(part,str):sl=part.split('\n')
    else:
     i,p,q=part;src=prev['context'][i]
     x,y=map(int,src['lines'].split('-'))
     assert p==at and x<=p<=q<=y and src['file']==row['file']
     sl=src['content'].split('\n')[p-x:q-x+1]
    at+=len(sl);pieces.extend(sl)
   assert at-1==int(row['lines'].split('-')[1]);row['content']='\n'.join(pieces)
 return out

