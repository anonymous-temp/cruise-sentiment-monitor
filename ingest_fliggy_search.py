#!/usr/bin/env python3
import json, sys, glob
sys.path.insert(0,'/workspace/cruise_monitor')
from fliggy_append import append_listings, infer_ship_brand
kw_brand = {'美维游轮':'美维(美国维多利亚系列)','总统游轮':'总统游轮','长江行游轮':'长江行游轮','长江黄金游轮':'长江黄金游轮','世纪游轮':'世纪游轮(冠达)'}
for f in sys.argv[1:]:
    d = json.load(open(f, encoding='utf-8'))
    kw = d['keyword']; out = []
    for r in d['rows']:
        ship, brand = infer_ship_brand(r['title'], '', kw_brand.get(kw, ''))
        out.append({'product_type':'船票/度假','product_title':r['title'],'price_cny_from_per_person':(r.get('price') or '').replace('起',''),
                    'price_note':'search card 起价 (keyword %s)'%kw,'sales_count':r.get('sales',''),'shop_seller':'not shown in search card',
                    'rating_shown':'','review_count_shown':(r.get('rev') or '').replace('评价','').replace('条',''),
                    'listing_url':'https://traveldetail.fliggy.com/item.htm?id='+r['id'],'tags':'search:'+kw,'ship':ship,'brand':brand})
    print(f.split('/')[-1], append_listings(out))
