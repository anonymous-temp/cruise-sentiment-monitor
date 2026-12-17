import re, csv, sys, hashlib
exec(open('/workspace/cruise_monitor/parse_reviews.py').read())
FIX = {'黄金6':('91','4.4'),'黄金8':('107','4.4'),'黄金2':('66','4.3')}
CENTURY = {'世纪荣耀号','世纪远航号','世纪凯歌号','世纪绿洲号','世纪传奇号','世纪梦想号','世纪江山如诗观光船'}
LABELS = ['邮轮服务','邮轮餐饮','邮轮住宿','邮轮玩乐','岸上活动','岸上导游']
TAGKW = [
 ('服务态度', r'服务|管家|热情|态度|贴心|周到|礼仪|招呼'),
 ('餐饮', r'餐|吃|菜|自助|美食|饮食|早餐|晚餐|午餐|伙食|口味|甜点|酒水'),
 ('房间住宿', r'房间|房|床|阳台|内舱|隔音|睡|浴|淋浴|枕|被子|洗漱'),
 ('船况设施', r'设施|船体|船况|新|旧|老旧|翻修|装修|装潢|空调'),
 ('噪音振动', r'噪音|噪声|吵|振动|颠簸|摇晃|马达|轰鸣|安静|平稳'),
 ('WiFi网络', r'wifi|WiFi|Wi-Fi|WIFI|网络|信号'),
 ('岸上游导游', r'导游|岸上|景点|上岸|讲解|地陪|鬼城|大坝|游览|自费'),
 ('娱乐活动', r'娱乐|表演|节目|活动|酒吧|KTV|电影|游乐|游园|演出|互动|晚会'),
 ('价格性价比', r'性价比|价格|贵|小费|收费|加钱|费用|花钱|票价|实惠|值'),
 ('卫生霉味', r'霉|潮|脏|卫生|蜘蛛网|异味|干净|整洁|蚊|虫'),
 ('老人亲子友好', r'老人|老年|父母|爸妈|孩子|小孩|儿童|亲子|带娃|腿脚|台阶'),
 ('行程节奏', r'节奏|紧凑|匆忙|时间|安排|赶|早起|累|轻松|充裕'),
 ('升舱房型', r'升舱|升级|行政|套房|VIP|阳台房|内舱'),
]
NEG = r'不满意|遗憾|失望|糟糕|差|不好|问题|缺点|不足|可惜|一般|旧|霉|吵|噪|敷衍|不耐烦|欺|坑|拉低|无语|不喜欢|不友好|不合理|不专业|乱|严重|不值|不太|有点小|偏|不够|缺乏|小儿科|别扭'
POS = r'满意|推荐|很棒|不错|超棒|好评|满分|赞|舒适|完美|超预期|太棒|值得|很好|非常好|开心|惬意|温馨|宾至如归|省心'
def parse_item(raw, ship, ship_url, pno, ship_id_hint):
    lines=[l.strip() for l in raw.split('\n') if l.strip()]
    if not lines: return None
    reviewer = lines[0]
    trip = lines[1] if len(lines)>1 else ''
    if re.match(r'^\d{4}-', trip): trip=''
    m=re.search(r'(\d{4}-\d{2}-\d{2}) 出发', raw); depart = m.group(1) if m else ''
    m=re.search(r'来自航线[:：]\s*([^\n]+)', raw); route = m.group(1).strip() if m else ''
    m=re.search(r'(\d(?:\.\d)?)/5\s*(好评|中评|差评)', raw)
    rating = m.group(1) if m else ''; plabel = m.group(2) if m else ''
    m=re.search(r'(\d{4}-\d{2}-\d{2})发表于([^\n]*)', raw)
    posted = m.group(1) if m else ''; loc = m.group(2).strip() if m else ''
    sc={}
    for lab in LABELS:
        mm=re.search(lab+r'\s*\n+\s*(\d\.\d)', raw)
        sc[lab]= mm.group(1) if mm else ''
    # body
    body_lines=[]; started = False
    for l in lines:
        if not started:
            if re.search(r'发表于', l): started=True
            continue
        if l in LABELS or re.match(r'^\d\.\d$', l) or l.startswith('评分 (') or l in ('展开',):
            continue
        if l.startswith('有用'): break
        body_lines.append(l)
    text = ' '.join(body_lines).strip()
    m=re.search(r'有用\s*\((\d+)\)', raw); useful = m.group(1) if m else '0'
    tags=[t for t,kw in TAGKW if re.search(kw, text, re.I)]
    try: r=float(rating) if rating else None
    except: r=None
    neg = bool(re.search(NEG, text)); pos = bool(re.search(POS, text))
    if plabel=='差评' or (r is not None and r<3.5): sent='负向'
    elif plabel=='中评' or (r is not None and r<4.5): sent='中性'
    else: sent='正向'
    # soften: 好评 but clearly negative text -> 中性; 中评 but clearly positive text & rating>=3.5 -> keep
    if sent=='正向' and neg and not pos: sent='中性'
    if sent=='正向' and neg and pos: sent='正向(含负面点评)' if False else '正向'
    if sent=='中性' and r is not None and r>=3.5 and pos and not neg: sent='正向'
    sub=[sc[l] for l in LABELS]
    key = hashlib.md5((ship+raw).encode('utf-8')).hexdigest()
    return dict(ship=ship, ship_url=ship_url, review_date=posted, depart_date=depart, route=route,
        trip_type=trip, rating_5=rating, platform_label=plabel, sentiment_auto=sent,
        tags='|'.join(tags) if tags else '其他', score_cruise_service=sc['邮轮服务'], score_dining=sc['邮轮餐饮'],
        score_accommodation=sc['邮轮住宿'], score_entertainment=sc['邮轮玩乐'], score_shore_activity=sc['岸上活动'],
        score_shore_guide=sc['岸上导游'], useful_votes=useful, reviewer_location=loc, review_text=text, source_page=pno, _key=key)
rows=[]; seen_global=set(); per_ship={}
for s in ships:
    name=s['name']
    if name=='黄金6' or name=='黄金8' or name=='黄金2':
        s['count'],s['rating']=FIX[name]
    seen=set(); cnt=0
    for pg in s['pages']:
        for raw in pg['items']:
            row = parse_item(raw, name, s['url'], pg.get('p', pg.get('page')), None)
            if not row: continue
            k=row.pop('_key')
            if k in seen: continue
            seen.add(k)
            row['platform']='携程'
            row['brand'] = '世纪游轮(冠达)' if name in CENTURY else None
            rows.append(row); cnt+=1
    per_ship[name]=(cnt, s['count'], s['rating'])
for name,(cnt,c,r) in per_ship.items(): print(name, 'collected', cnt, 'site_total', c, 'rating', r)
print('total', len(rows))

# ---- write reviews.csv
cols=['platform','brand','ship','ship_url','review_date','depart_date','route','trip_type','rating_5','platform_label','sentiment_auto','tags','score_cruise_service','score_dining','score_accommodation','score_entertainment','score_shore_guide','score_shore_activity','useful_votes','reviewer_location','review_text','source_page']
for r in rows:
    r['brand'] = r['brand'] or ('其他竞品(' + r['ship'] + ')')
with open('/workspace/cruise_monitor/reviews.csv','w',encoding='utf-8-sig',newline='') as fh:
    w=csv.DictWriter(fh, fieldnames=cols, extrasaction='ignore'); w.writeheader(); w.writerows(rows)
from collections import Counter
print(Counter(r['sentiment_auto'] for r in rows))
print(Counter(r['platform_label'] for r in rows))
print(Counter(t for r in rows for t in r['tags'].split('|')).most_common(20))
