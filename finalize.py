import csv, re, sys
from collections import Counter, defaultdict
exec(open('/workspace/cruise_monitor/parse_reviews.py').read())
FIX = {'黄金6':('91','4.4'),'黄金8':('107','4.4'),'黄金2':('66','4.3')}
# ship meta from review dumps (site totals) + 世纪之星 (company page: 暂无点评)
meta = {}
for s in ships:
    n=s['name']; c,r = (FIX[n] if n in FIX else (s['count'], s['rating']))
    meta[n]=dict(url=s['url'], count=c, rating=r)
meta['世纪之星']=dict(url='https://cruise.ctrip.com/newpackage/poi/century_cruises-centurystar?shipId=7505', count='0', rating='暂无点评')
# normalize listing ship names -> meta keys
def norm(x):
    x = x.replace('观光船','').replace(' ','').strip()
    if x in meta: return x
    for k in meta:
        if x.startswith(k) or k.startswith(x): return k
    x2=x+'号'
    return x2 if x2 in meta else x
# --- reviews.csv brand fix
BRAND = {'黄金':'长江黄金游轮','美维':'美维(美国维多利亚系列)','凯':'美维(美国维多利亚系列)','总统':'总统游轮','长江行':'长江行游轮','长江奇迹':'长江黄金游轮','长江记忆':'长江黄金游轮'}
def brand_of(ship):
    if ship.startswith('世纪') or ship.startswith('CENTURY'): return '世纪游轮(冠达)'
    if ship.startswith('黄金') or ship.startswith('长江奇迹') or ship.startswith('长江记忆'): return '长江黄金游轮'
    if ship.startswith('美维'): return '美维(美国维多利亚系列)'
    if ship.startswith('总统'): return '总统游轮'
    if ship.startswith('长江行'): return '长江行游轮'
    return '其他'
rv = list(csv.DictReader(open('reviews.csv',encoding='utf-8-sig')))
for r in rv: r['brand']=brand_of(r['ship'])
cols = list(rv[0].keys())
with open('reviews.csv','w',encoding='utf-8-sig',newline='') as fh:
    w=csv.DictWriter(fh,fieldnames=cols); w.writeheader(); w.writerows(rv)
# --- ships.csv
per = Counter(r['ship'] for r in rv); negc=Counter(r['ship'] for r in rv if r['sentiment_auto']=='负向'); posc=Counter(r['ship'] for r in rv if r['sentiment_auto']=='正向')
srows=[]
for n,m in meta.items():
    srows.append(dict(platform='携程', brand=brand_of(n), ship=n, ship_url=m['url'], site_rating=m['rating'], site_review_count=m['count'],
        reviews_collected=per.get(n,0), positive_auto=posc.get(n,0), negative_auto=negc.get(n,0), note=''))
with open('ships.csv','w',encoding='utf-8-sig',newline='') as fh:
    w=csv.DictWriter(fh,fieldnames=list(srows[0].keys())); w.writeheader(); w.writerows(srows)
# --- listings.csv
L = list(csv.DictReader(open('_listings_ctrip_raw.csv',encoding='utf-8')))
out=[]
for r in L:
    key = norm(r['ship']) if r['ship'] else ''
    m = meta.get(key, {})
    out.append(dict(platform='携程', brand=r['brand'], ship=r['ship'], ship_site_rating=m.get('rating',''), ship_site_review_count=m.get('count',''),
        product_title=r['route_title'], product_type=r['product_type'], next_departure_shown=r['next_departure_shown'],
        price_cny_from_per_person=r['price_cny_from_per_person'], price_note='起价(每人)，列表页"起"价', sales_count='列表页未显示',
        feature_text=r['feature_text'], tags=r['tags'], listing_url=r['listing_url'], list_page_no=r['list_page']))
with open('listings.csv','w',encoding='utf-8-sig',newline='') as fh:
    w=csv.DictWriter(fh,fieldnames=list(out[0].keys())); w.writeheader(); w.writerows(out)
print('listings', len(out), Counter(r['brand'] for r in out))
print('reviews', len(rv), Counter(r['brand'] for r in rv))
print('ships', len(srows))
# price summary for century
import statistics
for b in ['世纪游轮(冠达)','长江黄金游轮','美维(美国维多利亚系列)','总统游轮','长江行游轮']:
    ps=[float(r['price_cny_from_per_person']) for r in out if r['brand']==b and r['price_cny_from_per_person']]
    if ps: print(b, 'n',len(ps),'min',min(ps),'median',statistics.median(ps),'max',max(ps))
