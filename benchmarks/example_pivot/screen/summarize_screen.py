#!/usr/bin/env python3
import json,sys
from collections import Counter
def summarize(rows):
    s={}
    s['native_stock']=dict(gold=sum(r['gold'] for r in rows),lines=sum(r['arms']['stock']['hit_count'] for r in rows),complete=sum(r['arms']['stock']['complete'] for r in rows),any=sum(r['arms']['stock']['any'] for r in rows),tokens=sum(r['arms']['stock']['tokens'] for r in rows),query_tokens=sum(r['neutral_query_tokens'] for r in rows),native_rendered_tokens=sum(r['stock_native_tokens'] for r in rows),unaligned_blocks=sum(r['arms']['stock']['unaligned_blocks'] for r in rows))
    for m in ['pivot','lexical','example-only','matched-no-follow']:
        arms=[r['arms'][m] for r in rows]
        def counts(k):return dict(lines=sum(a[k]['hit_count'] for a in arms),complete=sum(a[k]['complete'] for a in arms),any=sum(a[k]['any'] for a in arms),tokens=sum(a[k]['tokens'] for a in arms),unaligned_blocks=sum(a[k]['unaligned_blocks'] for a in arms))
        def wtl(field,control='stock'):
            out={'wins':0,'ties':0,'losses':0}
            for r in rows:
                other=r['arms'][control] if control=='stock' else r['arms'][control]['served']
                diff=int(r['arms'][m]['served'][field])-int(other[field])
                out['wins' if diff>0 else 'losses' if diff<0 else 'ties']+=1
            return out
        lost=sum(len({tuple(x) for x in r['arms']['stock']['hits']}-{tuple(x) for x in r['arms'][m]['served']['hits']}) for r in rows)
        gained=sum(len({tuple(x) for x in r['arms'][m]['served']['hits']}-{tuple(x) for x in r['arms']['stock']['hits']}) for r in rows)
        s[m]=dict(lost_vs_stock=lost,gained_vs_stock=gained,statuses=dict(Counter(a['status'] for a in arms)),fallback_n=sum(a['fallback'] for a in arms),attempt_tokens=sum(a['attempt_receipt_tokens'] for a in arms),direct=counts('direct'),served=counts('served'),neutral_query_tokens=sum(r['neutral_query_tokens'] for r in rows),lines_vs_stock=wtl('hit_count'),complete_vs_stock=wtl('complete'),lines_vs_lexical=wtl('hit_count','lexical'),complete_vs_lexical=wtl('complete','lexical'),lines_vs_no_follow=wtl('hit_count','matched-no-follow'))
    return s
if __name__=='__main__':print(json.dumps(summarize(json.load(open(sys.argv[1]))['rows']),indent=2))
