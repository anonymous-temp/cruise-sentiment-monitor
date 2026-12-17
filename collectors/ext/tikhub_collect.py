#!/usr/bin/env python3
"""TikHub 采集（快手为主；其余 6 个社媒平台在主服务不可用时做备份）。

密钥：monitor/api_docs/api_config.local.json 里的 {"tikhub": {"token": "..."}}（只存这里，不打印）。
没有密钥时直接退出并在 status 里写 need_key，不做任何请求。
成本：按 TikHub 公开价目（monitor/api_docs/tikhub/prices.json），每次运行前估算并受 --budget-usd 限制（默认 2 美元）。
输出：sentinel/data/ext/tikhub_<platform>.csv（统一条目格式：内容 + 评论区）。
用法: python3 collectors/ext/tikhub_collect.py [--platforms kuaishou] [--backup] [--budget-usd 2] [--comments-per-post 1]
  --backup  同时用 TikHub 采 抖音/小红书/微博/B站/知乎/视频号（主服务 /health/ready 非 200 时由周采脚本自动加上）
"""
import os, sys, json, time, hashlib, argparse, datetime as dt, re
import urllib.request, urllib.parse
import yaml
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CFG = os.path.join(ROOT, "monitor", "api_docs", "api_config.local.json")
PRICES = os.path.join(ROOT, "monitor", "api_docs", "tikhub", "prices.json")
NORM = os.path.join(ROOT, "sentinel", "data", "ext"); os.makedirs(NORM, exist_ok=True)
STATUS = os.path.join(ROOT, "collectors", "ext", "data", dt.date.today().strftime("%Y%m%d")); os.makedirs(STATUS, exist_ok=True)
BASE = "https://api.tikhub.io"
NAME = {"kuaishou": "快手", "douyin": "抖音", "xhs": "小红书", "weibo": "微博", "bilibili": "B站", "zhihu": "知乎", "wechat_channels": "视频号", "toutiao": "今日头条"}
# 平台 → (搜索端点, 搜索参数构造, 评论端点, 评论参数构造)  —— 均来自 TikHub OpenAPI V5.3.2
EP = {
 "kuaishou": ("GET", "/api/v1/kuaishou/app/search_video_v2", lambda q: {"keyword": q, "pcursor": ""}, "GET", "/api/v1/kuaishou/app/fetch_video_comment", lambda pid: {"photo_id": pid, "pcursor": ""}),
 "douyin":   ("POST", "/api/v1/douyin/search/fetch_video_search_v2", lambda q: {"keyword": q, "cursor": 0, "sort_type": "0", "publish_time": "0"}, "GET", "/api/v1/douyin/web/fetch_video_comments", lambda pid: {"aweme_id": pid, "cursor": 0, "count": 20}),
 "xhs":      ("GET", "/api/v1/xiaohongshu/app_v2/search_notes", lambda q: {"keyword": q, "page": 1, "sort_type": "general"}, "GET", "/api/v1/xiaohongshu/app_v2/get_note_comments", lambda pid: {"note_id": pid}),
 "weibo":    ("GET", "/api/v1/weibo/web_v2/fetch_realtime_search", lambda q: {"query": q, "page": 1}, "GET", "/api/v1/weibo/web_v2/fetch_post_comments", lambda pid: {"id": pid, "count": 20}),
 "bilibili": ("GET", "/api/v1/bilibili/web/fetch_general_search", lambda q: {"keyword": q, "order": "totalrank", "page": 1, "page_size": 20}, "GET", "/api/v1/bilibili/web/fetch_video_comments", lambda pid: {"bv_id": pid, "pn": 1}),
 "zhihu":    ("GET", "/api/v1/zhihu/web/fetch_article_search_v3", lambda q: {"keyword": q, "offset": 0, "limit": 20}, "GET", "/api/v1/zhihu/web/fetch_comment_v5", lambda pid: {"answer_id": pid, "order_by": "score", "limit": 20, "offset": 0}),
 "wechat_channels": ("POST", "/api/v1/wechat_search/v2/fetch_search_videos", lambda q: {"keyword": q, "sort": 0, "publish_time": 0, "offset": 0}, "POST", "/api/v1/wechat_channels/v2/fetch_video_comments", lambda pid: {"object_id": pid}),
}
TEXT_KEYS = ("caption", "desc", "content", "text", "title", "description", "excerpt", "display_title", "raw_text", "comment", "abstract")
ID_KEYS = ("photo_id", "photoId", "aweme_id", "note_id", "id", "mid", "bvid", "objectId", "object_id", "comment_id", "cid")

