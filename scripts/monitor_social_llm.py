#!/usr/bin/env python3
"""社媒 + 大模型平台监测（冠达世纪游轮）。
用法:
  python3 scripts/monitor_social_llm.py health
  python3 scripts/monitor_social_llm.py social  [--theme T3] [--brands] [--limit N]
  python3 scripts/monitor_social_llm.py llm     [--theme T3] [--brands] [--deep1]
  python3 scripts/monitor_social_llm.py normalize   # raw -> CSV + summary.json
配置: monitor/themes.yaml（主题/查询词/问题），monitor/api_config.local.json（地址/令牌，勿外发）。
所有时间按盒子时区 Asia/Tokyo 记录。
"""
import argparse, csv, datetime as dt, glob, json, os, re, sys, time, hashlib
from urllib.parse import urlparse
import requests, yaml
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from neg_taxonomy import neg_category

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MON = os.path.join(ROOT, "monitor"); SRAW = os.path.join(ROOT, "social", "raw"); LRAW = os.path.join(ROOT, "llm", "raw")
for d in (MON, SRAW, LRAW): os.makedirs(d, exist_ok=True)
LOG = os.path.join(MON, "collection_log.jsonl")

def now(): return dt.datetime.now().astimezone().isoformat(timespec="seconds")
def log(**kw):
    kw["ts"] = now(); open(LOG, "a").write(json.dumps(kw, ensure_ascii=False) + "\n"); print(kw, flush=True)
def cfg():
    """读取本机配置（不入库）。可用环境变量覆盖：CRUISE_API_CONFIG（配置文件路径）、
    SOCIAL_API_TOKEN / LLM_API_TOKEN / TIKHUB_API_TOKEN（令牌）、SOCIAL_API_BASE_URL / LLM_API_BASE_URL（服务地址）。"""
    cands = [os.environ["CRUISE_API_CONFIG"]] if os.environ.get("CRUISE_API_CONFIG") else []
    cands += [os.path.join(MON, "api_docs", "api_config.local.json"), os.path.join(MON, "api_config.local.json")]
    C = None
    for p in cands:
        if os.path.exists(p): C = json.load(open(p)); break
    if C is None: sys.exit("缺少 monitor/api_docs/api_config.local.json（可由 monitor/api_config.local.example.json 复制填写）")
    for k, e in (("social", "SOCIAL_API_TOKEN"), ("llm", "LLM_API_TOKEN"), ("tikhub", "TIKHUB_API_TOKEN")):
        if os.environ.get(e): C.setdefault(k, {})["token"] = os.environ[e]
    for k, e in (("social", "SOCIAL_API_BASE_URL"), ("llm", "LLM_API_BASE_URL")):
        if os.environ.get(e): C.setdefault(k, {})["base_url"] = os.environ[e]
    return C
SUPPORTED_JSON = os.path.join(MON, "supported_platforms.json")
def themes():
    T = yaml.safe_load(open(os.path.join(MON, "themes.yaml")))
    # 并入服务端“可选平台”枚举中新增的平台（由 discover_platforms 写入）；服务端未列出的平台绝不提交，否则整单 422
    try: extra = [p for p in json.load(open(SUPPORTED_JSON)).get("platforms", []) if p not in T["platforms_social"]]
    except Exception: extra = []
    T["platforms_social"] = list(T["platforms_social"]) + extra
    return T

def discover_platforms(save=True):
    """用一个非法平台名触发服务端校验，读取 422 返回的“可选: …”枚举（校验先于依赖检查，服务 503 时同样可用，不创建任务）。"""
    C = cfg()["social"]; s = sess(C)
    r = s.post(s.base + "/api/jobs", json={"query": "世纪游轮", "platform": "__list_platforms__", "minimum_detail_posts": 0, "collect_comments": False}, timeout=30)
    m = re.search(r"可选[:：]\s*([A-Za-z0-9_,\s]+)", r.text)
    if r.status_code != 422 or not m: log(msg="discover_platforms_failed", status=r.status_code); return None
    plats = [x.strip() for x in m.group(1).split(",") if x.strip()]
    if save: json.dump({"checked_at": now(), "service": "social-media-monitor", "platforms": plats}, open(SUPPORTED_JSON, "w"), ensure_ascii=False)
    log(msg="discover_platforms", platforms=plats); return plats
def sess(c):
    s = requests.Session(); s.headers["Authorization"] = "Bearer " + c["token"]; s.base = c["base_url"].rstrip("/"); return s
