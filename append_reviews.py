import sys,csv,hashlib
sys.path.insert(0,'/workspace/cruise_monitor')
from ingest import *
def key(r): return (r['ship'], r['review_date'], r['review_text'][:60])
def append(rows):
    ex=list(csv.DictReader(open('/workspace/cruise_monitor/reviews.csv',encoding='utf-8-sig')))
    seen=set(key(r) for r in ex)
    new=[]
    for r in rows:
        k=key(r)
        if k in seen: continue
        seen.add(k); new.append(r)
    with open('/workspace/cruise_monitor/reviews.csv','a',encoding='utf-8-sig',newline='') as fh:
        w=csv.DictWriter(fh,fieldnames=COLS,extrasaction='ignore'); w.writerows(new)
    return len(new), len(ex)+len(new)
