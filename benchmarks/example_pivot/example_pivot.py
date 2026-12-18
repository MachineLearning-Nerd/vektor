#!/usr/bin/env python3
"""Offline Python behavior→example→source experiment. Public, frozen fixtures only."""
import argparse
import ast
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
from collections import Counter
from contextlib import ExitStack

MAX_FILE = 256 * 1024
MAX_EXAMPLES_BYTES = 32 * 1024 * 1024
MAX_EXAMPLES = 30000
STOP = set("a an and are as at be been being by can does for from had has have how i if in into is it its of on or not that the their this to was we when which with would should using use returns return test tests error issue expected actual instead".split())
SKIPPED = {"node_modules","vendor","third_party","target","dist","build","generated","venv","__pycache__"}
SECRET = re.compile(r"(?i)(-----BEGIN [^\r\n]*PRIVATE KEY|(?:AKIA|ASIA|AROA|AIDA|AIPA|ANPA|ANVA|APKA)[A-Z0-9]{16}|gh[pousr]_[A-Z0-9_]{36,}|github_pat_|xox[baprs]-|eyJ[\w-]+\.[\w-]+\.[\w-]+|AIza[\w-]{35}|(?:sk|rk|pk)_(?:live|test)_[a-z0-9]{16,}|sk-(?:proj-)?[a-z0-9_-]{20,}|(?:token|secret|key|password|passwd|pwd|credential|auth)\s*[:=]\s*[\"']?[^\s'\"]{16,})")
DECLS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def canonical(packet):
    return json.dumps(packet, ensure_ascii=False, separators=(",", ":"))


def miss(reason):
    return {"status":reason,"fallback":True,"blocks":[]}


def words(s):
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w)>1 and w not in STOP}


def allowed(path):
    p = PurePosixPath(path)
    return (not p.is_absolute() and bool(p.parts) and all(
        x not in {"..","."} and not x.startswith(".") and x.lower() not in SKIPPED
        and all(ord(c)>=32 and ord(c)!=127 for c in x) for x in p.parts)
        and not re.search(r"(?i)(password|passwd|credential|private[_-]?key|secret)",path)
        and p.suffix.lower() in {".py",".md",".rst"})


