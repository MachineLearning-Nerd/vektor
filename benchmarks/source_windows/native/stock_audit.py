"""Summarize real local native runs without redistributing source, tokens, or model weights."""
import argparse, hashlib, json
from pathlib import Path

def digest(x):
    return hashlib.sha256(json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def summarize(row):
    return dict(tokens=row['tokens'],packet_sha256=row['packet_sha256'],
        blocks=len(row['blocks']),boundary_trimmed=len(row['boundary_trim']),
        source_mismatches=len(row['source_mismatch']),trace_grounded=len(row['trace']),
        trace_reported=row['trace_reported'],trace_sha256=digest(row['trace']))

def main():
    p=argparse.ArgumentParser();p.add_argument('raw',type=Path);p.add_argument('queries',type=Path);p.add_argument('out',type=Path);a=p.parse_args()
    rows=[]
    for q in json.loads(a.queries.read_text()):
        row=json.loads((a.raw/(q['id']+'.json')).read_text())
        assert q['base']==row['base'] and q['tree']==row['tree'] and row['trace_same_as_plain'] is True
        assert row['query_sha256']==hashlib.sha256(q['query'].encode('utf-8')).hexdigest()
        assert row['scope']==q['scope'] and row['index_summary']['failed']==0
        assert row['tokens']<=2000 and row['scoped']['tokens']<=2000
        rows.append(dict(id=q['id'],base=q['base'],tree=q['tree'],query_sha256=row['query_sha256'],
            scope=row['scope'],index_summary=row['index_summary'],indexed_paths=len(row['indexed_paths']),
            indexed_paths_sha256=digest(row['indexed_paths']),trace_same_as_plain=row['trace_same_as_plain'],
            stock=summarize(row),scoped=summarize(row['scoped'])))
    a.out.write_text(json.dumps(dict(rows=rows,queries_sha256=hashlib.sha256(a.queries.read_bytes()).hexdigest()),
                                ensure_ascii=False,indent=2)+'\n')

if __name__=='__main__':main()
