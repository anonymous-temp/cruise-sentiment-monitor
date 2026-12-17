#!/usr/bin/env python3
"""公开网页采集：只读公开 HTML 与网页检索结果中的公开页。
遇验证/拦截/空壳立即停止该平台，不绕过、不重试冲击。页与页间隔 12–30 秒。
不使用任何第三方封装或密钥。内部资料。
"""
import os, re, csv, json, time, random, hashlib, datetime as dt, urllib.parse, urllib.request, urllib.error, ssl
from html import unescape
from email.utils import parsedate_to_datetime

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TODAY = dt.date(2026, 11, 28)
ASOF = "20261128"
OUTD = os.path.join(ROOT, "collectors", "ext", "data", ASOF)
EXTD = os.path.join(ROOT, "sentinel", "data", "ext")
os.makedirs(OUTD, exist_ok=True); os.makedirs(EXTD, exist_ok=True)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
COLS = ["item_id","source_type","platform","platform_key","brand_hint","ship_hint","title","text","author","date","url","rating","likes","comments","shares","collects","views","product","query","theme","parent_id","collected_at"]
NOW = dt.datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
CHALLENGE = re.compile(r"验证码|访问验证|人机验证|安全验证|请先登录|请登录后|geetest|captcha|滑动验证|访问过于频繁|请求过于频繁|验证后继续|环境异常|异常访问|visitor.?verify|登录后查看", re.I)
GATE_TITLE = re.compile(r"验证|拦截|频繁|安全检查|access.?denied|just a moment", re.I)

# --- keywords from themes.yaml + entities.yaml (modest set) ---
BILI_QUERIES = [
    # 品牌与船名（世纪优先）
    ("世纪游轮", "世纪", "品牌"),
    ("冠达世纪游轮", "世纪", "品牌"),
    ("世纪远航号", "世纪", "船名"),
    ("世纪凯歌号", "世纪", "船名"),
    ("世纪绿洲号", "世纪", "船名"),
    ("世纪荣耀号", "世纪", "船名"),
    ("世纪传奇号", "世纪", "船名"),
    ("世纪梦想号", "世纪", "船名"),
    ("江山如诗", "世纪", "船名"),
    ("世纪之星 游轮", "世纪", "船名"),
    ("长江行极光号", "长江行", "船名"),
    ("长江行揽月号", "长江行", "船名"),
    ("长江黄金游轮", "黄金", "品牌"),
    ("美维游轮", "美维", "品牌"),
    ("总统游轮", "总统", "品牌"),
    ("长江探索号游轮", "长江探索", "品牌"),
    ("长航游轮", "长航", "品牌"),
    ("长江云帆", "重轮", "船名"),
    ("华夏神女游轮", "华夏", "品牌"),
    ("楚天游轮", "楚天", "品牌"),
    ("星际游轮 长江", "星际", "品牌"),
    # 风险与主题（覆盖面，数量克制）
    ("世纪游轮 投诉", "世纪", "风险"),
    ("世纪游轮 避雷", "世纪", "风险"),
    ("三峡游轮 避雷", "", "风险"),
    ("三峡游轮 投诉", "", "风险"),
    ("三峡游轮哪艘船好", "", "主题"),
    ("带父母 三峡游轮", "", "主题"),
    ("春节 三峡游轮", "", "主题"),
    ("三峡游轮 上水 下水", "", "主题"),
]

