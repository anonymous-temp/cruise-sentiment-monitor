#!/usr/bin/env python3
"""新增 OTA 平台公开数据采集（途牛 / 同程 / 去哪儿）+ 受限平台可达性检查（美团 / 大众点评 / 马蜂窝）。

2026-12-15：同程、去哪儿、美团、大众点评、飞猪改由 collectors/ota/run_ota.py（登录态浏览器采集，带台账与版本）负责；
sentinel/run.py --collect 只用本脚本采途牛。本脚本的同程/去哪儿函数保留作对照，输出评分改为保留原始标志位。

原则：只访问无需登录的公开移动端页面/JSON；低频（每次请求间隔 3–7 秒随机）；
任一来源返回验证页/人机校验/非预期内容 → 立即停止该来源并记为 blocked，不重试、不绕过。
输出：
  collectors/ext/data/<YYYYMMDD>/<src>_products.csv, <src>_reviews.csv, status.json
  sentinel/data/ext/<src>.csv  （sentinel 统一条目格式，供 merge_ext.py 合并进 ext_items.csv）
用法: python3 collectors/ext/ota_ext_collect.py [--sources tuniu,tongcheng,qunar,check] [--max-review-calls 120]
"""
import os, sys, re, json, time, random, csv, hashlib, argparse, datetime as dt
import urllib.request, urllib.parse, ssl
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TODAY = dt.date.today()
OUTD = os.path.join(ROOT, "collectors", "ext", "data", TODAY.strftime("%Y%m%d")); os.makedirs(OUTD, exist_ok=True)
NORM = os.path.join(ROOT, "sentinel", "data", "ext"); os.makedirs(NORM, exist_ok=True)
UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
CTX = ssl.create_default_context()
CHAL = re.compile(r"verifyPageUrl|verify\.meituan|captcha|滑块|安全验证|人机验证|访问异常|请完成验证|punish|probe\.js|_rspj|__jsl", re.I)
E_CFG = yaml.safe_load(open(os.path.join(ROOT, "sentinel", "config", "entities.yaml")))
STATUS = {}; CALLS = {}; REUSE = False; EXCLUDE_BRANDS = set(); ONLY_IDS = set(); MAX_PAGES = 5

class Blocked(Exception): pass
class NetTimeout(Exception): pass

def pause(): time.sleep(random.uniform(3, 7))

def req(src, url, data=None, headers=None, referer=None):
    CALLS[src] = CALLS.get(src, 0) + 1
    h = {"User-Agent": UA, "Accept": "application/json, text/plain, */*", "Accept-Language": "zh-CN,zh;q=0.9"}
    if referer: h["Referer"] = referer
    h.update(headers or {})
    r = urllib.request.Request(url, data=data, headers=h)
    last = None
    for attempt in range(2):  # 超时只再试一次，间隔 8 秒；验证页不重试
        try:
            with urllib.request.urlopen(r, timeout=25, context=CTX) as resp:
                code = resp.status; body = resp.read().decode("utf-8", "ignore"); final = resp.geturl()
            break
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore") if e.fp else ""
            if CHAL.search(body): raise Blocked(f"HTTP {e.code} 验证页")
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = e
            if attempt == 0:
                time.sleep(8); continue
            raise NetTimeout(f"{type(e).__name__}: {e}")
    else:
        raise NetTimeout(str(last))
    if code == 202 or CHAL.search(final) or CHAL.search(body[:5000]):
        raise Blocked(f"HTTP {code} 返回验证/防护页（{final[:80]}）")
    return body

def jreq(src, url, **kw):
    b = req(src, url, **kw)
    try: return json.loads(b)
    except Exception: raise Blocked("返回非 JSON（可能是防护页）：" + b[:80].replace("\n", " "))

