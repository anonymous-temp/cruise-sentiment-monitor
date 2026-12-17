import re, csv, sys
sys.path.insert(0,'/workspace/cruise_monitor')
from common import load
files = {
 'century': ['406e326a-3fac-40d8-9918-b7b77863a0dc.txt','e8a86d9b-3040-4d0a-a4f2-d4f6ce06e73c.txt'],
 'gold': ['051fbba0-ba81-479e-9726-32949965cd78.txt','3cad5f3e-23f8-4c4a-bfa2-0a403df0e1ff.txt'],
 'mixed': ['84f34515-87b9-4f30-899a-1dcdb3f36da4.txt'],
}
brandmap = {'century':'世纪游轮 (冠达)','gold':'长江黄金游轮','mixed':None}
rows=[]; seen=set()
for key,fl in files.items():
    for f in fl:
        for x in load(f):
            href=x['href']; pid=re.search(r'/detail/(p\d+)',href)
            pid=pid.group(1) if pid else href
            t=x['text']
            if key=='mixed':
                comp=x.get('c')
                brand={'c118':'美维(美国维多利亚系列)','c77':'总统游轮','c498':'长江行游轮'}.get(comp,comp)
            else:
                brand=brandmap[key]
            k=(brand,pid)
            if pid in seen: continue
            seen.add(pid)
            lines=[l.strip() for l in t.split('\n') if l.strip()]
            ptype = lines[0] if lines else ''
            route = next((l for l in lines if '·' in l and ('长江' in l or '三峡' in l or '日' in l) ), '')
            m=re.search(r'¥\s?([\d,]+)\s?起', t)
            price = m.group(1).replace(',','') if m else ''
            dep = re.search(r'推荐班期[:：]\s*([^\n]*)', t)
            dep = dep.group(1).strip() if dep else ''
            ship = ''
            ms = re.search(r'\d*世纪游轮·([^·\n]+)·', route) or re.search(r'·([^·\n]+号|[^·\n]+)·长江', route)
            # generic ship from route line
            parts=route.split('·')
            ship = parts[1] if len(parts)>2 else ''
            rows.append({
              'platform':'携程','brand':brand,'ship':ship,'product_title':route or lines[1] if len(lines)>1 else route,
              'product_type':ptype,'departure_or_schedule':dep,'price_cny_from':price,
              'price_note':'起价/人 (列表页显示)','sales_count':'未显示','rating':'','review_count':'',
              'listing_url':'https://vacations.ctrip.com/travel/detail/'+pid+'/' if pid.startswith('p') else href,
              'source_list_page':x.get('p', x.get('c')),
              'raw_text_excerpt': t[:300].replace('\n',' | ')
            })
import csv
with open('/workspace/cruise_monitor/_listings_ctrip_raw.csv','w',encoding='utf-8',newline='') as fh:
    w=csv.DictWriter(fh,fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
from collections import Counter
print(len(rows), Counter(r['brand'] for r in rows))
for r in rows[:3]: print(r)
print([r['ship'] for r in rows if r['brand'].startswith('世纪')][:30])