SHIP_HINTS = [
    ("世纪梦想", "世纪梦想号"), ("世纪远航", "世纪远航号"), ("世纪绿洲", "世纪绿洲号"),
    ("世纪凯歌", "世纪凯歌号"), ("世纪荣耀", "世纪荣耀号"), ("世纪传奇", "世纪传奇号"),
    ("世纪神话", "世纪神话号"), ("世纪之星", "世纪之星"), ("江山如诗", "世纪江山如诗"),
    ("极光", "长江行·极光"), ("揽月", "长江行·揽月"),
    ("长江奇迹", "长江奇迹"), ("长江记忆", "长江记忆"),
    ("黄金8号", "黄金8号"), ("黄金8", "黄金8号"), ("黄金6号", "黄金6号"), ("黄金5号", "黄金5号"),
    ("黄金3号", "黄金3号"), ("黄金2号", "黄金2号"),
    ("美维凯璇", "美维凯璇"), ("美维凯悦", "美维凯悦"), ("美维凯珍", "美维凯珍"),
    ("美维凯娜", "美维凯娜"), ("美维凯蒂", "美维凯蒂"), ("美维凯蕾", "美维凯蕾"),
    ("总统八号", "总统八号"), ("总统7号", "总统七号"), ("总统七号", "总统七号"),
    ("总统六号", "总统六号"), ("总统6号", "总统六号"), ("总统二号", "总统二号"), ("总统2号", "总统二号"),
    ("长江探索", "长江探索号"), ("长江壹号", "长江壹号"), ("长江贰号", "长江贰号"), ("长江叁号", "长江叁号"),
    ("长江云帆", "长江云帆"), ("华夏五号", "华夏五号"), ("华夏三号", "华夏三号"), ("华夏二号", "华夏二号"),
    ("长江如歌", "长江如歌"), ("长江神话", "长江神话"), ("长江发现", "长江发现"), ("长江传说", "长江传说"),
    ("星际雅典娜", "星际雅典娜"), ("星际阿波罗", "星际阿波罗"), ("星际水晶", "星际水晶"),
    ("星际领航", "星际领航"), ("长江印象", "长江印象"),
]

class Blocked(Exception):
    pass

def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)
    open(os.path.join(OUTD, "public_collect.log"), "a", encoding="utf-8").write(time.strftime("%H:%M:%S") + " " + msg + "\n")

def hid(*a):
    return hashlib.md5("|".join(str(x) for x in a).encode()).hexdigest()[:16]

def pause():
    time.sleep(random.uniform(12, 28))

def ships_of(text):
    t = text or ""
    found = []
    for k, s in SHIP_HINTS:
        if k in t and s not in found:
            found.append(s)
    return "|".join(found)

def norm_date(s, default_year=2026):
    s = (s or "").strip().lstrip("·").strip()
    m = re.search(r"(\d{4})[年\-/](\d{1,2})[月\-/](\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.search(r"(\d{1,2})月(\d{1,2})日", s)
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
        y = default_year
        try:
            x = dt.date(y, mo, d)
        except ValueError:
            return s
        if x > TODAY:
            x = dt.date(y - 1, mo, d)
        return x.isoformat()
    m = re.search(r"(\d+)小时前|(\d+)分钟前|刚刚", s)
    if m:
        return TODAY.isoformat()
    m = re.search(r"(\d+)天前", s)
    if m:
        return (TODAY - dt.timedelta(days=int(m.group(1)))).isoformat()
    return s[:10] if re.match(r"\d{4}-\d{2}-\d{2}", s or "") else ""

def views_num(s):
    s = (s or "").replace(",", "").strip()
    m = re.search(r"([\d.]+)\s*万", s)
    if m:
        return str(int(float(m.group(1)) * 10000))
    m = re.search(r"(\d+)", s)
    return m.group(1) if m else ""

def row(**kw):
    r = {c: "" for c in COLS}
    r.update(kw)
    r["collected_at"] = r.get("collected_at") or NOW
    r["item_id"] = r.get("item_id") or hid(r["platform"], r.get("url") or r.get("title"), r.get("text","")[:80], r.get("source_type"))
    return r

def write_csv(path, rows):
    # 按 item_id 去重，后写覆盖
    seen = {}
    if os.path.exists(path) and os.path.getsize(path):
        for r in csv.DictReader(open(path, encoding="utf-8-sig")):
            seen[r["item_id"]] = r
    for r in rows:
        seen[r["item_id"]] = r
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader(); w.writerows(seen.values())
    return len(seen)

def fetch(url, referer=""):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Referer": referer or url,
    })
    try:
        r = urllib.request.urlopen(req, timeout=25)
        raw = r.read()
        status = r.status
        final = r.geturl()
        ctype = r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        body = e.read()[:2000].decode("utf-8", "ignore")
        if e.code in (403, 412, 429, 451) or CHALLENGE.search(body):
            raise Blocked(f"HTTP {e.code} {url}")
        raise
    except Exception as e:
        raise
    h = raw.decode("utf-8", "ignore")
    title = (re.findall(r"<title>([^<]+)", h) or [""])[0]
    # 空 JavaScript 壳：几乎没有正文、只有脚本，且没有本页应有的内容标记
    textish = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", "", h, flags=re.I)
    textish = re.sub(r"<[^>]+>", " ", textish)
    if CHALLENGE.search(h[:8000] + " " + title) or GATE_TITLE.search(title):
        raise Blocked(f"challenge title={title[:40]} url={url}")
    if len(raw) < 800 and "html" in ctype:
        raise Blocked(f"empty/short page {len(raw)} {url}")
    return status, final, h, title, textish

