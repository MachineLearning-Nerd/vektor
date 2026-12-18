"""Opt-in offline experiment; no server, ranking, index or cache changes.

Only encode against the immediately preceding *retained* full assistant-visible tool
payload, in the same isolated session, for an independently verified unchanged
repository snapshot. Never send refs to clients which do not retain that payload.
"""
from copy import deepcopy
import hashlib,json,re
HEADER="For content_pieces, join pieces with newline. A string is literal. [previous_chunk,first_line,last_line] copies those inclusive source lines from that zero-based chunk in the previous full Vektor result. File and line numbers are unchanged."
def dumps(x):return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
def sha(x):return hashlib.sha256(dumps(x).encode('utf-8')).hexdigest()
def snapshot_ok(a,b):return type(a) is str and re.fullmatch('[0-9a-f]{64}',a) is not None and a==b
def span(c):
 if not isinstance(c,dict) or c.get('source') not in {'search','related','dependency'}:return
 path=c.get('file');pos=c.get('lines');s=c.get('content')
 if type(path) is not str or not path or type(s) is not str or type(pos) is not str:return
 m=re.fullmatch(r'([1-9][0-9]{0,8})-([1-9][0-9]{0,8})',pos)
 if not m:return
 a,b=map(int,m.groups());lines=s.split('\n')
 if b-a+1!=len(lines) or b<a:return
 return path,a,b,lines
def pack(prev,cur,old_snapshot,snapshot,tokens):
 if not snapshot_ok(old_snapshot,snapshot) or not isinstance(cur,dict) or not isinstance(prev,dict) or 'previous_full' in cur or 'previous_full' in prev:return cur
 rows=cur.get('context');pr=prev.get('context')
 if not isinstance(rows,list) or not isinstance(pr,list) or max(len(rows),len(pr))>128:return cur
 if any(not isinstance(c,dict) or 'content_pieces' in c for c in rows):return cur
 prev_spans=[span(c) for c in pr]
 out=deepcopy(cur);changed=False
 for c in out['context']:
  z=span(c)
  if not z:continue
  path,lo,hi,lines=z;pieces=[];literal=[];p=lo;used=False
  while p<=hi:
   best_len=0;idx=None
   for j,ps in enumerate(prev_spans):
    if not ps:continue
    f,a,b,old=ps
    if not (f==path and a<=p<=b):continue
    k=0
    while p+k<=min(hi,b) and lines[p+k-lo]==old[p+k-a]:k+=1
    if k>best_len:best_len=k;idx=j
   if best_len and tokens(dumps([idx,p,p+best_len-1]))<tokens(dumps('\n'.join(lines[p-lo:p-lo+best_len]))):
    if literal:pieces.append('\n'.join(literal));literal=[]
    pieces.append([idx,p,p+best_len-1]);used=True;p+=best_len
   else:literal.append(lines[p-lo]);p+=1
  if literal:pieces.append('\n'.join(literal))
  if used:
   c.pop('content');c['content_pieces']=pieces;changed=True
 if not changed:return cur
 out['previous_full']={'id':sha(prev),'snapshot':snapshot,'instructions':HEADER}
 if tokens(dumps(out))>=tokens(dumps(cur)):return cur
 if unpack(prev,out,old_snapshot,snapshot)!=cur:raise ValueError("non-lossless candidate")
 return out
def unpack(prev,delta,old_snapshot,snapshot):
 if 'previous_full' not in delta:return delta
 h=delta['previous_full']
 if not snapshot_ok(old_snapshot,snapshot) or h.get('snapshot')!=snapshot or h.get('id')!=sha(prev) or h.get('instructions')!=HEADER:raise ValueError("previous full result or checkout unavailable")
 out=deepcopy(delta);del out['previous_full'];ps=[span(c) for c in prev['context']]
 for c in out['context']:
  if 'content_pieces' not in c:continue
  if 'content' in c or c.get('source') not in {'search','related','dependency'}:raise ValueError('invalid delta row')
  rng=re.fullmatch(r'([1-9][0-9]{0,8})-([1-9][0-9]{0,8})',c.get('lines',''));
  if rng is None:raise ValueError('bad range')
  lo,hi=map(int,rng.groups());raw=[];at=lo
  for v in c.pop('content_pieces'):
   if isinstance(v,str):l=v.split('\n')
   else:
    if not isinstance(v,list) or len(v)!=3 or any(type(n) is not int for n in v):raise ValueError('invalid reference')
    i,p,q=v
    if i<0 or i>=len(ps) or not ps[i]:raise ValueError('reference unavailable')
    f,a,b,s=ps[i]
    if f!=c.get('file') or not a<=p<=q<=b or p!=at:raise ValueError('wrong coordinates')
    l=s[p-a:q-a+1]
   raw.extend(l);at+=len(l)
  if at!=hi+1:raise ValueError('line count mismatch')
  c['content']='\n'.join(raw)
 return out

