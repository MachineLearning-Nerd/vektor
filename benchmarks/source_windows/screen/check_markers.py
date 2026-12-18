"""Recompute old-source markers in independent grader checkouts, not the retrieval trees."""
import argparse
import json
import re
import subprocess
from pathlib import Path

def git(path,*args):
    return subprocess.check_output(['git','-C',str(path),*args]).decode()

def verify(q,g,root):
    if git(root,'rev-parse',q['base']+'^{tree}').strip()!=q['tree']:
        raise ValueError('base tree mismatch')
    marked={}
    for path in git(root,'diff','--name-only',q['base'],g['fix'],'--',q['scope']).splitlines():
        if not path.endswith('.py'):
            continue
        diff=git(root,'diff','--no-ext-diff','-U0',q['base'],g['fix'],'--',path)
        if re.search(r'^new file mode ',diff,re.M): # entirely new content is absent at base
            continue
        lines=git(root,'show',q['base']+':'+path).split('\n')
        positions=set()
        for old,count in re.findall(r'^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@',diff,re.M):
            for n in range(int(old),int(old)+int(count or 1)):
                if lines[n-1].strip() and not lines[n-1].lstrip().startswith('#'):
                    positions.add(n)
        if positions:
            marked[path]=sorted(positions)
    if marked!=g['gold']:
        raise ValueError('marker mismatch: '+q['id'])
    return sum(map(len,marked.values()))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('grader_checkouts',type=Path,help='One full Git checkout per case ID with base and fix objects, separate from retrieval checkouts.')
    p.add_argument('--screen',type=Path,default=Path(__file__).parent)
    a=p.parse_args()
    qs=json.loads((a.screen/'queries.json').read_text())
    gs=json.loads((a.screen/'anchors.json').read_text())
    if [q['id'] for q in qs]!=[g['id'] for g in gs]:
        raise ValueError('manifest ID mismatch')
    print('verified',len(qs),'cases,',sum(verify(q,g,a.grader_checkouts/q['id']) for q,g in zip(qs,gs)),'old-source lines')
if __name__=='__main__':
    main()
