#!/usr/bin/env python3
"""公开源补充采集原型（评估用，未接入 sentinel，无定时）。
子命令:
  news         Google 新闻 RSS + Bing 新闻 RSS（官方 RSS 输出），按品牌/船名/风险词检索，输出统一 22 列 CSV
  xhs-notes    对“已知小红书公开笔记 URL”读取公开页内嵌数据（正文/点赞/评论/收藏/发布时间）；URL 来自 Parallel 检索结果
  parallel     用 Parallel Search API（需环境变量 PARALLEL_API_KEY；缺 key 则退出，不尝试其他途径）做限定域名/关键词发现
规则: 仅普通 Fetcher(无伪装头/无代理/无验证码处理)；同站间隔>=6s；每站<=20次；遇登录/验证/空壳/403 立即停该站不重试。
输出: sample_data/*.csv（不写 monitor/ 或 sentinel/ 任何现有文件）"""
import argparse, csv, glob, hashlib, html, json, os, re, sys, time, datetime as dt, email.utils
from urllib.parse import quote, urlparse
HERE = os.path.dirname(os.path.abspath(__file__)); OUT = os.path.join(HERE, "sample_data"); os.makedirs(OUT, exist_ok=True)
COLS = "item_id,source_type,platform,platform_key,brand_hint,ship_hint,title,text,author,date,url,rating,likes,comments,shares,collects,views,product,query,theme,parent_id,collected_at".split(",")
BRANDS = [("世纪", "世纪游轮|冠达世纪|世纪(梦想|远航|凯歌|荣耀|绿洲|传奇|神话|之星)|江山如诗"), ("长江探索", "长江探索"), ("长江行", "长江行|极光号|揽月号"),
          ("长航", "长航"), ("重轮", "重庆轮船|重轮"), ("美维", "美维|维多利亚"), ("黄金", "黄金游轮|长江黄金"), ("华夏", "华夏神女|华夏国际"),
          ("楚天", "楚天|总统(二|六)号"), ("星际", "星际游轮|长江星际")]
SHIPS = "世纪梦想|世纪远航|世纪凯歌|世纪荣耀|世纪绿洲|世纪传奇|世纪神话|江山如诗|世纪之星"
NEWS_QUERIES = [("\"世纪游轮\"", "品牌"), ("\"冠达世纪\"", "品牌"), ("世纪游轮 投诉", "风险"), ("世纪梦想号", "船名"), ("\"长江探索\" 游轮", "品牌"),
                ("\"长江行\" 游轮", "品牌"), ("美维凯悦 游轮", "品牌"), ("长江黄金游轮", "品牌"), ("华夏神女 游轮", "品牌"), ("总统游轮 长江", "品牌")]
WALL = re.compile(r"登录|扫码登录|验证码|滑块|安全验证|访客|Visitor|captcha|人机|访问受限|拒绝访问|Access Denied|系统忙|异常访问", re.I)
_last, _n, _stopped = {}, {}, set()

class Stop(Exception): pass
def get(url, min_gap=6, quota=20):
    from scrapling.fetchers import Fetcher
    h = urlparse(url).netloc
    if h in _stopped: raise Stop(h + " stopped")
    if _n.get(h, 0) >= quota: raise Stop(h + " quota")
    w = min_gap - (time.time() - _last.get(h, 0))
    if w > 0: time.sleep(w)
    _n[h] = _n.get(h, 0) + 1; _last[h] = time.time()
    p = Fetcher.get(url, timeout=25, stealthy_headers=False, follow_redirects=True)
    body = p.body if isinstance(p.body, (bytes, bytearray)) else str(p.body).encode()
    txt = body.decode("utf-8", "ignore")
    plain = re.sub(r"<[^>]+>", " ", txt)
    if p.status in (401, 403, 412, 418, 429, 503) or (len(plain) < 1500 and WALL.search(plain)) or len(plain.strip()) < 50:
        _stopped.add(h); raise Stop(f"{h} wall/empty status={p.status}")
    return txt

def brand_of(s):
    for b, pat in BRANDS:
        if re.search(pat, s): return b
    return ""
def row(**k):
    r = {c: "" for c in COLS}; r.update(k)
    r["item_id"] = hashlib.md5((r["platform_key"] + r["url"] + r["title"]).encode()).hexdigest()[:16]
    r["collected_at"] = dt.datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    r["brand_hint"] = r["brand_hint"] or brand_of(r["title"] + r["text"]); 
    m = re.search(SHIPS, r["title"] + r["text"]); r["ship_hint"] = (m.group(0) + "号") if m and not m.group(0).endswith("如诗") and not m.group(0).endswith("之星") else (m.group(0) if m else "")
    return r
def wr(name, rows):
    p = os.path.join(OUT, name)
    with open(p, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, COLS); w.writeheader(); w.writerows(rows)
    print("wrote", p, len(rows)); return p