def slug(*a): return hashlib.md5("|".join(map(str, a)).encode()).hexdigest()[:10]

def health():
    C = cfg(); s = sess(C["social"]); l = sess(C["llm"])
    for name, ss, path in (("social", s, "/health/ready"), ("llm", l, "/health"), ("llm", l, "/providers")):
        try:
            r = ss.get(ss.base + path, timeout=20); log(svc=name, path=path, status=r.status_code, body=r.text[:400])
        except Exception as e: log(svc=name, path=path, error=str(e))

def post_retry(s, url, payload, wait=60, tries=30):
    for _ in range(tries):
        r = s.post(url, json=payload, timeout=60)
        if r.status_code == 429: log(msg="429 queue full, backing off", url=url); time.sleep(wait); continue
        if r.status_code >= 400: raise RuntimeError(f"{r.status_code} {r.text[:300]}")
        return r.json()
    raise RuntimeError("429 persisted")

def run_pool(tasks, submit_fn, poll_fn, save_fn, max_inflight, poll_s=15, timeout_s=1800):
    """tasks: list of (key, payload, meta). 简单的提交-轮询池，断点续跑（已存在的 raw 跳过）。"""
    pending = list(tasks); inflight = {}
    while pending or inflight:
        while pending and len(inflight) < max_inflight:
            key, payload, meta = pending.pop(0)
            try:
                jid = submit_fn(payload); inflight[jid] = (key, meta, time.time()); log(msg="submitted", key=key, id=jid, left=len(pending))
            except Exception as e: log(msg="submit_failed", key=key, error=str(e)); save_fn(key, meta, {"job_status": "submit_failed", "error": str(e)})
        time.sleep(poll_s)
        for jid in list(inflight):
            key, meta, t0 = inflight[jid]
            try: j = poll_fn(jid)
            except Exception as e: log(msg="poll_error", id=jid, error=str(e)); continue
            st = j.get("job_status")
            if st in ("done", "partial", "failed") or time.time() - t0 > timeout_s:
                if st not in ("done", "partial", "failed"): j["job_status"] = "client_timeout"
                save_fn(key, meta, j); log(msg="finished", key=key, status=j.get("job_status")); del inflight[jid]

def social_tasks(T, a):
    tasks = []
    if a.brands or not a.theme:
        for b, bd in T["brands"].items():
            for q in bd["queries"]:
                tasks += [(q, "品牌:" + b, 1)] + ([(q, "品牌:" + b, 2)] if q in bd.get("key_queries_page2", []) else [])
    if not (a.brands and not a.theme):
        for t in T["themes"]:
            if a.theme and t["id"] != a.theme: continue
            tasks += [(q, t["id"], 1) for q in t["social_queries"]]
    return tasks

def social(a):
    C = cfg()["social"]; T = themes(); s = sess(C); d = T["social_defaults"]; out = []
    for q, th, page in social_tasks(T, a):
        for sort in T["sorts"]:
            key = f"{sort}_p{page}_{slug(q, sort, page)}"
            if os.path.exists(os.path.join(SRAW, key + ".json")) and not a.force: continue
            payload = {"query": q, "platforms": T["platforms_social"], "sort_type": sort, "page": page,
                       "minimum_detail_posts": d["minimum_detail_posts"], "minimum_comments_per_post": d.get("minimum_comments_per_post", 10),
                       "collect_comments": True, "include_provider_raw": bool(d.get("include_provider_raw", True))}
            out.append((key, payload, {"query": q, "theme": th, "sort": sort, "page": page}))
    if a.limit: out = out[:a.limit]
    def save(key, meta, j):
        meta = dict(meta, collected_at=now()); json.dump({"meta": meta, "job": j}, open(os.path.join(SRAW, key + ".json"), "w"), ensure_ascii=False)
    run_pool(out, lambda p: post_retry(s, s.base + "/api/jobs", p)["job_id"],
             lambda i: s.get(s.base + f"/api/jobs/{i}", timeout=60).json(), save, max_inflight=a.inflight or 3, poll_s=20, timeout_s=2400)

