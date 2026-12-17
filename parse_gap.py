import sys,re,csv,json,hashlib
sys.path.insert(0,'/workspace/cruise_monitor')
from common import load
AT='/home/box/.cursor/projects/workspace/agent-tools/'
def pid_of(href):
    m=re.search(r'/detail/(p\d+)',href) or re.search(r'/newpackage/c/(\d+)',href)
    return m.group(1) if m else href
def parse_row(x, brand_default=None):
    t=re.sub(r'\s+',' ',x['txt']).strip()
    href=x['href']
    ptype=t.split(' ')[0]
    m=re.search(r'推荐班期[:：]\s*(\d{4} \d{2}-\d{2} \S+)',t)
    dep=m.group(1) if m else ''
    # route: text between product type and '推荐班期'
    rest=t[len(ptype):].strip()
    route=rest.split(' 推荐班期')[0].strip()
    # route without trailing departure-city line
    m=re.search(r'¥\s?([\d,]+)\s?起',t); price=m.group(1).replace(',','') if m else ''
    f=re.search(r'班期特色[:：]\s*(.*?)(?=\s含当地观光|\s含接送|\s全程\d钻|\s含签证|\s含接机|\s纯玩|\s¥|$)',t)
    feat=f.group(1).strip() if f else ''
    tags=[k for k in ['含当地观光','全程5钻酒店','全程4钻酒店','含接送机/站','含接机/站','上门接','纯玩','含签证服务'] if k in t]
    sm=re.search(r'(世纪[^·\s]{1,4}号|黄金\d+号|总统[^·\s]{0,4}号|美维[^·\s]{0,6}号|维多利亚[^·\s]{0,6}号|长江[^·\s]{1,6}号|华夏[^·\s]{0,4}号|长江行[^·\s]{0,4}号)',route)
    ship=sm.group(1) if sm else ''
    brand = '世纪游轮(冠达)' if '世纪' in route[:40] and ('世纪游轮' in route or '世纪' in ship) else ('长江黄金游轮' if '黄金' in route else brand_default)
    dm=re.search(r'(\d+天\d+晚|\d+天)',route)
    return dict(pid=pid_of(href), href=href, ship=ship, brand=brand, route=route, ptype=ptype, dep=dep, price=price, feat=feat, tags='|'.join(tags), raw=t)