def rss_items(xml):
    for it in re.findall(r"<item>(.*?)</item>", xml, re.S):
        g = lambda k: html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", (re.search(rf"<{k}[^>]*>(.*?)</{k}>", it, re.S) or [0, ""])[1])).strip()
        d = ""
        try: d = email.utils.parsedate_to_datetime(g("pubDate")).astimezone(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
        except Exception: pass
        yield dict(title=g("title"), link=g("link"), desc=re.sub(r"<[^>]+>", " ", g("description")).strip(), date=d, source=re.sub(r"<[^>]+>", "", g("source")))

def cmd_news(a):
    rows, seen = [], set()
    for q, th in NEWS_QUERIES:
        for tag, url in (("Google新闻", f"https://news.google.com/rss/search?q={quote(q + ' when:' + a.days + 'd')}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"),
                         ("Bing新闻", f"https://www.bing.com/news/search?q={quote(q)}&format=rss")):
            try: xml = get(url)
            except Stop as e: print("STOP", e); continue
            except Exception as e: print("ERR", tag, q, str(e)[:80]); continue
            for it in rss_items(xml):
                key = re.sub(r"\W", "", it["title"])[:30]
                if key in seen: continue
                seen.add(key)
                rows.append(row(source_type="内容", platform="新闻", platform_key="news", title=it["title"], text=it["desc"] or it["title"], author=it["source"], date=it["date"], url=it["link"], query=q, theme=th, product=tag))
    rows = [r for r in rows if r["brand_hint"] or r["ship_hint"] or re.search("游轮|邮轮|三峡", r["title"] + r["text"])]
    wr("news_rss_sample.csv", rows)

def cmd_xhs(a):
    urls = list(a.urls)
    for f in glob.glob(os.path.join(HERE, "parallel_raw", "*.json")):
        urls += re.findall(r'"url": "(https://www\.xiaohongshu\.com/explore/[0-9a-f]+)"', open(f, encoding="utf-8").read())
    urls = list(dict.fromkeys(urls))
    rows = []
    for u in urls[: a.max]:
        nid = u.rstrip("/").split("/")[-1]
        cache = os.path.join(HERE, "scrapling_out", f"xhsnote_{nid}.html")
        try: t = open(cache, encoding="utf-8").read() if (os.path.exists(cache) and not a.live) else get(f"https://www.rednote.com/discovery/item/{nid}")
        except Stop as e: print("STOP", e); break
        except Exception as e: print("ERR", e); continue
        open(cache, "w", encoding="utf-8").write(t)
        g = lambda pat: (re.search(pat, t) or [0, ""])[1]
        title = html.unescape(g(r'<meta[^>]+property="og:title"[^>]+content="([^"]*)"')).replace(" - rednote", "")
        desc = html.unescape(g(r'<meta[^>]+name="description"[^>]+content="([^"]*)"'))
        ts = g(r'"time":(\d{13})'); d = dt.datetime.fromtimestamp(int(ts) / 1000, dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d") if ts else ""
        rows.append(row(source_type="内容", platform="小红书", platform_key="xhs", title=title, text=desc, date=d, url=u, likes=g(r'likedCount":"(\d+)"'),
                        comments=g(r'commentCount":"(\d+)"'), collects=g(r'collectedCount":"(\d+)"'), shares=g(r'shareCount":"(\d+)"'), query="parallel_discovery", theme="发现"))
    wr("xhs_notes_sample.csv", rows)

def cmd_parallel(a):
    key = os.environ.get("PARALLEL_API_KEY")
    if not key: sys.exit("缺 PARALLEL_API_KEY：未提供则不执行（MCP 工具只能在 agent 内调用，脚本需 API key）")
    import urllib.request
    rows = []
    for q, th, dom in [("世纪游轮 梦想号 体验", "船名", []), ("世纪游轮 投诉 退款", "风险", []), ("长江游轮 长江行 长江探索 评价", "竞品", [])]:
        body = {"objective": f"Find recent Chinese web pages (news, reviews, complaints) about: {q}", "search_queries": [q],
                "advanced_settings": {"max_results": 10, **({"source_policy": {"include_domains": dom}} if dom else {})}}
        req = urllib.request.Request("https://api.parallel.ai/v1/search", json.dumps(body).encode(), {"Content-Type": "application/json", "x-api-key": key})
        r = json.load(urllib.request.urlopen(req, timeout=60)); time.sleep(2)
        for x in r.get("results", []):
            rows.append(row(source_type="内容", platform="Parallel检索", platform_key="parallel", title=x.get("title") or "", text=" ".join(x.get("excerpts") or [])[:1500], date=x.get("publish_date") or "", url=x["url"], query=q, theme=th))
    wr("parallel_api_sample.csv", rows)

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); sp = ap.add_subparsers(dest="cmd", required=True)
    n = sp.add_parser("news"); n.add_argument("--days", default="30"); n.set_defaults(f=cmd_news)
    x = sp.add_parser("xhs-notes"); x.add_argument("--urls", nargs="*", default=[]); x.add_argument("--max", type=int, default=5); x.add_argument("--live", action="store_true"); x.set_defaults(f=cmd_xhs)
    sp.add_parser("parallel").set_defaults(f=cmd_parallel)
    a = ap.parse_args(); a.f(a)