def llm(a):
    C = cfg()["llm"]; T = themes(); s = sess(C); qs = []
    for t in T["themes"]:
        if a.theme and t["id"] != a.theme: continue
        if a.brands and not a.theme: break
        qs += [(q, t["id"]) for q in t["llm_questions"]]
    if a.brands or not a.theme: qs += [(q, "品牌") for q in T["brand_llm_questions"]]
    deep = 1 if a.deep1 else 0
    if a.deep1:
        th = dict(qs); qs = [(q, th.get(q, "品牌")) for q in T["deep1_subset"]]
    out = []
    for q, th in qs:
        key = f"d{deep}_{slug(q, deep)}"
        if os.path.exists(os.path.join(LRAW, key + ".json")) and not a.force: continue
        out.append((key, {"question": q, "providers": T["providers_llm"], "deep": deep, "new_chat": 1}, {"question": q, "theme": th, "deep": deep}))
    if a.limit: out = out[:a.limit]
    def save(key, meta, j):
        meta = dict(meta, collected_at=now()); json.dump({"meta": meta, "run": j}, open(os.path.join(LRAW, key + ".json"), "w"), ensure_ascii=False)
    run_pool(out, lambda p: post_retry(s, s.base + "/ask", p)["request_id"],
             lambda i: s.get(s.base + f"/runs/{i}", timeout=60).json(), save, max_inflight=a.inflight or 2, poll_s=15, timeout_s=1500)

# ---------- 规范化与分析 ----------
BRAND_RX = {
    "世纪": r"世纪游轮|世纪邮轮|冠达世纪|重庆冠达|冠达游轮|世纪(?:荣耀|远航|凯歌|绿洲|传奇|梦想|神话|宝石|天子|钻石|之星|神女|代表|精华|太阳|帝国)|江山如诗|century\s*cruise",
    "长江行": r"长江行(?!程|走|李|驶|进)|极光号|揽月号",
    "长江黄金": r"长江黄金|黄金(?:[1-9]|一|二|三|五|六|七|八)号|长江记忆|长江奇迹",
    "美维": r"美维|维多利亚(?:游轮|凯|号)|凯(?:珍|娜|悦|蒂|璇|蕾)号",
    "总统": r"总统(?:游轮|邮轮|旗舰)|总统(?:七|八|7|8)号",  # 业务答复：总统6号/2号属楚天系列，七号/八号为名单外
    "长江探索": r"长江探索",
    "长航": r"长航(?:游轮|邮轮|凯旋|系列)|长航集团|长江(?:壹|贰|叁|参)号",
    "重轮": r"重庆轮船|重轮(?:游轮|公司|集团)?|重庆长江轮船|长江云帆",
    "华夏": r"华夏神女|华夏(?:游轮|邮轮)|华夏(?:二|三|五|六|2|3|5|6)号",
    "楚天": r"楚天(?:游轮|邮轮|传奇|仙缘|神女|系列)|长江(?:如歌|神话|发现|传说)|总统(?:二|六|2|6)号",
    "星际": r"星际(?:游轮|邮轮|号|雅典娜|阿波罗|领航|水晶)|长江印象",
    "其他": r"长江三号|长江三峡[0-9]+号",
}
SHIP_RX = r"世纪(?:荣耀|远航|凯歌|绿洲|传奇|梦想|神话|宝石|天子|钻石|之星|神女|代表|精华|太阳|帝国)号?|江山如诗|长江行[·・]?(?:极光|揽月)|极光号|揽月号|黄金[1-9]号|长江记忆|长江奇迹|美维凯\w|凯(?:珍|娜|悦|蒂|璇|蕾)号|总统[一二三四五六七八九0-9]+号|长江探索[0-9一二]?号?|华夏神女[0-9一二三五]号?|楚天(?:传奇|仙缘|神女)号?|长江[叁三壹贰]号|长江云帆号?|长江神话号?"
TAGS = {"服务态度": "服务|管家|态度|热情|贴心|工作人员|客服", "餐饮": "餐|吃|自助|菜|早饭|晚饭|美食|饭", "行程节奏": "行程|节奏|赶|累|时间安排|几天几晚|天[0-9]晚",
 "岸上游导游": "导游|岸上|景点|购物|白帝城|小三峡|神女溪|大坝|丰都|石宝寨|三峡人家|升船机", "房间住宿": "房间|客房|阳台|床|舱房|住宿", "娱乐活动": "表演|演出|活动|讲座|娱乐|晚会|派对|乐园",
 "船况设施": "设施|甲板|泳池|健身|新船|旧船|老船|电梯|硬件|下水", "价格性价比": "价格|贵|便宜|性价比|划算|多少钱|[0-9]+元|费用|预算|优惠", "老人亲子友好": "老人|父母|爸妈|孩子|小孩|亲子|儿童|宝宝|长辈|老年|带娃",
 "卫生霉味": "卫生|霉|脏|异味|干净", "升舱房型": "升舱|套房|房型", "噪音振动": "噪音|吵|振动|震动|发动机|晕船", "WiFi网络": "wifi|WiFi|WIFI|网络|信号"}