def price(path, P):
    r = P.get(path); return float(r["endpoint_cost"]) if r else 0.01

def call(tok, meth, path, params):
    url = BASE + path
    h = {"Authorization": "Bearer " + tok, "Accept": "application/json", "User-Agent": "cruise-monitor/1.0"}
    if meth == "GET": r = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), headers=h)
    else: h["Content-Type"] = "application/json"; r = urllib.request.Request(url, data=json.dumps(params).encode(), headers=h)
    with urllib.request.urlopen(r, timeout=60) as resp: return json.loads(resp.read().decode("utf-8", "ignore"))

def walk(o, depth=0):
    """在任意嵌套 JSON 中找“像帖子/评论”的字典：含文本字段 + id 字段。"""
    if depth > 12: return
    if isinstance(o, dict):
        txt = next((o[k] for k in TEXT_KEYS if isinstance(o.get(k), str) and len(o[k]) >= 4), None)
        pid = next((str(o[k]) for k in ID_KEYS if o.get(k) not in (None, "") and not isinstance(o.get(k), (dict, list))), None)
        if txt and pid: yield o, txt, pid
        for v in o.values(): yield from walk(v, depth + 1)
    elif isinstance(o, list):
        for v in o: yield from walk(v, depth + 1)

def num(o, *ks):
    for k in ks:
        v = o.get(k)
        if isinstance(v, (int, float)): return int(v)
        if isinstance(v, str) and v.isdigit(): return int(v)
    return 0

def date_of(o):
    for k in ("create_time", "timestamp", "created_at", "pubdate", "publish_time", "time", "ctime"):
        v = o.get(k)
        if isinstance(v, (int, float)) and v > 1e9: return dt.datetime.fromtimestamp(v / 1000 if v > 1e12 else v).strftime("%Y-%m-%d")
        if isinstance(v, str) and re.match(r"\d{4}-\d{2}-\d{2}", v): return v[:10]
    return ""

