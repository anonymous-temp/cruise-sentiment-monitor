#!/usr/bin/env python3
import csv, json, math, os, sys, time, random
sys.path.insert(0, '/workspace/cruise_monitor')
import api_ingest as A
from append_reviews import append

SHIPS = A.SHIPS
meta_all = A.load_ship_meta()
comp = [m for m in meta_all if m['brand_key'] not in ('C', None)]
cent = [m for m in meta_all if m['brand_key'] == 'C' and m['name'] != '世纪之星']
# skip Century 2 pages: refresh first 5 pages only
ORDER = [m for m in comp]
summary = {}
A.log('START ctrip_collect_1306 competitors=%d century=%d' % (len(comp), len(cent)))

def fetch_one(name, sid, page, reuse, tag=''):
    fname = name + tag
    path = A.page_path(fname, page)
    d = A.load_ok(path) if reuse else None
    if d is None:
        last = None
        for attempt in range(2):
            try:
                code, raw = A.fetch_page(sid, page)
                open(path, 'wb').write(raw)
                d = json.loads(raw)
                if (d.get('ret') or {}).get('code') != 0:
                    last = 'ret=%s' % (d.get('ret'),); d = None
                    time.sleep(5); continue
                break
            except Exception as e:
                last = '%s: %s' % (type(e).__name__, str(e)[:120])
                A.log('ERR %s p%s %s' % (name, page, last))
                time.sleep(20 if '430' in str(e) or '429' in str(e) else 5)
                d = None
        if d is None:
            return None, last
        time.sleep(2.0 + random.uniform(0.2, 0.8))
    return d, None

def rows_of(name, url, pages_data):
    out = []
    for page, d in pages_data:
        for c in (d.get('comments') or []):
            out.append(A.map_comment(c, name, url, page))
    return out

# competitors: full review set
for m in comp:
    name, sid, url = m['name'], m['ship_id'], m['url']
    d1, err = fetch_one(name, sid, 1, reuse=True)
    if d1 is None:
        A.log('FAIL %s p1 %s' % (name, err)); summary[name] = ('fail', err); continue
    total = int(d1.get('totalCount') or 0)
    last_page = max(1, math.ceil(total / 10))
    pdata = [(1, d1)]
    fail = None
    for p in range(2, last_page + 1):
        d, err = fetch_one(name, sid, p, reuse=True)
        if d is None:
            fail = 'p%d %s' % (p, err); A.log('FAIL %s %s' % (name, fail)); break
        pdata.append((p, d))
    rows = rows_of(name, url, pdata)
    added, tot = append(rows)
    summary[name] = ('ok' if not fail else 'partial:' + fail, total, len(rows), added)
    A.log('COMP %s api_total=%s pages=%d parsed=%d added=%d %s' % (name, total, len(pdata), len(rows), added, fail or ''))

# century: refresh newest 5 pages (reuse=False), dedupe
for m in cent:
    name, sid, url = m['name'], m['ship_id'], m['url']
    pdata = []
    fail = None
    total = None
    for p in range(1, 6):
        d, err = fetch_one(name, sid, p, reuse=False, tag='_r1306')
        if d is None:
            fail = 'p%d %s' % (p, err); break
        total = d.get('totalCount', total)
        pdata.append((p, d))
    rows = rows_of(name, url, pdata)
    added, tot = append(rows)
    summary[name] = ('ok' if not fail else 'partial:' + fail, total, len(rows), added)
    A.log('CENT %s api_total=%s refreshed_pages=%d parsed=%d added=%d %s' % (name, total, len(pdata), len(rows), added, fail or ''))

# update ships.csv counts (held + api totals)
held, _ = A.current_held()
site = {}
for name, v in summary.items():
    if v and len(v) >= 2 and isinstance(v[1], int):
        site[name] = v[1]
A.update_ships_csv(held, site)
A.log('DONE ctrip_collect_1306')
print(json.dumps({k: list(v) for k, v in summary.items()}, ensure_ascii=False))
