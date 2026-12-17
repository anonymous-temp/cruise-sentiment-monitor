#!/usr/bin/env python3
# Fetch Ctrip ship comments via public listComments API, save each page to disk,
# map to reviews.csv rows, append with dedupe. Never prints review bodies.
import csv, json, os, re, sys, time, random, urllib.request, urllib.error
from datetime import datetime, timezone, timedelta
from collections import Counter

ROOT = '/workspace/cruise_monitor'
RAW = os.path.join(ROOT, 'raw')
REV = os.path.join(ROOT, 'reviews.csv')
SHIPS = os.path.join(ROOT, 'ships.csv')
STATUS = os.path.join(ROOT, 'STATUS_2026-11-21.md')
LOG = os.path.join(RAW, 'fetch_log.txt')
API = 'https://m.ctrip.com/restapi/soa2/20047/listComments'
CST = timezone(timedelta(hours=8))
os.makedirs(RAW, exist_ok=True)

sys.path.insert(0, ROOT)
from append_reviews import append, COLS, key as rowkey

BRAND = {
 '世纪荣耀号':'C','世纪远航号':'C','世纪凯歌号':'C','世纪绿洲号':'C','世纪传奇号':'C','世纪梦想号':'C','世纪江山如诗观光船':'C','世纪之星':'C',
 '黄金2':'G','黄金3':'G','黄金5':'G','黄金6':'G','黄金8':'G','长江记忆':'G','长江奇迹':'G',
 '总统八号':'P','总统七号':'P','总统六号':'P','总统二号':'P',
 '美维凯珍':'V','美维凯娜':'V','美维凯悦':'V','美维凯蒂':'V','美维凯璇':'V','美维凯蕾':'V',
 '长江行·极光':'X','长江行·揽月':'X',
}
BMAP = {'C':'世纪游轮(冠达)','G':'长江黄金游轮','P':'总统游轮','V':'美维(美国维多利亚系列)','X':'长江行游轮'}

# 20261127 补入名单内其他竞品（携程）：船名与entities一致，品牌列直接用监测品牌名
_EXTRA = {'华夏':['华夏二号','华夏三号','华夏五号'],'长航':['长江壹号','长江贰号','长江叁号'],'星际':['星际水晶','星际阿波罗','星际领航','星际雅典娜','长江印象'],
          '长江探索':['长江探索号'],'楚天':['长江如歌','长江神话','长江发现','长江传说'],'重轮':['长江云帆']}
for _b, _ns in _EXTRA.items():
    for _n in _ns: BRAND[_n] = 'Z' + _n; BMAP['Z' + _n] = _b
SUBMAP = {
    '邮轮服务':'score_cruise_service','邮轮餐饮':'score_dining','邮轮住宿':'score_accommodation',
    '邮轮玩乐':'score_entertainment','岸上导游':'score_shore_guide','岸上活动':'score_shore_activity',
}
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

def log(msg):
    line = time.strftime('%H:%M:%S ') + msg
    open(LOG, 'a', encoding='utf-8').write(line + '\n')
    print(line, flush=True)

def fmt_sub(v):
    if v is None or v == '':
        return ''
    try:
        return '%.1f' % float(v)
    except Exception:
        return ''

def fmt_rating(v):
    if v is None or v == '':
        return ''
    x = float(v)
    return str(int(x)) if x == int(x) else ('%s' % x)

def ts_date(v):
    if not v:
        return ''
    try:
        return datetime.fromtimestamp(int(v) / 1000, CST).strftime('%Y-%m-%d')
    except Exception:
        return ''

def plabel_of(score):
    if score is None or score == '':
        return ''
    s = float(score)
    if s >= 4.0:
        return '好评'
    if s <= 2.0:
        return '差评'
    return '中评'

def sentiment(plabel, rating, text):
    try:
        r = float(rating) if rating else None
    except Exception:
        r = None
    neg = bool(re.search(NEG, text or ''))
    pos = bool(re.search(POS, text or ''))
    if plabel == '差评' or (r is not None and r < 3.5):
        sent = '负向'
    elif plabel == '中评' or (r is not None and r < 4.5):
        sent = '中性'
    else:
        sent = '正向'
    if sent == '正向' and neg and not pos:
        sent = '中性'
    if sent == '中性' and r is not None and r >= 3.5 and pos and not neg:
        sent = '正向'
    return sent

