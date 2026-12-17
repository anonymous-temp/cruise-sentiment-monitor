import sys,re,csv,json
sys.path.insert(0,'/workspace/cruise_monitor')
from common import load
src=open('/workspace/cruise_monitor/build_reviews.py',encoding='utf-8').read()
header=src.split('for s in ships:')[0]
g={}
exec(header,g)
parse_item=g['parse_item']
COLS=['platform','brand','ship','ship_url','review_date','depart_date','route','trip_type','rating_5','platform_label','sentiment_auto','tags','score_cruise_service','score_dining','score_accommodation','score_entertainment','score_shore_guide','score_shore_activity','useful_votes','reviewer_location','review_text','source_page']
def split_items(sec):
    fi=sec.find('发表于')
    region=sec[:fi] if fi>0 else ''
    m=[x for x in re.finditer(r'[^\n]{1,14} \(\d+\)\n', region) if not x.group(0).startswith('有用')]
    if m: sec=sec[m[-1].end():]
    parts=re.split(r'\n有用(?: \(\d+\))?\s*\n?', sec)
    return [p.strip() for p in parts if p.strip() and '发表于' in p]
def ingest(fname, ship_url_map, name_map):
    d=load(fname)
    ships=d['out'] if isinstance(d,dict) and 'out' in d else (d if isinstance(d,list) else [d])
    rows=[]
    for s in ships:
        name=s['name']; url=s['url']
        for pg in s['pages']:
            if 'text' not in pg: continue
            for raw in split_items(pg['text']):
                r=parse_item(raw, name, url, pg['p'], None)
                if not r: continue
                r.pop('_key',None); r['platform']='携程'; r['brand']='世纪游轮(冠达)' if name_map.get(name)=='C' else ('其他竞品('+name+')')
                rows.append(r)
    return rows
