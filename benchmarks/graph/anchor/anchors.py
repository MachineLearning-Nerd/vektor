"""Framework-free anchor and lexical-order ablations over immutable candidates."""
from collections import Counter
import json, math, re
from score import ENC, Span, render

IDENT = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]{2,47}")
STOP = frozenset("""
a about all also already an and any are as assert at be because been before build
but by call can cannot check cli code comes command current debugging def different do
does doing done due each else end error example expected file first fixed for from
get given got had has have help here how if import in index input instead into is it
its last like line lines list looking main make may message method module more must my
need new next none not now of on one only open or other our out output over path please
print problem program project pytest python raise read related repo result return returned
run running same save see should show solved some source still such support task test tests
than that the their them then there these they thing this those through time to too traceback
true try under until up use used using value variable warning want was way we were what
when where which while why will with work working would write wrong yes you your
access params default options string type object integer bool name exception attribute issue
expected actual maybe argument fixture none assertion false summary info status
""".split())
MAX_TERMS=32
ANCHOR_TRIES=8

def query_arc(query):
    q=query
    if query.startswith("{"):
        try:
            x=json.loads(query)
            if isinstance(x,dict):
                q=x.get("failure_excerpt","")
        except json.JSONDecodeError:
            pass
    return str(q)[:16384]

def lex(line):
    return {m.group().lower() for m in IDENT.finditer(line)}

def anchor_terms(query, source, ranked):
    q=query_arc(query)
    seen={}
    for m in IDENT.finditer(q):
        raw=m.group()
        key=raw.lower()
        if key in STOP:
            continue
        backtick = m.start()>0 and m.end()<len(q) and q[m.start()-1]==chr(96) and q[m.end()]==chr(96)
        code = "_" in raw or (raw[0].islower() and any(c.isupper() for c in raw[1:])) or backtick
        seen[key]=seen.get(key,False) or code
    lines=set().union(*(s.lines() for s in ranked))
    df=Counter()
    vocab=set(seen)
    matches={}
    for path,i in sorted(lines):
        line=source[path][i-1]
        clean=line.lstrip()
        terms=set() if not clean or clean.startswith(("#","//","/*","*")) else (lex(line)&vocab)
        df.update(terms)
        matches[path,i]=terms
    terms=sorted((t for t,c in df.items() if c*2<=len(lines)),key=lambda t:(df[t],not seen[t],t))[:MAX_TERMS]
    weights={t:1.0+math.log((len(lines)+1)/(df[t]+1)) for t in terms}
    strength={}
    for pos,matched in matches.items():
        # Stable across hash seeds: sum weights in a fixed order.
        active=sorted(matched&weights.keys())
        if len(active)>=2 or any(seen[t] for t in active):
            strength[pos]=math.fsum(weights[t] for t in active)
    return strength

def canonical(source, spans):
    return len(ENC.encode_ordinary(render(source,spans)))

def prefix(source,ranked,budget):
    """Original graph packer plus provenance. Rechecked against unmodified pack."""
    chosen, covered, paths, parents = [],set(),set(),[]
    for rank,span in enumerate(ranked):
        path,a,b=span
        if path not in paths and len(paths)>=16:
            continue
        if not 1<=a<=b<=len(source[path]):
            raise ValueError("invalid candidate range")
        while a<=b:
            if (path,a) in covered:
                a+=1
                continue
            end=a
            while end<b and (path,end+1) not in covered:
                end+=1
            lo,hi=a-1,end
            while lo<hi:
                mid=(lo+hi+1)//2
                if canonical(source,chosen+[Span(path,a,mid)])<=budget:
                    lo=mid
                else:
                    hi=mid-1
            if lo>=a:
                part=Span(path,a,lo)
                chosen.append(part)
                parents.append(rank)
                paths.add(path)
                covered.update(part.lines())
            a=end+1
    return chosen,parents

def candidate_window(parent, anchor, width):
    start=min(max(parent.start,anchor-width//2),parent.end-width+1)
    return Span(parent.file,start,start+width-1)

def widths(n):
    values = [n] if n else []
    while len(values)<ANCHOR_TRIES and values and values[-1]>1:
        values.append(max(1,values[-1]//2))
    if values and values[-1]!=1:
        values[-1]=1
    return values

def relocate(source, ranked, baseline, parents, strength, spend):
    spans=baseline.copy()
    covered=set().union(*(s.lines() for s in spans))
    counts=Counter()
    for i,(original,rank) in enumerate(zip(baseline,parents,strict=True)):
        p=ranked[rank]
        assert p.file==original.file and p.start<=original.start<=original.end<=p.end
        scores=[(n,strength.get((p.file,n),0.0)) for n in range(p.start,p.end+1)]
        best=max((v for _,v in scores),default=0)
        original_signal=max((v for n,v in scores if original.start<=n<=original.end),default=0)
        if not best:
            counts["no_anchor"]+=1
            continue
        if best<=original_signal:
            counts["no_signal_improvement"]+=1
            continue
        mid=(original.start+original.end)/2
        anchor=min((n for n,v in scores if v==best),key=lambda n:(abs(n-mid),n))
        other=covered-original.lines()
        winner=None
        for width in widths(original.end-original.start+1):
            new=candidate_window(p,anchor,width)
            if new.lines()&other or new==original:
                continue
            spans[i]=new
            if canonical(source,spans)<=spend:
                winner=new
                break
        if winner is None:
            counts["no_fit_or_overlap"]+=1
            spans[i]=original
            continue
        covered=other|winner.lines()
        counts["changed"]+=1
    assert canonical(source,spans)<=spend
    return spans,counts

def lexical_order(ranked, strength):
    # Cheap stable diagnostic: move only candidates with greater qualifying
    # line signal; no added source, AST, model or window relocation.
    def signal(s):
        return max((strength.get((s.file,n),0.0) for n in range(s.start,s.end+1)),default=0.0)
    return [s for index,s in sorted(enumerate(ranked),key=lambda item:(-signal(item[1]),item[0]))]
