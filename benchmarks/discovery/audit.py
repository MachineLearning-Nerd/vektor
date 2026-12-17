"""Independently replay physical coordinates and visible costs before scoring."""
from collections import Counter
import json
from itertools import chain, combinations, islice
from pathlib import Path
import tiktoken
from run import ARMS,BUDGETS,frozen
from stage import digest,inventory

ENC=tiktoken.get_encoding("cl100k_base")
if not __debug__:
    raise RuntimeError("Audit requires assertions")


def verify_task(case):
    root=Path("roots",case["id"])
    assert inventory(root)==case["inventory"]
    raw=json.loads(Path("runs",case["id"]+".json").read_text())
    assert raw["freeze"]==frozen() and raw["id"]==case["id"]
    assert len(raw["results"])==len(ARMS)*len(BUDGETS)
    sources={p.relative_to(root).as_posix():p.read_bytes() for p in root.rglob("*.py")}
    counts=Counter()
    for budget in BUDGETS:
        rows={x["arm"]:x for x in raw["results"] if x["cap"]==budget}
        assert set(rows)==set(ARMS)
        stock=rows["stock"]
        hybrid=rows["hybrid"]
        for arm,row in rows.items():
            counts["outcomes"]+=1
            refs=row["refs"]
            assert 0<=row["menu_tokens"]<=row["visible"]<=budget
            assert len({p for p,_,_ in refs})<=10 and set(row["files"])<=sources.keys()
            rendered=[]
            for f,a,b in refs:
                data=sources[f]
                # Independent byte count, not the implementation's split.
                n=data.count(b"\n")+int(bool(data) and not data.endswith(b"\n"))
                assert 1<=a<=b<=n,(case["id"],arm,f,a,b,n)
                body=b"\n".join(data.replace(b"\r\n",b"\n").split(b"\n")[a-1:b])
                rendered.append(f"{f}:{a}-{b}\n"+body.decode("utf8"))
                counts["citations"]+=1
            if arm=="stock":
                # Stock tree-sitter blocks may trim boundary indentation while
                # range chunks preserve it. Find the exact recorded byte hash.
                variants=[]
                for block in rendered:
                    header,body=block.split("\n",1)
                    trimmed=header+"\n"+body.strip(" \t")
                    variants.append([trimmed] if trimmed==block else [trimmed,block])
                variable=[i for i,opts in enumerate(variants) if len(opts)>1]
                choices=chain.from_iterable(combinations(variable,k) for k in range(len(variable)+1))
                for kept in islice(choices,4096):
                    stock_text="\n\n".join(opts[int(i in kept)] for i,opts in enumerate(variants))
                    if digest(stock_text)==row["source_sha"]:
                        break
                else:
                    raise ValueError("unreplayable stock body")
                assert len(ENC.encode_ordinary(stock_text))==row["visible"]
                assert row["menu_tokens"]==0
                counts["replayed_packets"]+=1
                continue
            if arm=="slack":
                assert row["source_sha"]==stock["source_sha"]
                assert refs[:len(stock["refs"])]==stock["refs"]
                assert len(stock["refs"])<=len(refs)<=len(stock["refs"])+1
                extra="\n\n".join(rendered[len(stock["refs"]):])
                assert digest(extra)==row["extra_sha"]
                assert stock["visible"]+row["menu_tokens"]+len(ENC.encode_ordinary(extra))==row["visible"]
                counts["preserved_stock"]+=1
                continue
            if arm=="fusion":
                assert refs[:1]==hybrid["refs"][:1]
                counts["protected_pairs"]+=1
            text="\n\n".join(rendered)
            assert digest(text)==row["source_sha"]
            assert len(ENC.encode_ordinary(text))+row["menu_tokens"]==row["visible"]
            counts["replayed_packets"]+=1
    return counts


if __name__=="__main__":
    total=Counter()
    for case in json.loads(Path("cases.json").read_text()):
        total.update(verify_task(case))
    print(json.dumps(total, sort_keys=True))