# ---------- 品牌/船名识别 ----------
BR = []
for b, d in E_CFG["brands"].items():
    keys = list(d.get("aliases", []))
    for ship, al in (d.get("ships") or {}).items(): keys += [re.sub(r"\(.*\)", "", ship)] + list(al)
    BR.append((b, sorted(set(k for k in keys if k), key=len, reverse=True), d.get("ships") or {}))
CP_MAP = {"世纪游轮": "世纪", "长江黄金游轮": "黄金", "美国维多利亚系列游轮": "美维", "总统游轮": "总统", "长航游轮": "长航", "楚天轮船": "楚天",
          "星际游轮": "星际", "重庆大美游轮": "华夏", "长江行": "长江行", "长江探索": "长江探索"}

# 采集侧补充别名：途牛标题常用「黄金邮轮/总统系列/长江世纪/雅典娜游轮」，实体库主名未覆盖
EXTRA_ALIASES = [("黄金", ["黄金邮轮", "黄金系列", "黄金涉外"]), ("总统", ["总统系列", "总统游船"]),
                 ("世纪", ["长江世纪", "世纪新船"]), ("星际", ["雅典娜游轮", "首航雅典娜", "阿波罗游轮"])]
def brand_of(text, hint=""):
    if hint in CP_MAP: return CP_MAP[hint]
    t = text or ""; found = []
    for b, keys in EXTRA_ALIASES:
        for k in keys:
            if k in t: found.append((t.find(k), b)); break
    for b, keys, _ in BR:
        for k in keys:
            if k in t: found.append((t.find(k), b)); break
    return sorted(found)[0][1] if found else ""

def ships_of(text):
    out = []
    for b, _, ships in BR:
        for ship, al in ships.items():
            if any(a in (text or "") for a in [re.sub(r"\(.*\)", "", ship)] + list(al)): out.append(re.sub(r"\(.*\)", "", ship))
    return "|".join(dict.fromkeys(out))

def iid(*a): return hashlib.md5("|".join(str(x) for x in a).encode()).hexdigest()[:16]

def clean(s):
    import html
    t = re.sub(r"</?[a-zA-Z][^<>]*>|&lt;br\s*/?&gt;|&lt;/?[a-zA-Z]+&gt;", " ", str(s or ""))
    return re.sub(r"\s+", " ", html.unescape(t)).strip()

def item(platform, brand, ship, title, text, date, url, rating, product, likes=0, parent=""):
    return dict(item_id=iid(platform, parent or product, text[:100], date), source_type="商品评价", platform=platform, platform_key="ota", brand_hint=brand, ship_hint=ship,
                title=title[:200], text=text[:4000], author="", date=date, url=url, rating=rating, likes=likes, comments=0, shares=0, collects=0, views=0,
                product=product[:200], query="", theme="OTA评价", parent_id=parent, collected_at=TODAY.isoformat())

def write(name, rows, cols=None):
    p = os.path.join(OUTD, name)
    if not rows: open(p, "w").write(""); return p
    cols = cols or list(dict.fromkeys(k for r in rows for k in r))
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, cols, extrasaction="ignore"); w.writeheader(); w.writerows(rows)
    return p