def map_comment(c, ship, ship_url, page):
    ext = c.get('extInfo') or {}
    em = ext.get('extInfoMap') or {}
    text = (c.get('content') or '').strip()
    rating = fmt_rating(c.get('score'))
    plabel = plabel_of(c.get('score'))
    scores = {k: '' for k in SUBMAP.values()}
    for sub in (c.get('subItems') or []):
        col = SUBMAP.get(sub.get('title') or '')
        if col:
            scores[col] = fmt_sub(sub.get('score'))
    if not scores['score_shore_guide'] and em.get('guideScore') not in (None, '', '0.0'):
        scores['score_shore_guide'] = fmt_sub(em.get('guideScore'))
    if not scores['score_shore_activity'] and em.get('activiyScore') not in (None, '', '0.0'):
        scores['score_shore_activity'] = fmt_sub(em.get('activiyScore'))
    tags = [t for t, kw in TAGKW if re.search(kw, text, re.I)]
    trip = ((c.get('tourTypeInfo') or {}).get('tourTypeName')) or ''
    return dict(
        platform='携程',
        brand=BMAP.get(BRAND.get(ship), '其他竞品(' + ship + ')'),
        ship=ship,
        ship_url=ship_url,
        review_date=ts_date(c.get('commentTime')),
        depart_date=ts_date(em.get('departureTime') or ext.get('takeoffDate')),
        route=em.get('voyalName') or '',
        trip_type=trip,
        rating_5=rating,
        platform_label=plabel,
        sentiment_auto=sentiment(plabel, rating, text),
        tags='|'.join(tags) if tags else '其他',
        useful_votes=str(c.get('likeAmount') or 0),
        reviewer_location=c.get('ipAttributionName') or '',
        review_text=text,
        source_page=str(page),
        **scores,
    )

def fetch_page(ship_id, page, page_size=10):
    payload = {
        'ucpBizId': 8,
        'scene': 'SHIP_QUERY',
        'queryId': int(ship_id),
        'paging': {'pageSize': page_size, 'pageNo': int(page)},
    }
    data = json.dumps(payload, ensure_ascii=False).encode()
    req = urllib.request.Request(API, data=data, headers={
        'Content-Type': 'application/json',
        'User-Agent': 'Mozilla/5.0',
    })
    with urllib.request.urlopen(req, timeout=25) as resp:
        return resp.status, resp.read()

def slug(name):
    return re.sub(r'[^\w\u4e00-\u9fff]+', '_', name)

def page_path(name, page):
    return os.path.join(RAW, '%s_p%s.json' % (slug(name), page))

def load_ok(path):
    if not os.path.exists(path) or os.path.getsize(path) < 50:
        return None
    try:
        d = json.load(open(path, encoding='utf-8'))
    except Exception:
        return None
    if (d.get('ret') or {}).get('code') == 0 and 'comments' in d:
        return d
    return None

def fetch_ship_pages(name, ship_id, pages, sleep=1.8, reuse=True):
    """Fetch listed pages to disk. Returns (metas, blocked_reason_or_None)."""
    metas = []
    blocked = None
    for p in pages:
        path = page_path(name, p)
        d = load_ok(path) if reuse else None
        if d is None:
            last_err = None
            for attempt in range(2):
                try:
                    code, raw = fetch_page(ship_id, p)
                    open(path, 'wb').write(raw)
                    d = json.loads(raw)
                    if (d.get('ret') or {}).get('code') != 0:
                        last_err = 'ret=%s' % (d.get('ret'),)
                        d = None
                    else:
                        last_err = None
                        break
                except urllib.error.HTTPError as e:
                    body = e.read()[:200]
                    last_err = 'HTTP %s %s' % (e.code, body)
                    if e.code in (430, 403, 429, 412):
                        log('BLOCK %s p%s %s; backing off' % (name, p, last_err))
                        time.sleep(45)
                        continue
                    time.sleep(5)
                except Exception as e:
                    last_err = '%s: %s' % (type(e).__name__, e)
                    time.sleep(5)
            if d is None:
                blocked = last_err or 'fetch failed'
                log('FAIL %s p%s %s' % (name, p, blocked))
                break
            time.sleep(sleep + random.uniform(0.3, 0.9))
        n = len(d.get('comments') or [])
        total = d.get('totalCount')
        metas.append({'page': p, 'n': n, 'total': total, 'path': path})
        log('OK %s p%s n=%s total=%s file=%s' % (name, p, n, total, os.path.basename(path)))
    return metas, blocked

