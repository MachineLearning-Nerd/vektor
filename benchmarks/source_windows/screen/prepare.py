"""Materialize only the frozen revision: no fix commits, project imports, or test execution."""
import argparse, hashlib, json, subprocess
from pathlib import Path

QUERIES_SHA='d830067880ae2ec1d17dbc8a823d82f613564b740db369ed81d0089385a5a59f'

def run(root,*args):
    return subprocess.check_output(["git","-C",str(root),*args],text=True).strip()
def main():
    p=argparse.ArgumentParser();p.add_argument('--snapshots',type=Path,required=True);p.add_argument('--queries',type=Path,default=Path(__file__).with_name('queries.json'));a=p.parse_args()
    b=a.queries.read_bytes()
    if hashlib.sha256(b).hexdigest()!=QUERIES_SHA:raise ValueError('unrecognized queries')
    for q in json.loads(b):
        root=a.snapshots/q['id']
        if not root.exists():
            root.mkdir(parents=True);run(root,'init','-q')
            run(root,'fetch','-q','--no-tags','--depth=1','https://github.com/'+q['project']+'.git',q['base'])
            run(root,'checkout','-q','--detach',q['base'])
        if (run(root,'rev-parse','HEAD')!=q['base'] or run(root,'rev-parse','HEAD^{tree}')!=q['tree'] or run(root,'status','--porcelain')):
            raise ValueError('wrong or dirty snapshot: '+q['id'])
if __name__=='__main__':main()
