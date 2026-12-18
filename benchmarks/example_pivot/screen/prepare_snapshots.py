#!/usr/bin/env python3
"""Networked setup only; retrieval and scoring are entirely offline after checkout."""
import argparse, json, subprocess
from pathlib import Path

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--panel',type=Path,required=True)
    p.add_argument('--snapshots',type=Path,required=True)
    p.add_argument('--mirrors',type=Path,help='Existing local clones named after the project')
    a=p.parse_args()
    for x in json.loads((a.panel/'queries.json').read_text()):
        root=a.snapshots/x['id'];root.mkdir(parents=True,exist_ok=True)
        def git(*args):return subprocess.check_output(['git','-C',str(root),*args])
        src=(a.mirrors/x['project'].split('/')[-1]).resolve().as_uri() if a.mirrors else 'https://github.com/'+x['project']+'.git'
        if not (root/'.git').is_dir():
            if any(root.iterdir()):raise RuntimeError('not empty: '+str(root))
            git('init','-q');git('fetch','--no-tags','--depth','1',src,x['base']);git('checkout','-q','--detach','FETCH_HEAD')
        assert git('rev-parse','HEAD').decode().strip()==x['base']
        assert git('rev-parse','HEAD^{tree}').decode().strip()==x['tree']
        assert not git('status','--porcelain').strip()
if __name__=='__main__':main()
