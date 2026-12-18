"""Produce Markdown tables from published source-free receipts; no source checkouts needed."""
import json
from pathlib import Path
D=Path(__file__).parent

def render(directory):
    summary=json.loads((directory/'summary.json').read_text());cases=[json.loads(s) for s in (directory/'case_receipts.jsonl').read_text().splitlines()]
    out=['| Arm | Exact lines | Any / complete cases | Actual rendered tokens (sum) | Added / lost vs stock | Cases better / tie / worse | Net-positive repos | Stock-complete cases lost |','|---|---:|---:|---:|---:|---:|---:|---:|']
    for name in ('stock','native_scope','scoped_postfilter','direct','mixed','common_stock','common_bm25'):
        v=summary[name]; wl=' / '.join(str(i) for i in v['wl'])
        out.append(f"| {name} | {v['lines']} | {v['any_cases']} / {v['complete']} | {v['tokens']:,} | {v['new_lines']} / {v['lost_lines']} | {wl} | {len(v['net_positive_projects'])} | {len(v['lost_full'])} |")
    out+=['','| Case | Gold | Stock | Scope | Direct | Mixed | Common native order | Common BM25 order | New / lost (direct) | New / lost (mixed) |','|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for c in cases:
        a=c['arms']
        def hits(n):return {tuple(i) for i in a[n]['hits']}
        st=hits('stock')
        def delta(n):return f'{len(hits(n)-st)} / {len(st-hits(n))}'
        out.append('| '+' | '.join(map(str,[c['id'],c['gold_count']]+[len(hits(n)) for n in ('stock','native_scope','direct','mixed','common_stock','common_bm25')]+[delta('direct'),delta('mixed')]))+' |')
    return '\n'.join(out)+'\n'
if __name__=='__main__':
    print(render(D),end='')