def write_norm(src, items):
    seen = set(); out = []
    for it in items:
        if it["item_id"] in seen or not it["text"]: continue
        seen.add(it["item_id"]); out.append(it)
    cols = ["item_id", "source_type", "platform", "platform_key", "brand_hint", "ship_hint", "title", "text", "author", "date", "url", "rating", "likes",
            "comments", "shares", "collects", "views", "product", "query", "theme", "parent_id", "collected_at", "rating_raw", "rating_scale"]
    with open(os.path.join(NORM, src + ".csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, cols, extrasaction="ignore"); w.writeheader(); w.writerows(out)
    return len(out)

# ---------- 途牛 ----------
def tuniu(max_review_calls):
    src = "tuniu"; prods = []; revs = []
    lp = os.path.join(OUTD, "tuniu_products.csv")
    if os.path.exists(lp) and os.path.getsize(lp) and REUSE:
        prods = list(csv.DictReader(open(lp, encoding="utf-8-sig")))
        # 复用列表时必须用当前 brand_of/ships_of（含 EXTRA_ALIASES）重打标签并立刻回写，避免沿用旧空品牌而漏采
        for x in prods:
            x["brand"] = brand_of(x["title"]); x["ships"] = ships_of(x["title"])
        write("tuniu_products.csv", prods)
    base = "https://m.tuniu.com/sh/cruise/filter-b0-p0-l9-m0-s2-p{}"
    last = 1; p = 1
    reused = bool(prods)
    while not reused and p <= min(last, 30):
        h = req(src, base.format(p), headers={"Accept": "text/html"}, referer="https://m.tuniu.com/travel/youlun/")
        pages = [int(x) for x in re.findall(r"filter-b0-p0-l9-m0-s2-p(\d+)", h)]
        last = max(pages + [last])
        seg = h[h.find('class="product-list"'):]
        for li in seg.split("<li>")[1:]:
            m = re.search(r'm\.tuniu\.com/cruise/(\d+)', li)
            if not m: continue
            title = clean((re.findall(r'<div class="title">(.*?)</div>', li, re.S) or [""])[0])
            price = (re.findall(r'new-price">￥?(\d+)', li) or [""])[0]
            ncm = (re.findall(r'(\d+)人点评', li) or [""])[0]; sat = (re.findall(r'(\d+)%满意', li) or [""])[0]
            prods.append(dict(platform="途牛", product_id=m.group(1), title=title, brand=brand_of(title), ships=ships_of(title), price_from=price,
                              review_count=ncm, satisfaction_pct=sat, url=f"https://m.tuniu.com/cruise/{m.group(1)}", page=p, collected_at=TODAY.isoformat()))
        p += 1; pause()
    seen = set(); prods = [x for x in prods if not (x["product_id"] in seen or seen.add(x["product_id"]))]
    write("tuniu_products.csv", prods)
    # 评价：只取已识别品牌的产品。先中差评（22/21，可翻页），再取世纪产品「全部」第 1 页（最新）。
    # 每采完一个产品就落盘；连续 2 次超时则保存已采部分并停止，不再循环重试。
    targets = [x for x in prods if x.get("brand") and int(x.get("review_count") or 0) > 0 and x["brand"] not in EXCLUDE_BRANDS]
    if ONLY_IDS: targets = [x for x in targets if x["product_id"] in ONLY_IDS]
    targets.sort(key=lambda x: (x["brand"] != "世纪", -int(x["review_count"] or 0)))
    calls = 0; timeouts = 0; stopped = ""
    existing = os.path.join(OUTD, "tuniu_reviews.csv")
    if os.path.exists(existing) and os.path.getsize(existing):
        revs = list(csv.DictReader(open(existing, encoding="utf-8-sig")))
        print("resume tuniu reviews", len(revs), flush=True)

    def flush_revs():
        seen = set(); out = []
        for r in revs:
            k = (r["product_id"], r["date"], (r.get("text") or "")[:60])
            if k in seen: continue
            seen.add(k); out.append(r)
        write("tuniu_reviews.csv", out)
        n = write_norm("tuniu", [item("途牛", r["brand"], r.get("ships",""), r.get("product_title",""), r["text"], r["date"], r["url"], r.get("rating_5"), r.get("product_title",""), parent=r.get("product_id","")) for r in out])
        return out, n

    done_ids = {r["product_id"] for r in revs}
    for x in targets:
        if x["product_id"] in done_ids: continue
        if calls >= max_review_calls:
            stopped = f"达到调用上限 {max_review_calls}"; break
        types = (22, 21, 0)  # 不满意、一般（翻页，上限 MAX_PAGES）+ 全部第 1 页（最新）
        try:
            for st in types:
                pg = 1
                while calls < max_review_calls:
                    d = json.dumps({"productId": x["product_id"], "selectedType": st, "page": pg}, separators=(",", ":"))
                    J = jreq(src, "https://m.tuniu.com/mapi/tours/getCommentInfo?d=" + urllib.parse.quote(d), referer=f"https://m.tuniu.com/h5/tours/{x['product_id']}/comment/1")
                    calls += 1; timeouts = 0; pause()
                    if J.get("code") != 0: break
                    D = J.get("data") or {}; L = D.get("list") or []
                    for c in L:
                        txt = clean(c.get("content"))
                        if not txt: continue
                        grade = {3: "满意", 2: "一般", 1: "不满意", 0: "不满意"}.get(c.get("compGrade"), "")
                        rating = {3: 5, 2: 3, 1: 1, 0: 1}.get(c.get("compGrade"))
                        reply = " / ".join(clean(r.get("content")) for r in c.get("replyContent") or [])
                        revs.append(dict(platform="途牛", product_id=x["product_id"], brand=x["brand"], ships=x["ships"] or ships_of(txt), date=str(c.get("remarkTime"))[:10],
                                         grade=grade, rating_5=rating, travel_type=c.get("travelTypeName"), text=txt, merchant_reply=reply[:500], product_title=x["title"],
                                         url=x["url"], filter=st))
                    if st == 0 or pg >= int(D.get("pageNum") or 1) or pg >= MAX_PAGES or not L: break
                    pg += 1
        except Blocked:
            flush_revs(); raise
        except NetTimeout as e:
            timeouts += 1
            print("tuniu timeout", x["product_id"], e, "consecutive", timeouts, flush=True)
            if timeouts >= 2:
                stopped = f"连续超时，已保存部分评价后停止：{e}"
                break
            continue
        except Exception as e:
            print("tuniu product skipped", x["product_id"], type(e).__name__, e, flush=True)
        revs, n = flush_revs()
        print("tuniu progress", "calls", calls, "reviews", len(revs), "last", x["product_id"], flush=True)
        if stopped: break
    revs, n = flush_revs()
    out = dict(products=len(prods), brand_products=len(targets), reviews=len(revs), normalized=n, requests=calls)
    if stopped: out["note"] = stopped; out["status_note"] = "partial"
    return out

# ---------- 同程 ----------
def tongcheng(max_review_calls):
    src = "tongcheng"; prods = []; revs = []
    for page in range(1, 6):
        body = urllib.parse.urlencode({"isInit": "true" if page == 1 else "false", "sort": "appLocationNew:asc", "page": page, "pagesize": 60, "crsARId": 8,
                                       "updateList": 1, "updatefilter": 0, "updateShipFilter": 0, "newVersion": 1, "supplierGroup": 1}).encode()
        J = jreq(src, "https://m.ly.com/youlun/fetch/list/getList", data=body, referer="https://m.ly.com/youlun/",
                 headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8", "X-Requested-With": "XMLHttpRequest"})
        L = J.get("lineList") or []
        for x in L:
            prods.append(dict(platform="同程", product_id=x.get("id"), title=x.get("title"), subtitle=x.get("subTitle"), company=x.get("crsCpName"),
                              brand=brand_of(f"{x.get('subTitle')} {x.get('crsSpName')}", x.get("crsCpName")), ship=x.get("crsSpName"), ship_id=x.get("crsSpId"),
                              price_from=x.get("tcPrice"), days=x.get("days"), score=x.get("totalScore"), fav_rate=x.get("favRate"),
                              up_port=x.get("crsUpPtName"), down_port=x.get("crsDownPtName"), next_date=x.get("lineDate"), n_dates=len(x.get("gdList") or []),
                              url=f"https://m.ly.com/cruise/webapp/detail?lineId={x.get('id')}", page=page, collected_at=TODAY.isoformat()))
        total = int(J.get("totalCount") or 0); pause()
        if not L or len(prods) >= total: break
    seen = set(); prods = [x for x in prods if not (x["product_id"] in seen or seen.add(x["product_id"]))]
    write("tongcheng_products.csv", prods)
    # 同程点评按船（cruiseId）聚合
    ships = {}
    for x in prods:
        if x["brand"] and x["ship_id"]: ships.setdefault(x["ship_id"], x)
    order = sorted(ships.values(), key=lambda x: (x["brand"] != "世纪", x["brand"]))
    calls = 0; ship_summary = []
    for x in order:
        pg = 1; tot = None
        while calls < max_review_calls:
            J = jreq(src, "https://m.ly.com/vacation/webapp/comment", data=json.dumps({"project": "youlun", "lineId": int(x["ship_id"]), "pageIndex": pg, "pageSize": 10}).encode(),
                     headers={"Content-Type": "application/json"}, referer=x["url"])
            calls += 1; pause()
            if pg == 1:
                tot = int(J.get("totalCount") or 0)
                ship_summary.append(dict(platform="同程", brand=x["brand"], ship=x["ship"], ship_id=x["ship_id"], review_total=tot, serve_score=J.get("serveScore"),
                                         ai_summary=J.get("summary"), labels="|".join(f"{l.get('labName')}:{l.get('labNum')}" for l in J.get("labs") or [])))
            C = J.get("comments") or []
            old = False
            for c in C:
                txt = clean(c.get("content")); d8 = str(c.get("dpTime"))[:10]
                if not txt: continue
                if d8 < f"{TODAY.year - 1}-01-01": old = True
                rating = {1: 5, 2: 3, 3: 1}.get(c.get("rating"))
                revs.append(dict(platform="同程", ship_id=x["ship_id"], brand=x["brand"], ships=x["ship"], date=d8, rating_flag=c.get("rating"), rating_5=rating,
                                 text=txt, location=c.get("location"), merchant_reply=clean(c.get("sjReply") or c.get("tcReply"))[:500], url=x["url"], product_title=x["title"]))
            if not C or old or pg * 10 >= (tot or 0): break
            pg += 1
    write("tongcheng_ship_summary.csv", ship_summary)
    write("tongcheng_reviews.csv", revs)
    # 同程点评按船共用：标题/产品写船名，不把首个产品标题当作评价事实；评分保留原始标志位（rating 留空，engine 按 tc_flag 只用于情感）
    n = write_norm("tongcheng", [dict(item("同程", r["brand"], r["ships"], r["ships"], r["text"], r["date"], r["url"], None, r["ships"]),
                                      rating_raw=r["rating_flag"], rating_scale="tc_flag") for r in revs])
    return dict(products=len(prods), ships=len(ship_summary), reviews=len(revs), normalized=n)

# ---------- 去哪儿 ----------
def qunar():
    src = "qunar"; prods = []
    qs = ["三峡游轮"] + [a for b, d in E_CFG["brands"].items() for a in (d.get("aliases") or [])[:1]]
    for q in dict.fromkeys(qs):
        url = "https://touch.dujia.qunar.com/list?" + urllib.parse.urlencode({"modules": "list,bookingInfo", "dep": "上海", "query": q, "limit": "0,60"})
        J = jreq(src, url, referer="https://touch.dujia.qunar.com/")
        for r in ((J.get("data") or {}).get("list") or {}).get("results") or []:
            title = r.get("title") or ""
            prods.append(dict(platform="去哪儿", product_id=r.get("id"), query=q, title=title, company=r.get("company"), ship=r.get("shipName"),
                              brand=brand_of(f"{r.get('company') or ''} {title} {r.get('shipName') or ''}"), ships=ships_of(title + " " + str(r.get("shipName") or "")),
                              price_from=r.get("price"), original_price=r.get("originalPrice"), sold_total=r.get("soldCount"), sold_90d=r.get("soldCount90"),
                              sold_15d=r.get("soldCount15"), days=r.get("dayHotelNight"), dep=r.get("dep"), vendor=r.get("wrapperName"), vendor_score=r.get("wrapperScore"),
                              route=r.get("routeSummary"), url=(r.get("jumpInfo") or {}).get("touchUrl") or ("https:" + str(r.get("url") or "")), collected_at=TODAY.isoformat()))
        pause()
    seen = set(); prods = [x for x in prods if not (x["product_id"] in seen or seen.add(x["product_id"]))]
    write("qunar_products.csv", prods)
    return dict(products=len(prods), brand_products=sum(1 for x in prods if x["brand"]), reviews=0,
                note="列表含累计/90天/15天已售与价格；点评需进入详情页，暂未接入")

# ---------- 受限平台：只做一次可达性检查，不尝试任何绕过 ----------
def check():
    res = {}
    for src, url in [("meituan", "https://i.meituan.com/s/%E4%B8%89%E5%B3%A1%E6%B8%B8%E8%BD%AE"), ("dianping", "https://www.dianping.com/search/keyword/2/0_%E6%B8%B8%E8%BD%AE"),
                      ("mafengwo", "https://www.mafengwo.cn/search/q.php?q=%E4%B8%96%E7%BA%AA%E6%B8%B8%E8%BD%AE")]:
        try:
            b = req(src, url, headers={"Accept": "text/html"})
            res[src] = dict(status="reachable_unparsed", note="页面可达但未返回可解析的公开数据，未接入")
        except Blocked as e: res[src] = dict(status="blocked", note=str(e))
        except Exception as e: res[src] = dict(status="error", note=f"{type(e).__name__}: {e}")
        pause()
    return res

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--sources", default="tuniu,tongcheng,qunar,check"); ap.add_argument("--max-review-calls", type=int, default=120)
    ap.add_argument("--reuse-list", action="store_true", help="复用当天已采的产品列表（只补评价）")
    ap.add_argument("--exclude-brands", default="", help="逗号分隔，跳过这些品牌的评价（用于补采竞品）")
    ap.add_argument("--max-pages", type=int, default=5)
    ap.add_argument("--only-ids", default="", help="只采这些产品ID（逗号分隔），不重拉列表、不重采已有评价")
    a = ap.parse_args()
    global MAX_PAGES; MAX_PAGES = a.max_pages
    global REUSE, EXCLUDE_BRANDS, ONLY_IDS; REUSE = a.reuse_list; EXCLUDE_BRANDS = {x for x in a.exclude_brands.split(",") if x}
    ONLY_IDS = {x.strip() for x in a.only_ids.split(",") if x.strip()}
    fns = {"tuniu": lambda: tuniu(a.max_review_calls), "tongcheng": lambda: tongcheng(a.max_review_calls), "qunar": qunar}
    for s in a.sources.split(","):
        t0 = time.time()
        try:
            if s == "check": STATUS.update(check())
            else: STATUS[s] = dict(status="connected", **fns[s]())
        except Blocked as e: STATUS[s] = dict(status="blocked", note=str(e))
        except Exception as e: STATUS[s] = dict(status="error", note=f"{type(e).__name__}: {e}")
        if s in STATUS: STATUS[s]["seconds"] = round(time.time() - t0)
        print(s, STATUS.get(s), flush=True)
    for s, n in CALLS.items(): STATUS.setdefault(s, {})["requests"] = n
    prev = {}
    sp = os.path.join(OUTD, "status.json")
    if os.path.exists(sp): prev = json.load(open(sp))
    prev.update(STATUS); prev["_updated"] = dt.datetime.now().isoformat(timespec="seconds")
    json.dump(prev, open(sp, "w"), ensure_ascii=False, indent=1)
    print(json.dumps(prev, ensure_ascii=False, indent=1))

if __name__ == "__main__": main()
