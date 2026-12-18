"""Produce source-free case receipts and aggregate tables from the verified replay."""
import argparse,json,hashlib
from pathlib import Path

def dump(p,x):p.write_text(json.dumps(x,ensure_ascii=False,sort_keys=True,indent=2)+'\n')
def main():
    p=argparse.ArgumentParser();p.add_argument('verified',type=Path);p.add_argument('outdir',type=Path);a=p.parse_args();r=json.loads(a.verified.read_text());out=a.outdir;out.mkdir(exist_ok=True,parents=True)
    short=[]
    for row in r['rows']:
        paths=sorted({z['path'] for arm in row['arms'].values() for z in arm['support']}|{p for arm in row['arms'].values() for p,i in arm['hits']})
        ix=paths.index;arms={}
        for name,x in row['arms'].items():
            # Full rendered packet hashes allow replay verification; no third-party source text is saved.
            arms[name]=dict(tokens=x['tokens'],hash=x['render_sha256'],spans=[[ix(z['path']),z['start'],z['end']] for z in x['support']],hits=[[ix(p),i] for p,i in x['hits']],trimmed_gold=[[ix(p),i] for p,i in x['trimmed_gold_only']],complete=x['complete'])
        short.append(dict(id=row['id'],base=row['base'],gold_count=row['gold_count'],gold_stage=row['gold_stage'],query_sha256=row['query_sha256'],source_paths=paths,arms=arms,metrics=row['metrics']))
    (out/'case_receipts.jsonl').write_text(''.join(json.dumps(x,sort_keys=True,separators=(',',':'))+'\n' for x in short));dump(out/'summary.json',r['summary'])
if __name__=='__main__':main()