# ---------------- Bilibili public search HTML ----------------
def parse_bili_search(html, query, theme, brand_hint):
    from bs4 import BeautifulSoup as bs
    soup = bs(html, "html.parser")
    official = {}
    uc = soup.select_one(".b-user-video-card")
    if uc:
        name = (uc.select_one("h2, .user-name, a[href*='space.bilibili']") or type("x",(),{"get_text":lambda *a,**k:""})()).get_text(" ", strip=True)
        desc = (uc.select_one(".user-video-desc") or type("x",(),{"get_text":lambda *a,**k:""})()).get_text(" ", strip=True)
        mid_m = re.search(r"space\.bilibili\.com(?:/zh-Hans)?/(\d+)", str(uc))
        official = {"author": re.sub(r"\s*\+\s*关注", "", name).strip() or brand_hint, "desc": desc, "mid": mid_m.group(1) if mid_m else ""}
        # 该名片下的视频若缺作者，用官方号名
        official_bvs = set(re.findall(r"(BV[0-9A-Za-z]+)", "".join(a.get("href") or "" for a in uc.select("a[href*='/video/BV']"))))
    else:
        official_bvs = set()
    rows = []
    seen = set()
    for c in soup.select("div.bili-video-card"):
        a = c.select_one("a[href*='/video/BV']")
        if not a:
            continue
        m = re.search(r"(BV[0-9A-Za-z]+)", a.get("href") or "")
        if not m or m.group(1) in seen:
            continue
        bvid = m.group(1); seen.add(bvid)
        tit_el = c.select_one(".bili-video-card__info--tit")
        title = (tit_el.get("title") or tit_el.get_text(" ", strip=True)) if tit_el else (a.get("title") or "")
        author = (c.select_one(".bili-video-card__info--author") or type("x",(),{"get_text":lambda *a,**k:""})()).get_text(" ", strip=True)
        date_raw = (c.select_one(".bili-video-card__info--date") or type("x",(),{"get_text":lambda *a,**k:""})()).get_text(" ", strip=True)
        mid = ""
        sp = c.select_one("a[href*='space.bilibili.com']")
        if sp:
            mm = re.search(r"(\d+)", sp.get("href") or "")
            mid = mm.group(1) if mm else ""
        if not author and bvid in official_bvs:
            author = official.get("author") or ""
            mid = mid or official.get("mid") or ""
        # 播放量：统计区第一个数字
        vtxt = ""
        st = c.select_one(".bili-video-card__stats--left, .bili-video-card__stats")
        if st:
            vtxt = st.get_text(" ", strip=True)
        url = "https://www.bilibili.com/video/" + bvid
        blob = f"{title} {author}"
        rows.append(row(
            item_id=hid("bilibili", bvid, "内容"),
            source_type="内容", platform="B站", platform_key="bilibili",
            brand_hint=brand_hint, ship_hint=ships_of(blob),
            title=title, text="", author=author, date=norm_date(date_raw),
            url=url, views=views_num(vtxt), query=query, theme=theme,
            product=f"mid:{mid}" if mid else "",
        ))
        # 把未解析日期暂存在 product 旁：写入原始日期到 text 以便复核
        if not rows[-1]["date"]:
            rows[-1]["text"] = date_raw
        else:
            rows[-1]["text"] = title  # 检索页无简介时先用标题，详情页再补
    return rows, official

