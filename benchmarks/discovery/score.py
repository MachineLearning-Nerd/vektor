"""Post-freeze evaluator. Never imported by the retriever."""
from collections import Counter
import json
from pathlib import Path
import re
from statistics import mean
import sys
from run import ARMS,BUDGETS,frozen
from discovery import physical_lines
from stage import digest,inventory,select,source


def normalized(s):
    return " ".join(s.strip().strip("`").split())


def supplied(query):
    seen=set()
    for line in query.split("\n"):
        seen.add(normalized(line))
        # Markdown quoting, doctest prompts, traceback gutters, and line numbers.
        code=re.sub(r"^\s*(?:(?:>>>|>|\||\+|\.\.\.|E\s{2,})\s*)+","",line)
        code=re.sub(r"^\s*\d+\s*(?:[|:)]\s*|\s+)","",code)
        seen.add(normalized(code))
    return seen


def gold(diff,query,lines):
    shown=supplied(query)
    targets=set()
    changed=set()
    outside=set()
    stats=Counter()
    f=None
    old=0
    remaining=0
    for s in diff.split("\n"):
        s=s.removesuffix("\r")
        if s.startswith("diff --git "):
            if remaining:
                raise ValueError("truncated preimage")
            f=None
        elif not remaining and s.startswith("--- "):
            f=s[4:].removeprefix("a/")
            if f in lines:
                targets.add(f)
            else:
                outside.add(f)
        elif s.startswith("@@ "):
            m=re.match(r"@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@",s)
            if f is None or not m or remaining:
                raise ValueError("unsupported patch header")
            old,remaining=int(m[1]),int(m[2] or "1")
        elif remaining and s.startswith((" ","-")):
            if s.startswith("-"):
                stats["removed"]+=1
                if f not in lines:
                    stats["out_of_scope"]+=1
                elif old<1 or old>len(lines[f]) or lines[f][old-1]!=s[1:]:
                    raise ValueError("preimage and snapshot differ")
                elif not normalized(s[1:]):
                    stats["blank"]+=1
                elif normalized(s[1:]) in shown:
                    stats["shown"]+=1
                else:
                    changed.add((f,old))
            old+=1
            remaining-=1
    if remaining:
        raise ValueError("incomplete preimage")
    stats.update(files_outside=len(outside),pure_insertion=int(not stats["removed"]))
    return targets,changed,stats


def summarize(rows):
    for budget in BUDGETS:
        print("cap",budget)
        print("arm,macro_recall,macro_precision,gains_repos,pooled_hits,needed,first5,first20,"
              "read_files,target_files,tasks_up,tasks_down,citations,visible,requests,replies,calls,reads,median_modeled_ms")
        from statistics import median
        for arm in ARMS:
            data=[r for r in rows if r["arm"]==arm and r["cap"]==budget]
            byid={r["id"]:r for r in rows if r["arm"]=="stock" and r["cap"]==budget}
            assert len(data)==len(byid)==12
            def macro(key,denominator):
                groups={}
                for r in data:
                    if not r["needed"]:
                        continue
                    groups.setdefault(r["repo"],[]).append(r[key]/max(1,r[denominator]))
                return {p:mean(scores) for p,scores in groups.items()}
            recall=macro("hits","needed")
            precision=macro("hits","returned")
            ref={r["id"]:r for r in rows if r["arm"]=="hybrid" and r["cap"]==budget}
            up=sum(r["hits"]>byid[r["id"]]["hits"] for r in data)
            down=sum(r["hits"]<byid[r["id"]]["hits"] for r in data)
            wins=sum(mean((r["hits"]-ref[r["id"]]["hits"])/r["needed"]
                          for r in data if r["repo"]==repo and r["needed"])>0 for repo in recall)
            print(arm,round(mean(recall.values())*100,2),round(mean(precision.values())*100,3),
                  wins,*[sum(r[k] for r in data) for k in
                  ("hits","needed","first5","first20","read_files","target_files")],
                  up,down,*[sum(r[k] for r in data) for k in
                  ("citations","visible","requests","replies","calls","reads")],
                  round(median(r["ms"] for r in data)),sep=",")


def evaluate():
    manifest=frozen()
    cases=json.loads(Path("cases.json").read_text())
    queries={t["id"]:t["query"] for t in select()}
    runs={}
    binaries=set()
    for case in cases:
        t=case["id"]
        run=json.loads(Path("runs",t+".json").read_text())
        pairs={(r["cap"],r["arm"]) for r in run["results"]}
        if (run["freeze"]!=manifest or run["id"]!=t or digest(queries[t])!=case["query_sha"]
                or pairs!={(b,a) for a in ARMS for b in BUDGETS}
                or len(run["results"])!=len(pairs)):
            raise ValueError("unfrozen or incomplete capture")
        runs[t]=run
        binaries.add(run["binary"])
    if len(binaries)!=1:
        raise ValueError("binary drift")
    print("binary",binaries.pop())
    # Selection restricted before reading any patch. Never inspect reserved labels.
    ids=",".join("'"+t+"'" for t in runs)
    patches=dict(source().filter("instance_id IN ("+ids+")").project("instance_id,patch").fetchall())
    rows=[]
    for case in cases:
        t=case["id"]
        root=Path("roots",t)
        if inventory(root)!=case["inventory"]:
            raise ValueError("staged tree drift")
        lines={p.relative_to(root).as_posix():physical_lines(p.read_bytes().decode("utf8"))
               for p in root.rglob("*.py")}
        targets,needed,stats=gold(patches[t],queries[t],lines)
        print(t,len(targets),len(needed),dict(stats))
        for r in runs[t]["results"]:
            if r["visible"]>r["cap"]:
                raise ValueError("budget")
            returned=set()
            for f,a,b in r["refs"]:
                if f not in lines or not 1<=a<=b<=len(lines[f]):
                    raise ValueError("bad citation")
                returned.update((f,i) for i in range(a,b+1) if lines[f][i-1].strip())
            cost=Counter(r["cost"])
            rows.append(dict(id=t,repo=case["repo"],arm=r["arm"],cap=r["cap"],
                hits=len(needed&returned),needed=len(needed),returned=len(returned),
                first5=len(targets.intersection(r["files"][:5])),
                first20=len(targets.intersection(r["files"][:20])),
                read_files=len(targets.intersection(x[0] for x in r["refs"])),
                target_files=len(targets),citations=len(r["refs"]),
                visible=r["visible"],menu=r["menu_tokens"],requests=cost["request_tokens"],
                replies=cost["reply_tokens"],calls=cost["calls"],reads=cost["range_reads"],
                exact=cost["symbols"],abstained=sum(cost[k] for k in
                    ("not_found","ambiguous","over_budget")),ms=r["modeled_ms"]))
    return rows


if __name__=="__main__":
    rows=evaluate()
    summarize(rows)
    if len(sys.argv)>1:
        import csv
        with Path(sys.argv[1]).open("x",newline="") as f:
            writer=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
