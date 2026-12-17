#!/usr/bin/env python3
import json, glob, sys, os
sys.path.insert(0, '/workspace/cruise_monitor')
from fliggy_append import append_reviews, infer_ship_brand, REV_COLS
files = sys.argv[1:] or sorted(glob.glob('/workspace/cruise_monitor/raw/fliggy_rev_*.json'))
total_new = 0
for f in files:
    d = json.load(open(f, encoding='utf-8'))
    rows = []
    for r in d.get('reviews', []):
        txt = r.get('review_text') or ''
        ship, brand = infer_ship_brand(txt, d.get('item_ship', '') if d.get('item_ship','').startswith(('世纪', '黄金', '美维', '总统', '长江')) else '', d.get('brand', ''))
        if not ship or ship == '多船':
            ship = d.get('item_ship') or ship
        rows.append({
            'brand': d.get('brand', brand), 'ship': ship, 'shop_seller': d.get('shop_seller', ''),
            'review_date': r.get('review_date', ''), 'depart_date': '', 'route': d.get('route', ''),
            'trip_type': r.get('trip_type', ''), 'rating_5': '', 'platform_label': '', 'sentiment_auto': '',
            'tags': r.get('tags', '') + ((' | ' + r['seller_reply']) if r.get('seller_reply') else ''),
            'review_text': txt, 'useful_votes': '', 'listing_url': d.get('listing_url', ''),
            'sales_count': d.get('sales_count', ''),
        })
    n, tot = append_reviews(rows)
    total_new += n
    print(os.path.basename(f), 'rows', len(rows), 'new', n, 'total', tot)
print('TOTAL NEW', total_new)