def bili_collect():
    status = {"platform": "bilibili", "blocked": False, "reason": "", "pages": 0, "queries": []}
    all_rows = []
    seen_bv = set()
    # 已有第一页缓存（本次会话已确认 200 且无验证）：直接解析，不再请求
    cache = "/tmp/public_collect/bili_search_shiji.html"
    if os.path.exists(cache):
        html = open(cache, encoding="utf-8").read()
        rows, official = parse_bili_search(html, "世纪游轮", "品牌", "世纪")
        for r in rows:
            bv = re.search(r"(BV[0-9A-Za-z]+)", r["url"])
            if bv:
                seen_bv.add(bv.group(1))
        all_rows.extend(rows)
        status["pages"] += 1
        status["official"] = official
        status["queries"].append({"q": "世纪游轮", "n": len(rows), "page": 1, "cached": True})
        log(f"bili cache 世纪游轮 page1 n={len(rows)} official={official}")
        write_csv(os.path.join(OUTD, "public_bilibili.csv"), all_rows)

    def one(q, brand, theme, extra=""):
        nonlocal all_rows
        url = "https://search.bilibili.com/all?keyword=" + urllib.parse.quote(q) + extra
        log(f"bili GET {q} {extra or 'default'}")
        pause()
        try:
            st, final, html, title, textish = fetch(url, referer="https://search.bilibili.com/")
        except Blocked as e:
            status["blocked"] = True; status["reason"] = str(e)
            log(f"BLOCKED bili {e}")
            return False
        except Exception as e:
            log(f"bili err {q} {type(e).__name__}: {e}")
            status["queries"].append({"q": q, "err": str(e)[:120]})
            return True  # 单次网络失败不视为整站封锁，但不重试该词
        # 空壳：搜索页应有 video-card 或明确无结果
        if "bili-video-card" not in html and "没有找到" not in html and "暂无数据" not in html and "没有与" not in html:
            # 可能是空壳
            if "bili-video-card__skeleton" in html and not re.search(r"BV[0-9A-Za-z]+", html):
                status["blocked"] = True; status["reason"] = "empty JS shell"
                log("BLOCKED bili empty JS shell")
                return False
        rows, official = parse_bili_search(html, q, theme, brand)
        new = 0
        for r in rows:
            bv = re.search(r"(BV[0-9A-Za-z]+)", r["url"])
            key = bv.group(1) if bv else r["item_id"]
            if key in seen_bv:
                continue
            seen_bv.add(key); all_rows.append(r); new += 1
        status["pages"] += 1
        status["queries"].append({"q": q, "extra": extra, "n": len(rows), "new": new, "title": title[:40]})
        log(f"bili {q}{extra} cards={len(rows)} new={new} total={len(all_rows)}")
        write_csv(os.path.join(OUTD, "public_bilibili.csv"), all_rows)
        open(os.path.join(OUTD, f"_raw_bili_{len(status['queries']):02d}.meta.json"), "w").write(json.dumps({"url": url, "final": final, "title": title, "n": len(rows)}, ensure_ascii=False))
        return True

    # 最新排序，优先覆盖 11 月中旬至今
    if not one("世纪游轮", "世纪", "品牌", "&order=pubdate"):
        json.dump(status, open(os.path.join(OUTD, "bili_status.json"), "w"), ensure_ascii=False, indent=1)
        return all_rows, status
    # 其余词只取默认综合页（一页），控制总量
    for q, brand, theme in BILI_QUERIES:
        if q == "世纪游轮":
            continue
        if not one(q, brand, theme, ""):
            break
    json.dump(status, open(os.path.join(OUTD, "bili_status.json"), "w"), ensure_ascii=False, indent=1)
    return all_rows, status


