"""Offline issue -> files -> declarations experiment. No task IDs or labels."""
import ast
from collections import Counter, defaultdict
from dataclasses import dataclass
import math
import re
import tiktoken

ENC = tiktoken.get_encoding("cl100k_base")
STOP = set("""the that this for and not are from have when was with can you use
would should could what does using get but its into they will there then has
which have here else return self true false none def import class any""".split())


def tokens(s):
    return len(ENC.encode_ordinary(s))


def physical_lines(text):
    """Like Rust str::lines: do not add a phantom line after the final LF."""
    parts=text.split("\n")
    result=[line.removesuffix("\r") for line in parts[:-1]]
    if parts[-1]:
        result.append(parts[-1])
    return result


def words(text):
    for token in re.findall(r"[a-zA-Z][a-zA-Z_0-9]*", text):
        raw = token.lower().strip("_")
        parts = re.sub(r"([a-z0-9])([A-Z])",r"\1_\2",token).lower().split("_")
        for term in dict.fromkeys([raw, *parts]):
            if len(term) >= 3 and term not in STOP:
                yield term


def distinct(seq):
    return list(dict.fromkeys(seq))


def fuse(lexical,dense):
    """Equal file RRF. A dozen dense hits in the same file get a single vote."""
    sums = Counter()
    for lane in lexical,dense:
        for k,f in enumerate(distinct(lane)[:64],1):
            sums[f] += 1/(60+k)
    return sorted(sums,key=lambda f:(-sums[f],f))


@dataclass(frozen=True)
class Ref:
    file: str
    start: int
    end: int
    name: str = ""

    @property
    def address(self):
        return f"{self.file}:{self.start}-{self.end}"


def declarations(path,lines):
    """Qualified complete definitions; duplicates cannot be selected by name."""
    refs = []
    def descend(tree,owner):
        for node in ast.iter_child_nodes(tree):
            branch=owner
            if isinstance(node,(ast.ClassDef,ast.FunctionDef,ast.AsyncFunctionDef)):
                branch=(*owner,node.name)
                start=min([node.lineno,*[d.lineno for d in node.decorator_list]])
                refs.append(Ref(path,start,node.end_lineno,".".join(branch)))
            descend(node,branch)
    try:
        descend(ast.parse("\n".join(lines)),())
    except SyntaxError:
        return []  # A file in an older Python dialect can still supply ranges.
    counts=Counter(r.name for r in refs)
    return [r for r in refs if counts[r.name]==1 and len(r.name)<=256]


def bm25(documents, query):
    if not documents:
        return []
    df = Counter()
    lengths = {}
    for key, terms in documents.items():
        df.update(terms.keys())
        lengths[key]=sum(terms.values())
    n=len(documents)
    avg=max(1,sum(lengths.values())/n)
    title=set(words(query.partition("\n")[0]))
    weights={w:(1+(w in title))*math.log(1+(n-df[w]+.5)/(df[w]+.5))
             for w in sorted(set(words(query))) if df[w]}
    def score(k):
        d=documents[k]
        norm=1.2*(.25+.75*lengths[k]/avg)
        return sum(weight*2.2*d[w]/(d[w]+norm)
                   for w,weight in weights.items() if w in d)
    ranked=[(k,score(k)) for k in documents]
    return [k for k,s in sorted(ranked,key=lambda p:-p[1]) if s>0]


class Library:
    """Benchmark-only ephemeral catalog of verified package files, not a new index."""
    def __init__(self,source):
        self.lines = source
        self.catalog = {}
        self.files = {}
        self.regions = {}
        for p,lines in sorted(source.items()):
            self.files[p]=Counter(words(p+"\n"+"\n".join(lines)))
            defs=declarations(p,lines)
            self.catalog[p]=defs
            # Fallback line windows include module statements and large declarations.
            windows=[Ref(p,i+1,min(i+32,len(lines))) for i in range(0,len(lines),32)]
            for ref in [*defs,*windows]:
                body="\n".join(lines[ref.start-1:ref.end])
                self.regions[ref]=Counter(words((ref.name+" ")*3+body))

    def rank_files(self,query):
        return bm25(self.files,query)

    def block(self,r):
        if r.file not in self.lines or not 1<=r.start<=r.end<=len(self.lines[r.file]):
            raise ValueError("invalid path or range")
        return r.address+"\n"+"\n".join(self.lines[r.file][r.start-1:r.end])


def verify(root,lib,ref):
    """For immutable, staged copies only. Never follow a link outside the fixture."""
    expected=lib.block(ref)
    p=root/ref.file
    if root.is_symlink() or p.resolve()!=p.absolute() or not p.is_relative_to(root) or not p.is_file():
        raise ValueError("file is missing, redirected or out of scope")
    if physical_lines(p.read_bytes().decode("utf8")) != lib.lines[ref.file]:
        raise ValueError("snapshot changed before read")
    return expected


def choose(lib,query,files,direct,cap,regions=None):
    """At most two local choices per shortlisted file. Protect one global direct hit."""
    if regions is None:
        regions=bm25(lib.regions,query)
    paths=distinct(files)[:6]
    by_file=defaultdict(list)
    terms=set(words(query))
    for r in regions:
        if r.file not in paths or len(by_file[r.file])>=2:
            continue
        # Prefer a complete declaration over an arbitrary window covering
        # the same evidence. Never promote an unrelated same-file symbol.
        matches=terms.intersection(lib.regions[r])
        exact=[d for d in lib.catalog[r.file] if d.start<=r.end and d.end>=r.start
               and d.end-d.start<=max(31,r.end-r.start)
               and matches.issubset(lib.regions[d])]
        best=min(exact,key=lambda d:d.end-d.start,default=r)
        if not any(x.start<=best.end and x.end>=best.start for x in by_file[r.file]):
            by_file[r.file].append(best)
    menu=[]
    refs=[]
    if direct:
        if tokens(lib.block(direct))>cap:
            return "",[]
        refs.append(direct)
        menu.append(f"{direct.address} direct")
        if tokens(menu[0])+tokens(lib.block(direct))>cap:
            return "",refs  # Only the global block fits. No visible directory.
    for level in (0,1):
        for p in paths:
            if p not in lib.lines:
                raise ValueError("foreign file")
            if len(by_file[p])<=level:
                continue
            r=by_file[p][level]
            if any(a.file==p and a.start<=r.end and a.end>=r.start for a in refs):
                continue
            candidate=(*menu,r.address+" "+(r.name or "lines"))
            size=tokens("\n".join(candidate))
            if size<=cap//5 and (not direct or size+tokens(lib.block(direct))<=cap):
                refs.append(r)
                menu=list(candidate)
    return "\n".join(menu),refs


def deliver(lib,menu,refs,cap,reader=None):
    """One output packet. Charge calls independently; never fuse across call boundaries."""
    room=cap-tokens(menu)
    fields=[]
    returned=[]
    for r in refs:
        block=lib.block(r)
        if tokens("\n\n".join([*fields,block])) > room:
            continue
        if reader and not reader(r,block):
            continue
        fields.append(block)
        returned.append(r)
    return "\n\n".join(fields),returned