def physical_lines(text):
    # Match the parser’s CR/LF/CRLF line boundaries; str.splitlines also treats
    # Unicode separators inside string literals as source lines.
    return re.findall(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$",text)


def example(path):
    p = PurePosixPath(path)
    return p.suffix.lower() in {".md",".rst"} or (p.suffix==".py" and
        (any(x.lower() in {"test","tests","examples"} for x in p.parts[:-1]) or
         p.stem.startswith("test_") or p.stem.endswith("_test")))


class Store:
    """No imports from fixtures; no symlink traversal, executables or special files."""
    def __init__(self, root, expected_head=None):
        self.root = Path(root).absolute()
        if self.root.resolve(strict=True) != self.root:
            raise ValueError("symlink root")
        self.expected_head=expected_head
        self.tracked=self.pin() if expected_head else None
        self.paths = self.list_paths()
        self.cache = {}

    def pin(self):
        if not re.fullmatch(r"[0-9a-f]{40}",self.expected_head):raise ValueError("invalid pin")
        def git(*args):
            out=subprocess.run(["git","-c","core.fsmonitor=false","-c","core.untrackedCache=false",
                                *args],cwd=self.root,capture_output=True,timeout=30,check=True)
            return out.stdout
        if (Path(os.fsdecode(git("rev-parse","--show-toplevel").rstrip(b"\n"))).resolve()!=self.root
            or git("rev-parse","HEAD").decode().strip()!=self.expected_head
            or git("status","--porcelain=v1","--untracked-files=normal","--ignore-submodules=none")):
            raise ValueError("stale or dirty checkout")
        entries=git("ls-files","--stage","-z").decode("utf-8").split("\0")
        return {x.split("\t",1)[1] for x in entries if x.startswith(("100644 ","100755 "))}

    def list_paths(self):
        cmd = ["rg","--no-config","--no-require-git","--files","--null"]
        if (self.root/".vektorignore").exists():
            # Custom ignore file semantics are not implemented by this experiment.
            raise ValueError("unsupported custom ignore")
        out = subprocess.run(cmd,cwd=self.root,capture_output=True,timeout=25,check=False)
        if out.returncode not in (0,1) or out.stderr:
            raise ValueError("incomplete fixture manifest")
        paths={p for p in out.stdout.decode("utf-8").split("\0") if p and allowed(p)}
        return paths if self.tracked is None else paths & self.tracked

    def read(self,path,refresh=False):
        if not refresh and path in self.cache:
            return self.cache[path]
        if path not in self.paths:
            return None
        flags=os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC
        with ExitStack() as stack:
            def op(name,fl,at=None):
                fd=os.open(name,fl,dir_fd=at); stack.callback(os.close,fd); return fd
            fd=op(self.root,flags|os.O_DIRECTORY)
            pp=PurePosixPath(path).parts
            try:
                for d in pp[:-1]:
                    fd=op(d,flags|os.O_DIRECTORY,fd)
                f=op(pp[-1],flags|os.O_NONBLOCK,fd)
            except OSError:
                return None
            st=os.fstat(f)
            if not stat.S_ISREG(st.st_mode) or st.st_size>MAX_FILE:
                return None
            with os.fdopen(os.dup(f),"rb") as stream:
                raw=stream.read(MAX_FILE+1)
        try:
            txt=raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
        if len(raw)>MAX_FILE or "\x00" in txt or SECRET.search(txt):
            return None
        rec=(hashlib.sha256(raw).hexdigest(),txt)
        if not refresh:
            self.cache[path]=rec
        return rec

    def unchanged(self,paths):
        # Recheck visibility and content of every file used for the winning edge.
        if self.expected_head and self.pin()!=self.tracked:return False
        current=self.list_paths()
        return all(p in current and self.read(p,True)==self.cache.get(p) for p in paths)


def examples(store):
    out=[]; scanned=0
    for path in sorted(p for p in store.paths if example(p)):
        rec=store.read(path)
        if not rec: continue
        txt=rec[1]; scanned+=len(txt.encode())
        if scanned>MAX_EXAMPLES_BYTES: raise ValueError("fixture too large")
        lines=physical_lines(txt)
        if path.endswith(".py"):
            try: tree=ast.parse(txt)
            except (ValueError,SyntaxError,RecursionError): continue
            for n in ast.walk(tree):
                if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and (n.name.startswith("test") or "examples" in path.split("/")):
                    # Rank and inspect the same bounded beginning of this test.
                    end=min(n.end_lineno,n.lineno+23)
                    out.append((path,n.lineno,end,words(" ".join(lines[n.lineno-1:end])),n,tree))
        else:
            for i in range(0,len(lines),8):
                end=min(i+12,len(lines)); excerpt="".join(lines[i:end])
                if "(" in excerpt:
                    out.append((path,i+1,end,words(excerpt),None,None))
        if len(out)>MAX_EXAMPLES: raise ValueError("fixture too large")
    return out


def rank(rows,query,store=None,lexical=False):
    q=words(query)
    if not q: return []
    df=Counter(t for row in rows for t in row[3]&q)
    def score(row):
        match=row[3]&q
        if len(match)<min(2,len(q)): return 0
        return sum(math.log(1+(len(rows)-df[t]+0.5)/(df[t]+0.5)) for t in sorted(match))/math.sqrt(1+len(row[3])/32)
    if lexical:
        # An actual scoped ripgrep literal-substring control (also matches snake_case). Feed the identical
        # eligible windows as one line each, and rank only by matched count.
        flat=[]; by_path={}
        for path,start,end,*_ in rows:
            if path not in by_path:by_path[path]=physical_lines(store.cache[path][1])
            data=by_path[path][start-1:end]
            flat.append(" ".join(x.rstrip("\r\n") for x in data))
        args=["rg","--no-config","--color=never","--no-filename","-n","-o","-i","-F"]
        for t in sorted(q):args.extend(["-e",t])
        rg=subprocess.run([*args,"-"],input="\n".join(flat).encode(),capture_output=True,timeout=15)
        if rg.returncode not in (0,1):raise ValueError("lexical control failed")
        cnt=Counter(int(s.split(b":",1)[0])-1 for s in rg.stdout.splitlines())
        scored=[(cnt[i],r) for i,r in enumerate(rows)]
    else:
        scored=[(score(r),r) for r in rows]
    ranked=sorted((e for e in scored if e[0]>0),key=lambda e:(-e[0],e[1][:3]))
    selected=[]
    for _,r in ranked:
        if any(r[0]==z[0] and r[1]<=z[2] and z[1]<=r[2] for z in selected):continue
        selected.append(r)
        if len(selected)==2: break
    return selected


def dotted(expr):
    if isinstance(expr,ast.Name): return expr.id
    if isinstance(expr,ast.Attribute):
        b=dotted(expr.value)
        return b+"."+expr.attr if b else None
    return None


def imports(body):
    """Only unconditional direct imports; reject conflicting bindings conservatively."""
    named={}
    for node in body:
        if isinstance(node,(ast.Import,ast.ImportFrom)):
            if isinstance(node,ast.ImportFrom) and (node.level or not node.module): continue
            for a in node.names:
                if a.name=="*":return {}
                if isinstance(node,ast.Import):
                    bound=a.asname or a.name.split(".")[0]; target=a.name if a.asname else bound
                else:
                    bound=a.asname or a.name; target=node.module+"."+a.name
                named[bound]=target if bound not in named or named[bound]==target else None
    return named


def invalid_names(tree,permitted):
    bad=set()
    for n in ast.walk(tree):
        if isinstance(n,ast.Name) and isinstance(n.ctx,(ast.Store,ast.Del)):bad.add(n.id)
        if isinstance(n,ast.arg):bad.add(n.arg)
        if isinstance(n,DECLS):bad.add(n.name)
        if isinstance(n,ast.ExceptHandler) and n.name:bad.add(n.name)
        if isinstance(n,(ast.Import,ast.ImportFrom)) and id(n) not in permitted:
            bad.update(a.asname or a.name.split(".")[0] for a in n.names)
        if isinstance(n,(ast.MatchAs,ast.MatchStar)) and n.name:bad.add(n.name)
    return bad


def calls(store,row):
    path,start,end,_,func,tree=row
    lines=physical_lines(store.cache[path][1])
    if func is not None:
        # Direct calls only, with module-level binding; ambiguity (including shadowing) skips it.
        bindings=imports(tree.body)
        bad=invalid_names(tree,{id(n) for n in tree.body})
        for n in ast.walk(func):
            if isinstance(n,ast.Call) and n.end_lineno<=end:
                name=dotted(n.func)
                if name:
                    h,*tail=name.split(".")
                    if bindings.get(h) and h not in bad:yield ".".join([bindings[h],*tail])
    else:
        # AST expression, not a regex over prose. Support literal module-qualified
        # examples and imports in the same window; never infer an instance receiver.
        bindings={}; shadowed=set()
        expressions=[]
        for line in lines[start-1:end]:
            code=re.sub(r"^\s*(?:>>>\s*)?","",line).strip()
            try: tree=ast.parse(code)
            except (SyntaxError,ValueError):continue
            for h,t in imports(tree.body).items():
                if h in bindings and bindings[h]!=t: shadowed.add(h)
                bindings[h]=t
            shadowed.update(invalid_names(tree,{id(n) for n in tree.body}))
            expressions.extend(dotted(n.func) for n in ast.walk(tree) if isinstance(n,ast.Call))
        for name in expressions:
            if not name:continue
            h,*tail=name.split(".")
            if h in shadowed:continue
            if h in bindings and bindings[h]:yield ".".join([bindings[h],*tail])
            elif tail: yield name


def module_paths(store,module):
    if not module or not all(x.isidentifier() for x in module.split(".")):return []
    s=module.replace(".","/")
    return [p for prefix in ("","src/") for f in (s+".py",s+"/__init__.py")
            if (p:=prefix+f) in store.paths and not example(p)]


def resolve(store,target,hop=True):
    if "." not in target:return None
    module,name=target.rsplit(".",1)
    paths=module_paths(store,module)
    if len(paths)!=1:return None
    p=paths[0]; rec=store.read(p)
    if not rec:return None
    try:t=ast.parse(rec[1])
    except (SyntaxError,ValueError,RecursionError):return None
    defs=[n for n in t.body if isinstance(n,DECLS) and n.name==name]
    # Reject runtime assignment, conditional definitions, import aliases competing with target.
    binds=[]; wildcard=False
    for top in t.body:
        if isinstance(top,DECLS):
            binds.extend([top] if top.name==name else []);continue
        for n in ast.walk(top):
            if isinstance(n,DECLS) and n.name==name:binds.append(n)
            if isinstance(n,ast.Name) and n.id==name and isinstance(n.ctx,(ast.Store,ast.Del)):binds.append(n)
            if isinstance(n,(ast.ImportFrom,ast.Import)):
                wildcard=wildcard or any(a.name=="*" for a in n.names)
                if any((a.asname or a.name.split(".")[0])==name for a in n.names): binds.append(n)
    if wildcard or len(binds)!=1:return None
    if len(defs)==1:
        n=defs[0]; start=min([n.lineno]+[a.lineno for a in n.decorator_list])
        return (p,start,n.end_lineno),(p,)
    if not hop or not isinstance(binds[0],ast.ImportFrom) or binds[0] not in t.body:return None
    n=binds[0]; dest=n.module or ""
    if n.level:
        pkg=module.split(".") if p.endswith("/__init__.py") else module.split(".")[:-1]
        if n.level>len(pkg):return None
        dest=".".join(pkg[:len(pkg)-n.level+1]+([dest] if dest else []))
    for a in n.names:
        if (a.asname or a.name)==name:
            found=resolve(store,dest+"."+a.name,False)
            if found:return found[0],(p,*found[1])
    return None


def emit_block(store,span,query,limit,token_limit=None,encoder=None):
    p,lo,hi=span; lines=physical_lines(store.cache[p][1])
    # A single contiguous exact span, at most 24 lines. Select a behavior-matched
    # line within longer definitions, otherwise prefer the declaration.
    i=max(range(lo,hi+1),key=lambda n:len(words(lines[n-1])&words(query)))
    a=max(lo,min(i-5,hi-23)); b=min(hi,a+23)
    while a<=b:
        block={"path":p,"start":a,"end":b,"sha256":store.cache[p][0],"text":"".join(lines[a-1:b])}
        packet={"status":"ok","fallback":False,"blocks":[block]}
        rendered=canonical(packet)+"\n"
        if (len(rendered.encode())<=limit and
            (token_limit is None or len(encoder.encode_ordinary(rendered))<=token_limit)):
            return packet
        if i-a>b-i: a+=1
        else:b-=1
    return miss("budget")


def run(root,query,mode,limit,expected_head=None,token_limit=None,encoder=None):
    store=Store(root,expected_head); rows=rank(examples(store),query,store,lexical=mode=="lexical")
    if not rows:return miss("no_example")
    hits={}; used={r[0] for r in rows}
    for row in rows:
        for target in sorted(set(calls(store,row))):
            edge=resolve(store,target)
            if edge:
                span,via=edge; hits.setdefault(span,row); used.update(via)
    if mode=="example-only":
        # When a unique edge exists, the control shows the *same supporting*
        # example, even if it was ranked second. Otherwise show the first
        # fetched example as a standalone baseline, without inferring an edge.
        r=next(iter(hits.values())) if len(hits)==1 else rows[0]
        span=r[:3]
    else:
        if len(hits)!=1:return miss("ambiguous" if hits else "no_verified_target")
        span=next(iter(hits))
    if not store.unchanged(used):return miss("stale")
    return emit_block(store,span,query,limit,token_limit,encoder)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo",required=True); parser.add_argument("--query",required=True)
    parser.add_argument("--mode",choices=["pivot","example-only","lexical"],default="pivot")
    parser.add_argument("--max-bytes",type=int,help="hard UTF-8 envelope cap (default: 1950 bytes or 65536 with token budget)")
    parser.add_argument("--expected-head",help="require a clean, tracked, SHA-pinned git checkout")
    parser.add_argument("--token-budget",type=int,help="price full rendered JSON and final LF with local cl100k_base (optional tiktoken dependency)")
    a=parser.parse_args()
    enc=None
    if a.token_budget is not None:
        if not 100<=a.token_budget<=8000:parser.error("--token-budget must be in [100,8000]")
        try:
            import tiktoken
            enc=tiktoken.get_encoding("cl100k_base")
        except Exception:parser.error("cl100k_base encoder unavailable; install and cache it before running")
    if a.max_bytes is None:a.max_bytes=65536 if enc is not None else 1950
    if not 128<=a.max_bytes<=65536:parser.error("--max-bytes must be in [128, 65536]")
    try:result=run(a.repo,a.query,a.mode,a.max_bytes,a.expected_head,a.token_budget,enc)
    except (OSError,ValueError,subprocess.SubprocessError,RecursionError):result=miss("unavailable")
    print(canonical(result))

if __name__=="__main__":main()