NEG = r"失望|后悔|坑|太差|很差|垃圾|不推荐|避雷|别坐|恶心|投诉|骗|不值|糟糕|难吃|霉味|踩雷|无语|差评|吐槽|退款|维权|打伤|推诿|晕船|劝退"
POS = r"推荐|满意|不错|很好|值得|超赞|惊喜|舒服|好评|完美|喜欢|太棒|好吃|贴心|美哭|绝美|超美|安逸|省心|放心|开心"
def tags(t): return "|".join(k for k, p in TAGS.items() if re.search(p, t or "")) or "其他"
def senti(t):
    n, p = len(re.findall(NEG, t or "")), len(re.findall(POS, t or ""))
    return "负向" if n > p else "正向" if p > n else "中性"
def brands_in(t): return "|".join(b for b, rx in BRAND_RX.items() if re.search(rx, t or "", re.I))
def clean(t): return re.sub(r"<[^>]+>|\[话题\]|\[搜索高亮\]", "", str(t or "")).strip()
def ts2d(x):
    try:
        x = float(x); x = x / 1000 if x > 1e11 else x
        return dt.datetime.fromtimestamp(x).strftime("%Y-%m-%d")
    except Exception: return ""
def dig(o, *path):
    for k in path:
        if isinstance(o, dict): o = o.get(k)
        else: return None
    return o
