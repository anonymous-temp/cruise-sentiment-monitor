import sys,collections,csv
sys.path.insert(0,'/workspace/cruise_monitor')
from append_reviews import *
BRAND={
 '世纪荣耀号':'C','世纪远航号':'C','世纪凯歌号':'C','世纪绿洲号':'C','世纪传奇号':'C','世纪梦想号':'C','世纪江山如诗观光船':'C','世纪之星':'C',
 '黄金2':'G','黄金3':'G','黄金5':'G','黄金6':'G','黄金8':'G','长江记忆':'G','长江奇迹':'G',
 '总统八号':'P','总统七号':'P','总统六号':'P','总统二号':'P',
 '美维凯珍':'V','美维凯娜':'V','美维凯悦':'V','美维凯蒂':'V','美维凯璇':'V','美维凯蕾':'V',
 '长江行·极光':'X','长江行·揽月':'X',
}
BMAP={'C':'世纪游轮(冠达)','G':'长江黄金游轮','P':'总统游轮','V':'美维(美国维多利亚系列)','X':'长江行游轮'}
def process(fname):
    rows=ingest(fname, {}, {k:'C' for k in BRAND if BRAND[k]=='C'})
    for r in rows:
        r['brand']=BMAP.get(BRAND.get(r['ship']),'其他竞品('+r['ship']+')')
    added,total=append(rows)
    by=collections.Counter(r['ship'] for r in rows)
    # current held
    allr=list(csv.DictReader(open('/workspace/cruise_monitor/reviews.csv',encoding='utf-8-sig')))
    held=collections.Counter(r['ship'] for r in allr)
    return {'added':added,'total':total,'parsed':len(rows),'parsed_by':dict(by),'held_by_touched':{k:held[k] for k in by}}
if __name__=='__main__':
    print(process(sys.argv[1]))