def h(*a): return hashlib.md5("|".join(map(str, a)).encode()).hexdigest()[:16]

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--platforms", default="kuaishou"); ap.add_argument("--backup", action="store_true"); ap.add_argument("--auto-backup", action="store_true", help="主社媒服务 /health/ready 非 200 时自动启用 --backup")
    ap.add_argument("--budget-usd", type=float, default=2.0); ap.add_argument("--comments-per-post", type=int, default=1); ap.add_argument("--max-posts-for-comments", type=int, default=8)
    a = ap.parse_args()
    cfg = json.load(open(os.environ.get("CRUISE_API_CONFIG") or CFG)) if os.path.exists(os.environ.get("CRUISE_API_CONFIG") or CFG) else {}
    if os.environ.get("TIKHUB_API_TOKEN"): cfg.setdefault("tikhub", {})["token"] = os.environ["TIKHUB_API_TOKEN"]
    if os.environ.get("SOCIAL_API_BASE_URL"): cfg.setdefault("social", {})["base_url"] = os.environ["SOCIAL_API_BASE_URL"]
    tok = (cfg.get("tikhub") or {}).get("token")
    st = {"tikhub": {}}
    if not tok:
        st["tikhub"] = dict(status="need_key", note="api_config.local.json 中没有 tikhub.token，未发起任何请求")
        json.dump(st, open(os.path.join(STATUS, "tikhub_status.json"), "w"), ensure_ascii=False, indent=1); print(st); return
    if a.auto_backup and not a.backup:
        try:
            sc = cfg.get("social") or {}
            urllib.request.urlopen(sc["base_url"].rstrip("/") + "/health/ready", timeout=20)
        except Exception: a.backup = True
    P = {r["endpoint_uri"]: r for r in json.load(open(PRICES))["data"]} if os.path.exists(PRICES) else {}
    T = yaml.safe_load(open(os.path.join(ROOT, "monitor", "themes.yaml"))); E = yaml.safe_load(open(os.path.join(ROOT, "sentinel", "config", "entities.yaml")))
    queries = []
    for th in T.get("themes", []):
        for q in th.get("social_queries", th.get("queries", []))[:2]: queries.append((q, th.get("name", "")))
    for b, d in E["brands"].items(): queries.append(((d.get("aliases") or [b])[0], "品牌:" + b))
    for q in E.get("risk_queries", [])[:6]: queries.append((q, "风险"))
    queries = list(dict.fromkeys(queries))
    pfs = a.platforms.split(",") + (["douyin", "xhs", "weibo", "bilibili", "zhihu", "wechat_channels"] if a.backup else [])
    spent = 0.0; calls = 0
    for pf in dict.fromkeys(pfs):
        sm, sp, sq, cm, cp, cq = EP[pf]; rows = []; posts = []
        for q, th in queries:
            if spent + price(sp, P) > a.budget_usd: break
            try: J = call(tok, sm, sp, sq(q))
            except Exception as e: st["tikhub"][pf] = dict(status="error", note=str(e)[:200]); break
            spent += price(sp, P); calls += 1; time.sleep(0.3)
            for o, txt, pid in walk(J.get("data")):
                rows.append(dict(item_id=h(pf, pid), source_type="内容", platform=NAME[pf], platform_key=pf, brand_hint="", ship_hint="", title="", text=txt[:4000],
                                 author=str(o.get("user_name") or o.get("nickname") or o.get("author_name") or ""), date=date_of(o), url=str(o.get("share_url") or o.get("url") or ""),
                                 rating="", likes=num(o, "like_count", "digg_count", "liked_count", "likes", "attitudes_count"), comments=num(o, "comment_count", "comments_count", "reply_count"),
                                 shares=num(o, "share_count", "forward_count", "reposts_count"), collects=num(o, "collect_count", "collected_count"), views=num(o, "view_count", "play_count"),
                                 product="", query=q, theme=th, parent_id="", collected_at=dt.date.today().isoformat()))
                posts.append((rows[-1]["comments"], pid, rows[-1]["item_id"], q, th))
        for nc, pid, parent, q, th in sorted(posts, reverse=True)[: a.max_posts_for_comments]:
            if spent + price(cp, P) > a.budget_usd: break
            try: J = call(tok, cm, cp, cq(pid))
            except Exception: continue
            spent += price(cp, P); calls += 1; time.sleep(0.3)
            for o, txt, cid in walk(J.get("data")):
                if cid == pid: continue
                rows.append(dict(item_id=h(pf, pid, cid), source_type="评论区", platform=NAME[pf], platform_key=pf, brand_hint="", ship_hint="", title="", text=txt[:2000],
                                 author="", date=date_of(o), url="", rating="", likes=num(o, "like_count", "digg_count", "likes"), comments=0, shares=0, collects=0, views=0,
                                 product="", query=q, theme=th, parent_id=parent, collected_at=dt.date.today().isoformat()))
        import csv
        seen = set(); rows = [r for r in rows if not (r["item_id"] in seen or seen.add(r["item_id"]))]
        if rows:
            with open(os.path.join(NORM, f"tikhub_{pf}.csv"), "w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, list(rows[0])); w.writeheader(); w.writerows(rows)
        st["tikhub"].setdefault(pf, dict(status="connected", items=len(rows)))
    st["tikhub"]["_calls"] = calls; st["tikhub"]["_est_cost_usd"] = round(spent, 3)
    json.dump(st, open(os.path.join(STATUS, "tikhub_status.json"), "w"), ensure_ascii=False, indent=1); print(json.dumps(st, ensure_ascii=False))

if __name__ == "__main__": main()
