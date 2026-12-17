#!/usr/bin/env python3
import csv, os, re
ROOT='/workspace/cruise_monitor'
LIST=os.path.join(ROOT,'fliggy_listings.csv')
REV=os.path.join(ROOT,'fliggy_reviews.csv')
LIST_COLS=['platform','brand','ship','ship_site_rating','ship_site_review_count','product_title','product_type','next_departure_shown','price_cny_from_per_person','price_note','sales_count','shop_seller','rating_shown','review_count_shown','route','nights_shown','listing_url','tags']
REV_COLS=['platform','brand','ship','shop_seller','review_date','depart_date','route','trip_type','rating_5','platform_label','sentiment_auto','tags','review_text','useful_votes','listing_url','sales_count']

SHIP_PATTS=[
    ('世纪荣耀号', r'荣耀'),
    ('世纪远航号', r'远航'),
    ('世纪凯歌号', r'凯歌'),
    ('世纪绿洲号', r'绿洲'),
    ('世纪传奇号', r'传奇'),
    ('世纪梦想号', r'梦想'),
    ('世纪江山如诗观光船', r'江山如诗|如诗'),
    ('世纪之星', r'世纪之星'),
    ('黄金2', r'黄金2|黄金二'),
    ('黄金3', r'黄金3|黄金三'),
    ('黄金5', r'黄金5|黄金五'),
    ('黄金6', r'黄金6|黄金六'),
    ('黄金8', r'黄金8|黄金八'),
    ('长江记忆', r'长江记忆'),
    ('长江奇迹', r'长江奇迹'),
    ('美维凯珍', r'凯珍'),
    ('美维凯娜', r'凯娜'),
    ('美维凯悦', r'凯悦'),
    ('美维凯蒂', r'凯蒂'),
    ('美维凯璇', r'凯璇|凯璩'),
    ('美维凯蕾', r'凯蕾'),
    ('总统八号', r'总统八|总统8'),
    ('总统七号', r'总统七|总统7'),
    ('总统六号', r'总统六|总统6'),
    ('总统二号', r'总统二|总统2'),
    ('长江行·极光', r'极光'),
    ('长江行·揽月', r'揽月'),
]
BRAND_OF={
    '世纪荣耀号':'世纪游轮(冠达)','世纪远航号':'世纪游轮(冠达)','世纪凯歌号':'世纪游轮(冠达)','世纪绿洲号':'世纪游轮(冠达)',
    '世纪传奇号':'世纪游轮(冠达)','世纪梦想号':'世纪游轮(冠达)','世纪江山如诗观光船':'世纪游轮(冠达)','世纪之星':'世纪游轮(冠达)',
    '黄金2':'长江黄金游轮','黄金3':'长江黄金游轮','黄金5':'长江黄金游轮','黄金6':'长江黄金游轮','黄金8':'长江黄金游轮',
    '长江记忆':'长江黄金游轮','长江奇迹':'长江黄金游轮',
    '美维凯珍':'美维(美国维多利亚系列)','美维凯娜':'美维(美国维多利亚系列)','美维凯悦':'美维(美国维多利亚系列)',
    '美维凯蒂':'美维(美国维多利亚系列)','美维凯璇':'美维(美国维多利亚系列)','美维凯蕾':'美维(美国维多利亚系列)',
    '总统八号':'总统游轮','总统七号':'总统游轮','总统六号':'总统游轮','总统二号':'总统游轮',
    '长江行·极光':'长江行游轮','长江行·揽月':'长江行游轮',
}

def infer_ship_brand(title, hint_ship='', hint_brand=''):
    t=title or ''
    if hint_ship and hint_ship in BRAND_OF:
        return hint_ship, BRAND_OF[hint_ship]
    hits=[]
    for name,pat in SHIP_PATTS:
        if re.search(pat, t):
            hits.append(name)
    if len(hits)==1:
        return hits[0], BRAND_OF[hits[0]]
    if hint_brand:
        # multiple or none
        return ('多船' if len(hits)>1 else (hint_ship or '')), hint_brand
    if len(hits)>1:
        # century multi
        if all(BRAND_OF[h]=='世纪游轮(冠达)' for h in hits):
            return '多船', '世纪游轮(冠达)'
        return '多船', BRAND_OF[hits[0]]
    # brand from keywords
    if re.search(r'世纪游轮|冠达|新世纪', t):
        return hint_ship or '', '世纪游轮(冠达)'
    if re.search(r'长江黄金|黄金游轮', t):
        return hint_ship or '', '长江黄金游轮'
    if re.search(r'美维|维多利亚', t):
        return hint_ship or '', '美维(美国维多利亚系列)'
    if re.search(r'总统游轮|总统号', t):
        return hint_ship or '', '总统游轮'
    if re.search(r'长江行', t):
        return hint_ship or '', '长江行游轮'
    return hint_ship or '', hint_brand or ''

def _read(path, cols):
    if not os.path.exists(path) or os.path.getsize(path)==0:
        return []
    return list(csv.DictReader(open(path,encoding='utf-8-sig')))

def append_listings(rows):
    ex=_read(LIST, LIST_COLS)
    seen=set((r.get('listing_url') or '').split('&')[0] for r in ex)
    new=[]
    for r in rows:
        r=dict(r)
        r['platform']='飞猪'
        url=(r.get('listing_url') or '').strip()
        key=url.split('&')[0]
        if not key or key in seen:
            continue
        seen.add(key)
        ship,brand=infer_ship_brand(r.get('product_title') or '', r.get('ship') or '', r.get('brand') or '')
        if not r.get('ship'): r['ship']=ship
        if not r.get('brand'): r['brand']=brand
        new.append(r)
    if new:
        exists=os.path.exists(LIST) and os.path.getsize(LIST)>0
        with open(LIST,'a',encoding='utf-8-sig',newline='') as fh:
            w=csv.DictWriter(fh,fieldnames=LIST_COLS,extrasaction='ignore')
            if not exists: w.writeheader()
            w.writerows(new)
    total=len(ex)+len(new)
    return len(new), total

def append_reviews(rows):
    ex=_read(REV, REV_COLS)
    def key(r):
        return (r.get('ship') or '', r.get('review_date') or '', (r.get('review_text') or '')[:60], r.get('listing_url') or '')
    seen=set(key(r) for r in ex)
    new=[]
    for r in rows:
        r=dict(r)
        r['platform']='飞猪'
        k=key(r)
        if not (r.get('review_text') or '').strip() or k in seen:
            continue
        seen.add(k)
        new.append(r)
    if new:
        exists=os.path.exists(REV) and os.path.getsize(REV)>0
        with open(REV,'a',encoding='utf-8-sig',newline='') as fh:
            w=csv.DictWriter(fh,fieldnames=REV_COLS,extrasaction='ignore')
            if not exists or not ex: 
                # header already present in empty reviews file
                pass
            w.writerows(new)
    return len(new), len(ex)+len(new)
