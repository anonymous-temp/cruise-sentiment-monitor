#!/usr/bin/env python3
"""公开文章页采集：仅打开网页检索得到的公众号文章与知乎公开页。遇验证/空壳立即停止该平台。"""
import os, re, csv, json, time, random, hashlib, datetime as dt
import urllib.parse, urllib.request, urllib.error
from html import unescape
from public_html_collect import (
    OUTD, EXTD, COLS, UA, CHALLENGE, GATE_TITLE, Blocked, log, hid, pause,
    ships_of, norm_date, row, write_csv, fetch
)

TOPIC = re.compile(r"游轮|邮轮|三峡|长江|宜昌|重庆|登船|船票|世纪绿洲|世纪凯歌|世纪荣耀|世纪远航|世纪传奇|世纪梦想|江山如诗|冠达|黄金游轮|美维|总统|长江行|极光号|揽月|长航|华夏神女|楚天|星际|长江探索|长江云帆")

def clean_text(html, content_sel=None):
    h = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", html, flags=re.I)
    if content_sel:
        m = re.search(content_sel, h, re.I)
        if m:
            h = m.group(1)
    t = re.sub(r"<br\s*/?>", "\n", h, flags=re.I)
    t = re.sub(r"</p>|</div>|</h\d>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = unescape(t)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()

def wechat_parse(html, url, meta):
    title = unescape((re.findall(r'<meta[^>]+property="og:title"[^>]+content="([^"]*)"', html, re.I) or
                      re.findall(r"<h1[^>]*id=\"activity-name\"[^>]*>([\s\S]*?)</h1>", html, re.I) or
                      re.findall(r"<title>([^<]+)", html) or [""])[0])
    title = re.sub(r"<[^>]+>", "", title).strip()
    author = unescape((re.findall(r'<meta[^>]+property="og:article:author"[^>]+content="([^"]*)"', html, re.I) or
                       re.findall(r'id="js_name"[^>]*>([\s\S]*?)</a>', html) or
                       re.findall(r'id="js_name"[^>]*>([\s\S]*?)</', html) or
                       re.findall(r'profile_nickname">([^<]+)', html) or [""])[0])
    author = re.sub(r"<[^>]+>", "", author).strip()
    # 时间
    date = ""
    for pat in [r'id="publish_time"[^>]*>([^<]+)', r'\bcreateTime\s*=\s*[\'"](\d{4}-\d{2}-\d{2})',
                r'\bct\s*=\s*[\'"](\d{10})', r'content="(\d{4}-\d{2}-\d{2})[^"]*"\s+property="og:article:published_time"',
                r'property="article:published_time"[^>]+content="([^"]+)"',
                r'var createTime = [\'"]([^\'"]+)']:
        m = re.search(pat, html)
        if m:
            g = m.group(1)
            if g.isdigit() and len(g)==10:
                date = dt.datetime.fromtimestamp(int(g), dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
            else:
                date = norm_date(g[:19].replace("/","-"))
            if date: break
    text = clean_text(html, r'id="js_content"[^>]*>([\s\S]*?)</div>\s*<script|id="js_content"[^>]*>([\s\S]*?)</div>\s*</div>\s*<div id="js_tags"')
    if not text or len(text) < 40:
        text = clean_text(html, r'id="js_content"[^>]*>([\s\S]*?)</div>')
    return row(
        item_id=hid("wechat_mp", url, "内容"),
        source_type="内容", platform="公众号", platform_key="wechat_mp",
        brand_hint=meta.get("brand_hint") or "", ship_hint=ships_of(title + " " + text[:1500]),
        title=title, text=text[:4000], author=author, date=date, url=url,
        query=meta.get("query",""), theme=meta.get("theme",""),
    )

def zhihu_parse(html, url, meta):
    title = unescape((re.findall(r'<meta[^>]+property="og:title"[^>]+content="([^"]*)"', html, re.I) or
                      re.findall(r"<h1[^>]*>([\s\S]*?)</h1>", html) or
                      re.findall(r"<title>([^<]+)", html) or [""])[0])
    title = re.sub(r"<[^>]+>|\s+_?知乎$|\s+-\s+知乎$", "", title).strip()
    author = unescape((re.findall(r'<meta[^>]+property="og:article:author"[^>]+content="([^"]*)"', html, re.I) or
                       re.findall(r'itemProp="name"[^>]+content="([^"]+)"', html) or [""])[0])
    date = ""
    for pat in [r'data-time="(\d{10})"', r'datetime="([^"]+)"', r'itemProp="dateModified"[^>]+content="([^"]+)"',
                r'itemProp="datePublished"[^>]+content="([^"]+)"', r'编辑于\s*(\d{4}-\d{2}-\d{2})',
                r'发布于\s*(\d{4}-\d{2}-\d{2})']:
        m = re.search(pat, html)
        if m:
            g = m.group(1)
            if g.isdigit() and len(g)>=10:
                date = dt.datetime.fromtimestamp(int(g[:10]), dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
            else:
                date = norm_date(g[:19].replace("/","-").replace("T"," "))
            if date: break
    text = clean_text(html, r'class="[^"]*RichText[^"]*"[^>]*>([\s\S]*?)</div>')
    if len(text) < 80:
        text = clean_text(html, r'<article[^>]*>([\s\S]*?)</article>')
    return row(
        item_id=hid("zhihu", url, "内容"),
        source_type="内容", platform="知乎", platform_key="zhihu",
        brand_hint=meta.get("brand_hint") or "", ship_hint=ships_of(title + " " + text[:1500]),
        title=title, text=text[:4000], author=author, date=date, url=url.split("?")[0],
        query=meta.get("query",""), theme=meta.get("theme",""),
    )

def collect(platform):
    urls = json.load(open(os.path.join(OUTD, "public_urls.json")))[platform]
    status = {"platform": platform, "blocked": False, "reason": "", "ok": 0, "skip": [], "items": []}
    out_name = "public_wechat_mp.csv" if platform=="wechat" else "public_zhihu.csv"
    rows = []
    parse = wechat_parse if platform=="wechat" else zhihu_parse
    for i, meta in enumerate(urls, 1):
        url = meta.get("canon") or meta["url"]
        # 知乎：先尝试规范专栏地址，失败再试检索到的地址（各一次，不冲击）
        candidates = [url]
        if platform=="zhihu" and meta.get("canon") and meta.get("url") != meta.get("canon"):
            candidates.append(meta["url"])
        got = None; last_err = ""
        for j, u in enumerate(candidates):
            log(f"{platform} GET {u}")
            pause()
            try:
                st, final, html, title, textish = fetch(u, referer="https://www.baidu.com/")
            except Blocked as e:
                # 单篇验证：记录并停止该平台
                status["blocked"] = True; status["reason"] = str(e)
                log(f"BLOCKED {platform} {e}")
                json.dump(status, open(os.path.join(OUTD, f"{platform}_status.json"), "w"), ensure_ascii=False, indent=1)
                if rows: write_csv(os.path.join(OUTD, out_name), rows)
                return rows, status
            except Exception as e:
                last_err = f"{type(e).__name__}: {e}"
                log(f"{platform} err {u} {last_err}")
                continue
            # 空壳 / 打开墙
            if re.search(r"请在微信客户端打开|该内容已被发布者删除|此内容因违规|内容不存在", html):
                status["skip"].append({"url": u, "reason": "deleted_or_app_only"}); log(f"{platform} skip unavailable {u}")
                break
            if platform=="wechat" and ("id=\"js_content\"" not in html and "js_content" not in html) and len(textish) < 200:
                status["blocked"] = True; status["reason"] = f"empty or gated wechat page title={title[:40]}"
                log(f"BLOCKED wechat empty/gated {title}")
                json.dump(status, open(os.path.join(OUTD, f"{platform}_status.json"), "w"), ensure_ascii=False, indent=1)
                if rows: write_csv(os.path.join(OUTD, out_name), rows)
                return rows, status
            if platform=="zhihu" and re.search(r"登录后才能|打开知乎 App|请求频率过高", html):
                status["blocked"] = True; status["reason"] = f"zhihu wall title={title[:40]}"
                log(f"BLOCKED zhihu wall {title}")
                json.dump(status, open(os.path.join(OUTD, f"{platform}_status.json"), "w"), ensure_ascii=False, indent=1)
                if rows: write_csv(os.path.join(OUTD, out_name), rows)
                return rows, status
            r = parse(html, final.split("?")[0] if "mp.weixin" in final or "zhihu.com" in final else u, meta)
            # 主题相关性：正文或标题需与游轮相关，否则记下但入库并在状态中标注
            blob = r["title"] + r["text"]
            if not TOPIC.search(blob):
                status["skip"].append({"url": u, "reason": "off_topic", "title": r["title"][:60]})
                log(f"{platform} off-topic skip {r['title'][:40]}")
                got = "off"
                break
            if len(r["text"]) < 40 and not r["title"]:
                status["skip"].append({"url": u, "reason": "too_short"}); break
            rows.append(r); status["ok"] += 1; status["items"].append({"title": r["title"][:50], "date": r["date"], "author": r["author"], "n": len(r["text"])})
            log(f"{platform} ok {r['date']} {r['author']} {r['title'][:40]} chars={len(r['text'])}")
            write_csv(os.path.join(OUTD, out_name), rows)
            got = "ok"
            break
        if not got and last_err:
            status["skip"].append({"url": url, "reason": last_err})
    json.dump(status, open(os.path.join(OUTD, f"{platform}_status.json"), "w"), ensure_ascii=False, indent=1)
    return rows, status

if __name__ == "__main__":
    import sys
    plat = sys.argv[1] if len(sys.argv)>1 else "wechat"
    rows, st = collect(plat)
    print("DONE", plat, "ok", st["ok"], "blocked", st["blocked"], "skip", len(st["skip"]))
