import sys,re,csv,hashlib
sys.path.insert(0,'/workspace/cruise_monitor')
from common import load
AT='/home/box/.cursor/projects/workspace/agent-tools/'
COLS=['platform','brand','ship','ship_site_rating','ship_site_review_count','product_title','product_type','next_departure_shown','price_cny_from_per_person','price_note','sales_count','feature_text','tags','listing_url','list_page_no']
def pid_of(href):
    m=re.search(r'/detail/(p\d+)',href) or re.search(r'/newpackage/c/(\d+)',href)
    return m.group(1) if m else href
def parse(x):
    t=re.sub(r'\s+',' ',x['txt']).strip(); href=x['href']
    ptype=t.split(' ')[0]
    rest=t[len(ptype):].strip()
    route=rest.split(' 推荐班期')[0].strip()
    m=re.match(r'(.+?\d+天\d+晚)',route); title=m.group(1) if m else route
    m=re.search(r'推荐班期[:：]\s*(\d{4} \d{2}-\d{2}(?: 周.)?)',t); dep=m.group(1) if m else ''
    m=re.search(r'¥\s?([\d,]+)\s?起',t); price=m.group(1).replace(',','') if m else ''
    f=re.search(r'班期特色[:：]\s*(.*?)(?=\s含当地观光|\s含接送|\s全程\d钻|\s含签证|\s含接机|\s纯玩|\s¥|$)',t)
    feat=f.group(1).strip() if f else ''
    tags='|'.join(k for k in ['含当地观光','全程5钻酒店','全程4钻酒店','含接送机/站','含接机/站','上门接','纯玩','含签证服务'] if k in t)
    sm=re.search(r'(世纪[^·\s]{1,5}号|世纪江山如诗|世纪之星|黄金\d+号|长江记忆|长江奇迹|总统[^·\s]{0,4}号|美维[^·\s]{0,6}号|维多利亚[^·\s]{0,6}号|长江[^·\s]{1,6}号)',route)
    ship=sm.group(1) if sm else ''
    if '世纪' in route: brand='世纪游轮(冠达)'
    elif '黄金' in route or '长江记忆' in route or '长江奇迹' in route: brand='长江黄金游轮'
    else: brand='OTHER'
    url = 'https://vacations.ctrip.com/travel/detail/%s/'%pid_of(href) if '/detail/p' in href else href
    return dict(pid=pid_of(href),brand=brand,ship=ship,product_title=title,product_type=ptype,next_departure_shown=dep,price=price,feat=feat,tags=tags,url=url,p=str(x.get('p','')),route=route)
def parse_file(name):
    d=load(name); rows=d['rows'] if isinstance(d,dict) else d
    return [parse(x) for x in rows]