def enrich_bili_videos(rows, status, max_pages=18):
    """只对 2026-11-15 至今（及少量官方号近期）的稿件打开公开视频页，补简介与互动数字。评论仅当页面上直接可见时采集。"""
    targets = []
    for r in rows:
        d = r.get("date") or ""
        official = (r.get("author") == "世纪游轮") or ("489394094" in (r.get("product") or ""))
        if d >= "2026-11-15" or (official and d >= "2026-10-01"):
            targets.append(r)
    # 去重保持顺序，限制数量
    seen = set(); uniq = []
    for r in targets:
        if r["url"] in seen: continue
        seen.add(r["url"]); uniq.append(r)
    uniq = uniq[:max_pages]
    log(f"bili detail targets {len(uniq)} (cap {max_pages})")
    comments = []
    status["detail"] = {"tried": 0, "ok": 0, "comments": 0, "blocked": False}
    for r in uniq:
        pause()
        status["detail"]["tried"] += 1
        try:
            st, final, html, title, textish = fetch(r["url"], referer="https://search.bilibili.com/")
        except Blocked as e:
            status["detail"]["blocked"] = True; status["detail"]["reason"] = str(e)
            log(f"BLOCKED bili video {e}")
            break
        except Exception as e:
            log(f"bili video err {r['url']} {e}")
            continue
        # 简介
        desc = ""
        m = re.search(r'<meta[^>]+name="description"[^>]+content="([^"]*)"', html, re.I)
        if m: desc = unescape(m.group(1))
        if not desc:
            m = re.search(r'<span[^>]*class="[^"]*desc[^"]*"[^>]*>([\s\S]*?)</span>', html)
            if m: desc = re.sub(r"<[^>]+>", "", m.group(1)).strip()
        # 互动
        likes = re.search(r'"like"\s*:\s*(\d+)', html)
        coins = re.search(r'"coin"\s*:\s*(\d+)', html)
        fav = re.search(r'"favorite"\s*:\s*(\d+)', html)
        share = re.search(r'"share"\s*:\s*(\d+)', html)
        cmt = re.search(r'"reply"\s*:\s*(\d+)', html)
        views = re.search(r'"view"\s*:\s*(\d+)', html)
        pub = re.search(r'"pubdate"\s*:\s*(\d+)', html)
        if desc:
            r["text"] = desc[:4000]
        if likes: r["likes"] = likes.group(1)
        if share: r["shares"] = share.group(1)
        if fav: r["collects"] = fav.group(1)
        if cmt: r["comments"] = cmt.group(1)
        if views: r["views"] = views.group(1)
        if pub:
            r["date"] = dt.datetime.fromtimestamp(int(pub.group(1)), dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
        # 页面可见评论（不另调未公开约定的评论接口）
        visible = []
        for blk in re.findall(r'class="[^"]*reply-item[^"]*"[\s\S]{0,800}', html)[:20]:
            t = re.sub(r"<[^>]+>", " ", blk)
            t = re.sub(r"\s+", " ", t).strip()
            if len(t) >= 8:
                visible.append(t)
        # 有些页面把评论写在初始数据里的 content 字段，但那往往来自内部脚本；只取可见 DOM 评论文本
        for t in visible:
            comments.append(row(
                item_id=hid("bilibili", r["url"], t[:80], "评论区"),
                source_type="评论区", platform="B站", platform_key="bilibili",
                brand_hint=r.get("brand_hint",""), ship_hint=r.get("ship_hint",""),
                title="", text=t[:2000], author="", date="", url=r["url"],
                query=r.get("query",""), theme=r.get("theme",""), parent_id=r["item_id"],
            ))
        status["detail"]["ok"] += 1
        status["detail"]["comments"] = len(comments)
        log(f"bili detail {r['url'].rsplit('/',1)[-1] or r['url'][-12:]} desc={len(desc)} vis_cmt={len(visible)} date={r['date']}")
        write_csv(os.path.join(OUTD, "public_bilibili.csv"), rows + comments)
    status["detail"]["comments"] = len(comments)
    json.dump(status, open(os.path.join(OUTD, "bili_status.json"), "w"), ensure_ascii=False, indent=1)
    return rows + comments, status

if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "bili-search"
    if cmd == "bili-search":
        rows, st = bili_collect()
        print("SEARCH_DONE", len(rows), "blocked", st.get("blocked"))
    elif cmd == "bili-detail":
        path = os.path.join(OUTD, "public_bilibili.csv")
        rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
        st = json.load(open(os.path.join(OUTD, "bili_status.json"))) if os.path.exists(os.path.join(OUTD, "bili_status.json")) else {}
        rows, st = enrich_bili_videos(rows, st)
        print("DETAIL_DONE", len(rows), "blocked", st.get("detail",{}).get("blocked"))
    else:
        print("usage: bili-search | bili-detail")