def rows_from_pages(name, url, metas):
    rows = []
    for m in metas:
        d = load_ok(m['path'])
        if not d:
            continue
        for c in (d.get('comments') or []):
            rows.append(map_comment(c, name, url, m['page']))
    return rows

def current_held():
    rows = list(csv.DictReader(open(REV, encoding='utf-8-sig')))
    return Counter(r['ship'] for r in rows), rows

def update_ships_csv(held, site_totals):
    rows = list(csv.DictReader(open(SHIPS, encoding='utf-8-sig')))
    cols = list(rows[0].keys())
    allr = list(csv.DictReader(open(REV, encoding='utf-8-sig')))
    pos = Counter(r['ship'] for r in allr if r.get('sentiment_auto') == '正向')
    neg = Counter(r['ship'] for r in allr if r.get('sentiment_auto') == '负向')
    for r in rows:
        name = r['ship']
        if name in held:
            r['reviews_collected'] = str(held[name])
            r['positive_auto'] = str(pos.get(name, 0))
            r['negative_auto'] = str(neg.get(name, 0))
        if name in site_totals and site_totals[name] is not None:
            r['site_review_count'] = str(site_totals[name])
    with open(SHIPS, 'w', encoding='utf-8-sig', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader(); w.writerows(rows)

def write_status(extra_lines):
    held, _ = current_held()
    ships = list(csv.DictReader(open(SHIPS, encoding='utf-8-sig')))
    lines = [
        '# Ctrip review capture status 2026-11-21',
        time.strftime('Updated %H:%M CST.'),
        'reviews.csv rows: %s' % sum(held.values()),
        '',
        'Ship held / site:',
    ]
    for s in ships:
        name = s['ship']
        site = s.get('site_review_count') or '?'
        h = held.get(name, 0)
        lines.append('- %s: %s/%s' % (name, h, site))
    lines.append('')
    lines.extend(extra_lines)
    open(STATUS, 'w', encoding='utf-8').write('\n'.join(lines) + '\n')

def load_ship_meta():
    rows = list(csv.DictReader(open(SHIPS, encoding='utf-8-sig')))
    out = []
    for r in rows:
        m = re.search(r'shipId=(\d+)', r['ship_url'] or '')
        if not m:
            continue
        out.append({
            'name': r['ship'], 'url': r['ship_url'], 'ship_id': int(m.group(1)),
            'site': int(r['site_review_count'] or 0) if str(r['site_review_count']).isdigit() else 0,
            'held': int(r['reviews_collected'] or 0) if str(r['reviews_collected']).isdigit() else 0,
            'brand_key': BRAND.get(r['ship']),
        })
    return out

def pages_for(target_n, page_size=10):
    if target_n <= 0:
        return []
    last = (target_n + page_size - 1) // page_size
    return list(range(1, last + 1))

def process_ship(meta, target=None, reuse=True):
    name, sid, url = meta['name'], meta['ship_id'], meta['url']
    # discover total from page 1 if needed
    pages = pages_for(target or meta['site'] or 10)
    if not pages:
        pages = [1]
    metas, blocked = fetch_ship_pages(name, sid, pages, reuse=reuse)
    site_total = metas[0]['total'] if metas else meta['site']
    # if total bigger than planned, fetch the rest
    if site_total and not blocked:
        need = pages_for(site_total if target is None else min(target, site_total))
        missing = [p for p in need if p not in {m['page'] for m in metas}]
        if missing:
            more, blocked = fetch_ship_pages(name, sid, missing, reuse=reuse)
            metas.extend(more)
    rows = rows_from_pages(name, url, metas)
    added, total = append(rows)
    held, _ = current_held()
    update_ships_csv(held, {name: site_total})
    msg = '%s parsed=%s added=%s held=%s site=%s blocked=%s' % (
        name, len(rows), added, held.get(name, 0), site_total, blocked)
    log(msg)
    write_status(['Last: ' + msg, 'Blocked: %s' % (blocked or 'no'),
                  'Raw pages saved under /workspace/cruise_monitor/raw/.'])
    return {'name': name, 'parsed': len(rows), 'added': added,
            'held': held.get(name, 0), 'site': site_total, 'blocked': blocked}

if __name__ == '__main__':
    # usage: api_ingest.py --all | --ship 世纪传奇号 [--target 189]
    args = sys.argv[1:]
    print('api_ingest ready', args)
