import re, csv, sys, json
sys.path.insert(0,'/workspace/cruise_monitor')
from common import load
A = {
 'glory':'054c084f-05ae-4fd6-b6f6-8e716d52d5e3.txt',
 'voyage':'381ee15f-2548-4d8f-adfe-a781267518f8.txt',
 'victory':'b87b3fd6-31f3-48f3-bd0b-2150e2e794bb.txt',
 'oasis':'5574574b-7654-4ba2-8b26-392e47bf1e09.txt',
 'legend':'98677527-9626-4bb1-84e9-4c6d2d0fc6cd.txt',
 'vision_verse_aurora':'09f928a4-cba8-420d-855d-f7e0a54427b2.txt',
 'gold_5_memory_harmony':'9d32c82c-014f-40eb-97c8-da778d943abd.txt',
 'pres_8_7_6':'a2c9183b-31cd-4d03-9608-0a6763fc13e9.txt',
 'pres2_jenna_anna':'5d4883a6-dfe9-4e68-8b3d-92d0ed6fdc0c.txt',
 'sabrina_katarina_isabella':'0dca2ad0-7051-4a3f-91a0-1b6dc5a7d31e.txt',
 'grace_miracle_gold3':'aa4535b6-3b4e-4cc5-a19f-f3b90f3c785f.txt',
 'gold6_8_2':'31e5aa95-0869-49af-a857-309a46739bb4.txt',
}
# ship meta for each: list of (name, ship_id, url, count, rating, pages) gathered below
ships = []   # dict(name, url, count, rating, pages=[{p, items}])
def add(name, url, count, rating, pages):
    ships.append(dict(name=name,url=url,count=count,rating=rating,pages=pages))
d = load(A['glory']); add('世纪荣耀号','https://cruise.ctrip.com/newpackage/poi/century_cruises-century_glory?shipId=815','464','4.8', d['data'])
d = load(A['voyage']); add('世纪远航号', d['url'], d['header']['count'], d['header']['rating'], d['data'])
d = load(A['victory']); add('世纪凯歌号','https://cruise.ctrip.com/newpackage/poi/century_cruises-century_victory?shipId=938', d['header']['count'], d['header']['rating'], d['data'])
d = load(A['oasis']); add(d['name'], d['url'], '616','4.7', d['data'])
d = load(A['legend']); add(d['name'], d['url'], '189','4.7', d['data'])
for key in ['vision_verse_aurora','gold_5_memory_harmony','pres_8_7_6','pres2_jenna_anna','sabrina_katarina_isabella','grace_miracle_gold3']:
    for s in load(A[key]):
        if not s.get('pages') and not s.get('header'): continue
        pages=[{'p':p['p'],'items':p['items']} for p in s['pages']]
        h=s['header']
        if not h.get('hasList', True): continue
        add(h['name'], h['url'], h.get('count') or '', h.get('rating') or '', pages)
for s in load(A['gold6_8_2']):
    add(s['name'], s['url'], '', '', [{'p':p['p'],'items':p['items']} for p in s['pages']])