def post_meta(pf, p, collected_at=""):
    """平台差异字段：作者、日期、评论数。"""
    r = p.get("raw_response") or {}; s = r.get("search") or {}
    if pf == "xhs":
        n = s.get("note") or s; return (dig(n, "user", "nickname") or "", ts2d(n.get("timestamp")), n.get("comments_count"))
    if pf == "douyin":
        return (dig(s, "author", "nickname") or "", ts2d(s.get("create_time")), dig(s, "statistics", "comment_count"))
    if pf == "zhihu":
        o = s.get("object") or {}; return (dig(o, "author", "name") or "", ts2d(o.get("created_time")), o.get("comment_count"))
    if pf == "weibo":
        v = s.get("_v2_parsed") or {}; pt = v.get("publish_time") or s.get("created_at") or ""
        m = re.match(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日", pt); d = ""
        if m: d = f"{m.group(1) or 2026}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        elif re.search(r"今天|分钟|小时", pt): d = (collected_at or now())[:10]
        return (v.get("user_name") or dig(s, "user", "screen_name") or "", d, s.get("comments_count"))
    if pf == "bilibili":
        av = s.get("av") or s; return (av.get("author") or "", ts2d(av.get("ptime") or av.get("pubdate")), None)
    if pf == "wechat_channels":
        return (dig(s, "source", "title") or "", ts2d(s.get("pubTime")), None)
    # 未知/新增平台的通用兜底：常见字段名，避免新平台入库后作者、日期为空
    au = dig(s, "author", "nickname") or dig(s, "author", "name") or dig(s, "source", "title") or s.get("author") or s.get("nickname") or s.get("account_name") or ""
    d = ts2d(s.get("publish_time") or s.get("pubTime") or s.get("create_time") or s.get("created_at") or s.get("update_time"))
    return (au if isinstance(au, str) else "", d, s.get("comment_count") or s.get("comments_count"))

def iter_social():
    for f in sorted(glob.glob(os.path.join(SRAW, "*.json"))):
        J = json.load(open(f)); m = J["meta"]; job = J.get("job") or {}; res = job.get("result") or {}
        per = res.get("results") or ({res.get("platform"): res} if res.get("platform") else {})
        yield f, m, job, per

def normalize(a):
    T = themes(); posts, comments, cov = [], [], []
    for f, m, job, per in iter_social():
        prog = job.get("progress") or {}
        for pf in T["platforms_social"]:
            pr = prog.get(pf) or {}; res = per.get(pf) or {}
            cov.append(dict(query=m["query"], theme=m["theme"], sort=m["sort"], page=m["page"], platform=pf, job_status=job.get("job_status"),
                            platform_status=pr.get("status"), post_count=len(res.get("posts") or []), error=str((pr.get("error") or "") or (job.get("error") or ""))[:200],
                            collected_at=m["collected_at"]))
            for p in res.get("posts") or []:
                title, text = clean(p.get("title")), clean(p.get("content"))
                if not text and pf == "xhs": text = clean(dig(p, "raw_response", "search", "note", "desc"))
                full = f"{title} {text}"; au, d, nc = post_meta(pf, p, m.get("collected_at") or "")
                posts.append(dict(platform=pf, query=m["query"], theme=m["theme"], sort=m["sort"], page=m["page"], post_id=p.get("post_id"),
                    brand_mentions=brands_in(full), ships=("|".join(sorted(set(re.findall(SHIP_RX, full))))), title=title[:200], text=text[:3000],
                    author=au, date=d, likes=p.get("likes"), comments=nc if nc is not None else len(p.get("comments") or []), shares=p.get("shares"),
                    collects=p.get("favs"), views=p.get("views"), url=p.get("url"), sentiment=senti(full), tags=tags(full), neg_categories=neg_category(full, senti(full))[0], neg_primary=neg_category(full, senti(full))[1], n_comments_collected=len(p.get("comments") or []),
                    collected_at=m["collected_at"]))
                for c in p.get("comments") or []:
                    ct = clean(c.get("content"))
                    comments.append(dict(platform=pf, query=m["query"], theme=m["theme"], post_id=p.get("post_id"), post_url=p.get("url"), comment_id=c.get("comment_id"),
                        author=c.get("author"), date=str(c.get("time") or "")[:10], likes=c.get("likes"), replies=c.get("replies"), text=ct[:1500],
                        brand_mentions=brands_in(ct), post_brand_mentions=brands_in(full), sentiment=senti(ct), tags=tags(ct), neg_categories=neg_category(ct, senti(ct))[0], neg_primary=neg_category(ct, senti(ct))[1]))
    answers, cites = [], []
    for f in sorted(glob.glob(os.path.join(LRAW, "*.json"))):
        J = json.load(open(f)); m = J["meta"]; run = J.get("run") or {}; res = run.get("result") or {}
        for r in res.get("results") or ([res] if res.get("provider") else []):
            ans = r.get("answer") or ""; pv = r.get("provider")
            pos = {b: (mm.start() if (mm := re.search(rx, ans, re.I)) else -1) for b, rx in BRAND_RX.items() if b != "其他"}
            order = [b for b, i in sorted(pos.items(), key=lambda x: x[1]) if i >= 0]
            sents = [x for x in re.split(r"[。！？\n]", ans) if re.search(BRAND_RX["世纪"], x, re.I)]
            sr = r.get("search_results") or []
            answers.append(dict(provider=pv, theme=m["theme"], question=m["question"], deep=m["deep"], status=r.get("status"), source=r.get("source"),
                error=str(r.get("error") or "")[:200], brands_mentioned="|".join(order), mention_order=">".join(order),
                century_rank=(order.index("世纪") + 1 if "世纪" in order else ""), century_mentions=len(re.findall(BRAND_RX["世纪"], ans, re.I)),
                century_sentiment=(senti("。".join(sents)) if sents else ""), ships_mentioned="|".join(sorted(set(re.findall(SHIP_RX, ans)))),
                n_citations=len(sr), answer_len=len(ans), answer=ans, screenshot_url=r.get("screenshot_url") or "", latency_ms=r.get("latency_ms"),
                collected_at=m["collected_at"]))
            for i, c in enumerate(sr):
                u = c.get("url") or ""
                cites.append(dict(provider=pv, theme=m["theme"], question=m["question"], deep=m["deep"], idx=c.get("index") or i + 1, source=c.get("source") or "",
                    title=clean(c.get("title")), url=u, domain=urlparse(u).netloc.lower().removeprefix("www."), date=c.get("date") or "",
                    brand_mentions=brands_in(f"{c.get('title')} {c.get('snippet')}"), snippet=clean(c.get("snippet"))[:500]))
    for name, rows in (("posts", posts), ("comments", comments), ("llm_answers", answers), ("llm_citations", cites), ("social_coverage", cov)):
        if rows:
            with open(os.path.join(MON, name + ".csv"), "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.DictWriter(fh, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    print({k: len(v) for k, v in dict(posts=posts, comments=comments, answers=answers, cites=cites, cov=cov).items()})

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["health", "social", "llm", "normalize"])
    ap.add_argument("--theme"); ap.add_argument("--brands", action="store_true"); ap.add_argument("--deep1", action="store_true")
    ap.add_argument("--limit", type=int); ap.add_argument("--inflight", type=int); ap.add_argument("--force", action="store_true"); a = ap.parse_args()
    {"health": lambda a: health(), "social": social, "llm": llm, "normalize": normalize}[a.cmd](a)
