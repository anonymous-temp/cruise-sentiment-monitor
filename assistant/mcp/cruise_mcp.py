#!/usr/bin/env python3
"""世纪游轮舆情助手的只读 MCP 工具服务（stdio，JSON-RPC 2.0，按行分隔；仅用标准库）。

数据来源（全部以 sqlite `mode=ro` 打开，工具不会写任何东西）：
  $CRUISE_ROOT/sentinel/data/sentinel.db  items / events / cases / case_log / alerts / watch_hits
  $CRUISE_ROOT/sentinel/data/collect.db   runs / run_objects / reviews / product_snapshots / index_daily
                                          social_items / hotlist_snapshots / social_engagement / tikhub_calls
CRUISE_ROOT 默认 /srv/cruise-monitor/app；CRUISE_SENTINEL_DB / CRUISE_COLLECT_DB 可单独覆盖。

约定：每个工具返回紧凑 JSON 文本；行数有上限；表或库不存在时返回 {"missing": [...]}，
让模型如实说“缺数据”，而不是编数字。日期一律按北京时间（UTC+8）。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sqlite3
import subprocess
import sys
import traceback

SERVER_NAME = "cruise-monitor"
SERVER_VERSION = "1.0.0"
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
CST = dt.timezone(dt.timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))

SELF = "世纪"
COMPETITORS = ["长江探索", "长江行", "长航", "重轮", "美维", "黄金", "华夏", "楚天", "星际", "总统"]
MAX_ROWS = 50
SNIP = 120


# ------------------------------------------------------------------ 路径与连接
def cruise_root() -> str:
    return os.environ.get("CRUISE_ROOT") or "/srv/cruise-monitor/app"


def sentinel_db() -> str:
    return os.environ.get("CRUISE_SENTINEL_DB") or os.path.join(cruise_root(), "sentinel", "data", "sentinel.db")


def collect_db() -> str:
    return os.environ.get("CRUISE_COLLECT_DB") or os.path.join(cruise_root(), "sentinel", "data", "collect.db")


def weekly_dir() -> str:
    return os.path.join(cruise_root(), "sentinel", "data", "weekly")


def ro(path: str):
    if not os.path.exists(path):
        return None
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("pragma query_only=1")
    return con


def has(con, table: str) -> bool:
    return con is not None and con.execute("select 1 from sqlite_master where type in ('table','view') and name=?", (table,)).fetchone() is not None


def cols(con, table: str) -> set:
    return {r[1] for r in con.execute(f"pragma table_info({table})")} if has(con, table) else set()


def rows(con, sql: str, params=()) -> list:
    return [dict(r) for r in con.execute(sql, params)]


def today() -> dt.date:
    return dt.datetime.now(CST).date()


def parse_day(s, default: dt.date) -> dt.date:
    if s in (None, ""):
        return default
    return dt.date.fromisoformat(str(s)[:10])


def window(days, asof=None):
    days = max(1, min(int(days or 7), 366))
    until = parse_day(asof, today())
    since = until - dt.timedelta(days=days - 1)
    return since.isoformat(), until.isoformat()


def snip(*parts, n=SNIP) -> str:
    t = re.sub(r"\s+", " ", " ".join(str(p) for p in parts if p not in (None, "") and str(p) != "nan")).strip()
    return t[:n] + ("…" if len(t) > n else "")


def clean(v):
    if isinstance(v, float):
        if v != v:
            return None
        return int(v) if v.is_integer() else round(v, 2)
    if v == "":
        return None
    return v


def compact(d: dict) -> dict:
    return {k: clean(v) for k, v in d.items() if clean(v) is not None}


def cap(limit, default=20) -> int:
    try:
        return max(1, min(int(limit or default), MAX_ROWS))
    except (TypeError, ValueError):
        return default


# ------------------------------------------------------------------ 品牌名解析
def _entities_path():
    for p in (os.environ.get("CRUISE_ENTITIES"),
              os.path.join(cruise_root(), "sentinel", "config", "entities.yaml"),
              os.path.join(HERE, "..", "..", "sentinel", "config", "entities.yaml")):
        if p and os.path.exists(p):
            return p
    return None


_BRANDS = None


def brands() -> dict:
    """{品牌键: {"display": 显示名, "aliases": [...]}}；只解析 entities.yaml 里 brands: 下的 display/aliases 两行。"""
    global _BRANDS
    if _BRANDS is not None:
        return _BRANDS
    out = {k: {"display": k, "aliases": []} for k in [SELF] + COMPETITORS}
    out[SELF]["display"] = "世纪游轮（冠达）"
    p = _entities_path()
    if p:
        cur, inside = None, False
        with open(p, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        for line in lines:
            if re.match(r"^brands:\s*$", line):
                inside = True
                continue
            if inside and re.match(r"^\S", line):
                inside = False
            if not inside:
                continue
            m = re.match(r"^  ([^\s#][^:]*):\s*$", line)
            if m:
                cur = m.group(1).strip()
                out.setdefault(cur, {"display": cur, "aliases": []})
                continue
            m = re.match(r"^    display:\s*(.+?)\s*$", line)
            if cur and m:
                out[cur]["display"] = m.group(1).strip("'\"")
            m = re.match(r"^    aliases:\s*\[(.*)\]\s*$", line)
            if cur and m:
                out[cur]["aliases"] = [a.strip().strip("'\"") for a in m.group(1).split(",") if a.strip()]
    _BRANDS = out
    return out


def resolve_brand(name):
    """用户说法 → 品牌键（世纪游轮/冠达/世纪 → 世纪）。不认识返回 None。"""
    if not name:
        return None
    n = str(name).strip().lower()
    B = brands()
    for k, d in B.items():
        names = [k, d["display"], d["display"].split("（")[0]] + d["aliases"]
        if any(n == x.lower() for x in names if x):
            return k
    for k, d in B.items():
        names = [k, d["display"].split("（")[0]] + d["aliases"]
        if any(x and (x.lower() in n or n in x.lower()) for x in names if len(x) >= 2):
            return k
    return None


def display(k) -> str:
    return brands().get(k, {}).get("display", k or "未关联").split("（")[0]


def brand_clause(brand_key):
    """与 sentinel/briefs.py 的 brand_mask 一致：brands 字段（| 分隔）里出现该品牌即算。"""
    return "('|' || coalesce(brands,'') || '|') like ?", f"%|{brand_key}|%"


class ToolError(Exception):
    pass


def need_brand(brand, default=SELF):
    if brand in (None, ""):
        return default
    k = resolve_brand(brand)
    if not k:
        raise ToolError(f"不认识的品牌“{brand}”。可选：" + "、".join(display(b) for b in brands()))
    return k


def missing(*what) -> dict:
    return {"missing": list(what), "note": "数据缺失：请如实告诉用户这部分没有数据，不要估算。"}


# ------------------------------------------------------------------ 工具实现
def t_brand_overview(brand=None, days=7, asof=None):
    b = need_brand(brand)
    since, until = window(days, asof)
    s = ro(sentinel_db())
    if not has(s, "items"):
        return missing("sentinel.db/items")
    bc, bp = brand_clause(b)
    base = f"from items where date between ? and ? and {bc}"
    P = (since, until, bp)
    sent = {r["sentiment"] or "未判定": r["n"] for r in rows(s, f"select sentiment, count(*) n {base} group by sentiment", P)}
    total = sum(sent.values())
    c = cols(s, "items")
    plat = rows(s, f"select platform, count(*) n, sum(sentiment='负面') neg {base} group by platform order by n desc limit 15", P)
    cats = rows(s, f"select category, count(*) n {base} and sentiment='负面' and coalesce(category,'')<>'' group by category order by n desc limit 8", P)
    risk = {}
    if "risk_level" in c:
        risk = {f"L{r['risk_level']}": r["n"] for r in rows(s, f"select risk_level, count(*) n {base} and risk_level between 1 and 3 group by risk_level", P)}
    dup = " and coalesce(dup_of,'')=''" if "dup_of" in c else ""
    neg = rows(s, f"select item_id, platform, date, title, text, url, category, subtype, risk_level, engagement {base} and sentiment='负面'{dup} "
                  f"order by coalesce(nullif(risk_level,0),9), coalesce(engagement,0) desc limit 5", P)
    ev = []
    if has(s, "events"):
        ev = rows(s, "select risk_level, count(*) n from events where brand=? and last_date >= ? group by risk_level", (b, since))
    fresh = rows(s, "select max(date) d, max(collected_at) c from items")[0]
    return dict(brand=display(b), window=[since, until], total=total, sentiment=sent,
                negative_share=round(sent.get("负面", 0) / total, 3) if total else None,
                by_platform=[compact(r) for r in plat], negative_categories=cats, risk_items=risk,
                top_negative=[dict(id=r["item_id"], platform=r["platform"], date=r["date"], text=snip(r["title"], r["text"]),
                                   url=r["url"] or None, category=r["category"] or None, subtype=r["subtype"] or None,
                                   risk_level=clean(r["risk_level"]) or None) for r in neg],
                events_active={f"L{r['risk_level']}": r["n"] for r in ev},
                data_latest_date=fresh["d"], data_collected_at=fresh["c"])


def t_search_items(keyword=None, brand=None, platform=None, sentiment=None, category=None, since=None, until=None, limit=20):
    s = ro(sentinel_db())
    if not has(s, "items"):
        return missing("sentinel.db/items")
    until_d = parse_day(until, today())
    since_d = parse_day(since, until_d - dt.timedelta(days=29))
    where, P = ["date between ? and ?"], [since_d.isoformat(), until_d.isoformat()]
    if keyword:
        for kw in str(keyword).split()[:4]:
            where.append("(coalesce(title,'') || ' ' || coalesce(text,'')) like ?")
            P.append(f"%{kw}%")
    if brand:
        bc, bp = brand_clause(need_brand(brand))
        where.append(bc); P.append(bp)
    if platform:
        where.append("platform like ?"); P.append(f"%{platform}%")
    if sentiment:
        where.append("sentiment = ?"); P.append(str(sentiment))
    if category:
        where.append("(category like ? or subtype like ?)"); P += [f"%{category}%", f"%{category}%"]
    w = " and ".join(where)
    n = s.execute(f"select count(*) from items where {w}", P).fetchone()[0]
    lim = cap(limit)
    rs = rows(s, f"select item_id, platform, date, primary_brand, title, text, url, sentiment, category, subtype, risk_level, engagement "
                 f"from items where {w} order by date desc, coalesce(engagement,0) desc limit ?", P + [lim])
    return dict(window=[since_d.isoformat(), until_d.isoformat()], total_matched=n, returned=len(rs),
                items=[compact(dict(id=r["item_id"], platform=r["platform"], date=r["date"], brand=display(r["primary_brand"]) if r["primary_brand"] else None,
                                    text=snip(r["title"], r["text"]), url=r["url"], sentiment=r["sentiment"], category=r["category"],
                                    subtype=r["subtype"], risk_level=r["risk_level"] or None, engagement=r["engagement"])) for r in rs])


def t_item_detail(item_id):
    s = ro(sentinel_db())
    if not has(s, "items"):
        return missing("sentinel.db/items")
    r = s.execute("select * from items where item_id=?", (str(item_id),)).fetchone()
    if not r:
        return {"found": False, "item_id": item_id}
    d = dict(r)
    keep = ["item_id", "source_type", "platform", "primary_brand", "brands", "ships", "route", "product", "date", "title", "url", "rating",
            "rating_star", "likes", "comments", "shares", "views", "engagement", "sentiment", "category", "subtype", "problem_type", "dept",
            "risk_level", "risk_reasons_item", "event_id", "info_status", "reply_text", "needs_review"]
    out = compact({k: d.get(k) for k in keep})
    out["text"] = snip(d.get("text"), n=800)
    return out


def t_list_events(max_level=2, brand=None, since=None, limit=20):
    s = ro(sentinel_db())
    if not has(s, "events"):
        return missing("sentinel.db/events")
    since_d = parse_day(since, today() - dt.timedelta(days=29))
    where, P = ["risk_level <= ?", "coalesce(last_date,'') >= ?"], [int(max_level or 2), since_d.isoformat()]
    if brand:
        where.append("brand = ?"); P.append(need_brand(brand))
    lim = cap(limit)
    rs = rows(s, f"select * from events where {' and '.join(where)} order by risk_level, last_date desc limit ?", P + [lim])
    prog = {}
    if has(s, "cases"):
        prog = {r["event_id"]: r for r in rows(s, "select event_id, case_id, progress, owner, dept, updated_at from cases")}
    out = []
    for r in rs:
        c = prog.get(r["event_id"]) or {}
        out.append(compact(dict(event_id=r["event_id"], level=r["risk_level"], brand=display(r["brand"]), category=r.get("category"),
                                subtype=r.get("subtype"), ship=r.get("ship"), platforms=r.get("platforms"), n_items=r.get("n_items"),
                                n_negative=r.get("n_negative"), n_independent=r.get("n_independent"), first_date=r.get("first_date"),
                                last_date=r.get("last_date"), reasons=snip(r.get("risk_reasons"), n=160),
                                representative=snip(r.get("rep_text")), url=r.get("rep_url"),
                                case_id=c.get("case_id"), progress=c.get("progress"), owner=c.get("owner") or c.get("dept"))))
    return dict(since=since_d.isoformat(), max_level=int(max_level or 2), returned=len(out), events=out)


def t_competitor_compare(days=7, asof=None):
    s = ro(sentinel_db())
    if not has(s, "items"):
        return missing("sentinel.db/items")
    since, until = window(days, asof)
    c = cols(s, "items")
    star = "avg(case when rating_star > 0 then rating_star end)" if "rating_star" in c else "null"
    out = []
    for b in [SELF] + COMPETITORS:
        bc, bp = brand_clause(b)
        r = rows(s, f"select count(*) n, sum(sentiment='负面') neg, sum(sentiment='正面') pos, sum(coalesce(engagement,0)) eng, {star} star "
                    f"from items where date between ? and ? and {bc}", (since, until, bp))[0]
        top = rows(s, f"select category, count(*) n from items where date between ? and ? and {bc} and sentiment='负面' and coalesce(category,'')<>'' "
                      f"group by category order by n desc limit 1", (since, until, bp))
        n = r["n"] or 0
        out.append(compact(dict(brand=display(b), is_self=b == SELF, items=n, negative=r["neg"] or 0, positive=r["pos"] or 0,
                                negative_share=round((r["neg"] or 0) / n, 3) if n else None, engagement=r["eng"],
                                avg_rating_star=r["star"], top_negative_category=top[0]["category"] if top else None)))
    return dict(window=[since, until], brands=out, note="条数=全网提及该品牌的内容/评价条数（含转载去重前），评分只统计有星级的交易平台点评。")


def t_collection_status():
    out = {}
    s, c = ro(sentinel_db()), ro(collect_db())
    if has(s, "items"):
        out["sentinel_items"] = rows(s, "select platform, count(*) n, max(date) latest_date, max(collected_at) collected_at from items group by platform order by latest_date desc limit 30")
    else:
        out.update(missing("sentinel.db/items"))
    if has(c, "runs"):
        out["latest_runs"] = [compact(dict(r, error=snip(r.get("error"), n=100))) for r in rows(c,
            "select platform, status, started_at, finished_at, done_objects, expected_objects, rows, new_rows, error from runs r "
            "where started_at = (select max(started_at) from runs r2 where r2.platform=r.platform) order by started_at desc limit 20")]
    else:
        out.setdefault("missing", []).append("collect.db/runs")
    if has(c, "social_items"):
        since = (dt.datetime.now(CST) - dt.timedelta(days=7)).strftime("%Y-%m-%d")
        out["social_items_7d"] = rows(c, "select platform, count(*) n, max(last_seen) last_seen from social_items where coalesce(publish_time,first_seen) >= ? group by platform", (since,))
    if has(c, "hotlist_snapshots"):
        out["hotlist_last_ts"] = c.execute("select max(ts) from hotlist_snapshots").fetchone()[0]
    if has(c, "index_daily"):
        out["index_latest"] = rows(c, "select provider, max(date) latest_date, sum(status='ok') ok_rows from index_daily group by provider")
    if has(c, "tikhub_calls"):
        out["tikhub_today"] = rows(c, "select count(*) calls, round(sum(cost),3) cost_usd, sum(ok=0) failed from tikhub_calls where day=?", (today().isoformat(),))[0]
    out["checked_at"] = dt.datetime.now(CST).isoformat(timespec="seconds")
    return out


def t_list_cases(progress=None, limit=20):
    s = ro(sentinel_db())
    if not has(s, "cases"):
        return missing("sentinel.db/cases")
    where, P = [], []
    if progress:
        where.append("progress = ?"); P.append(str(progress))
    else:
        where.append("coalesce(progress,'') <> '已归档'")
    lim = cap(limit)
    rs = rows(s, f"select * from cases where {' and '.join(where)} order by risk_level, updated_at desc limit ?", P + [lim])
    logs = {}
    if has(s, "case_log") and rs:
        q = ",".join("?" * len(rs))
        for r in rows(s, f"select case_id, ts, actor, action, note from case_log where case_id in ({q}) order by ts", [r["case_id"] for r in rs]):
            logs[r["case_id"]] = r
    counts = {r["progress"] or "未填": r["n"] for r in rows(s, "select progress, count(*) n from cases group by progress")}
    out = []
    for r in rs:
        lg = logs.get(r["case_id"]) or {}
        out.append(compact(dict(case_id=r["case_id"], level=r.get("risk_level"), brand=display(r.get("brand")), category=r.get("category"),
                                subtype=r.get("subtype"), ship=r.get("ship"), platforms=r.get("platforms"), dept=r.get("dept"), owner=r.get("owner"),
                                progress=r.get("progress"), verification=r.get("verification"), updated_at=r.get("updated_at"),
                                representative=snip(r.get("rep_text")), url=r.get("rep_url"),
                                last_action=snip(lg.get("ts"), lg.get("actor"), lg.get("action"), lg.get("note"), n=100) or None)))
    return dict(filter=progress or "未归档", counts_by_progress=counts, returned=len(out), cases=out)


def t_hotlist_hits(hours=48):
    c = ro(collect_db())
    if not has(c, "hotlist_snapshots"):
        return missing("collect.db/hotlist_snapshots")
    hours = max(1, min(int(hours or 48), 24 * 31))
    since = (dt.datetime.now(CST) - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M")
    rs = rows(c, "select platform, board, word, matched_brand, matched_term, min(rank) best_rank, max(hot_value) max_hot, min(ts) first_ts, max(ts) last_ts, count(*) snapshots "
                 "from hotlist_snapshots where coalesce(matched_brand,'')<>'' and replace(ts,' ','T') >= ? "
                 "group by platform, board, word order by best_rank limit ?", (since, MAX_ROWS))
    last = c.execute("select max(ts) from hotlist_snapshots").fetchone()[0]
    return dict(since=since, hits=[compact(dict(r, matched_brand=display(r["matched_brand"]))) for r in rs], last_snapshot=last,
                note=None if rs else "这段时间内热榜没有命中监测品牌。")


def t_index_trend(keyword=None, days=30):
    c = ro(collect_db())
    if not has(c, "index_daily"):
        return missing("collect.db/index_daily")
    days = max(1, min(int(days or 30), 366))
    since = (today() - dt.timedelta(days=days - 1)).isoformat()
    kw = (keyword or "世纪游轮").strip()
    rs = rows(c, "select date, provider, platform, metric, keyword, region, device, value, status from index_daily "
                 "where (keyword = ? or keyword like ? or brand = ?) and date >= ? order by keyword, provider, metric, date", (kw, f"%{kw}%", resolve_brand(kw) or kw, since))
    series = {}
    for r in rs:
        k = f"{r['keyword']}|{r['provider']}|{r['metric']}|{r['region']}|{r['device']}"
        series.setdefault(k, []).append(r)
    out = []
    for k, pts in list(series.items())[:12]:
        ok = [p for p in pts if p["status"] == "ok" and p["value"] is not None]
        vals = [p["value"] for p in ok]
        last7, prev7 = vals[-7:], vals[-14:-7]
        out.append(compact(dict(keyword=pts[0]["keyword"], provider=pts[0]["provider"], platform=pts[0]["platform"], metric=pts[0]["metric"],
                                region=pts[0]["region"], device=pts[0]["device"], points=len(pts), ok_points=len(ok),
                                first_date=pts[0]["date"], last_date=pts[-1]["date"], latest_value=vals[-1] if vals else None,
                                avg_last7=round(sum(last7) / len(last7), 1) if last7 else None,
                                avg_prev7=round(sum(prev7) / len(prev7), 1) if prev7 else None,
                                missing_days=[p["date"] for p in pts if p["status"] != "ok"][-10:] or None,
                                daily=[[p["date"], clean(p["value"])] for p in ok][-31:])))
    return dict(keyword=kw, since=since, series=out, note=None if out else "该关键词在指数表里没有数据（可能未配置或未采集）。")


def t_ota_snapshot(platform=None):
    c = ro(collect_db())
    if not has(c, "product_snapshots"):
        return missing("collect.db/product_snapshots")
    where, P = "", []
    if platform:
        where, P = "where platform like ?", [f"%{platform}%"]
    latest = rows(c, f"select platform, max(snapshot_date) d from product_snapshots {where} group by platform", P)
    for L in latest:
        L["n"] = c.execute("select count(*) from product_snapshots where platform=? and snapshot_date=?", (L["platform"], L["d"])).fetchone()[0]
    out = []
    for L in latest:
        prods = rows(c, "select object_id, title, brand, ship, vendor, dep_city, price, original_price, sold_total, sold_90d, sold_15d, score, review_count, url "
                        "from product_snapshots where platform=? and snapshot_date=? order by coalesce(sold_90d, sold_total, 0) desc limit 15", (L["platform"], L["d"]))
        rv = {}
        if has(c, "reviews"):
            since = (today() - dt.timedelta(days=29)).isoformat()
            rv = rows(c, "select count(*) n, round(avg(rating_5),2) avg_rating_5, sum(rating_5 <= 3) low from reviews where platform=? and publish_time >= ?",
                      (L["platform"], since))[0]
        out.append(dict(platform=L["platform"], snapshot_date=L["d"], products_in_snapshot=L["n"],
                        products=[compact(dict(p, title=snip(p["title"], n=60), brand=display(p["brand"]) if p.get("brand") else None)) for p in prods],
                        reviews_30d=compact(rv) if rv else None))
    return dict(platforms=out, note=None if out else "没有交易平台快照数据。")


def t_report_files(limit=10, keyword=None):
    d = os.path.join(cruise_root(), "sentinel", "reports")
    if not os.path.isdir(d):
        return missing("sentinel/reports（还没有生成过报告文件）")
    out = []
    for name in os.listdir(d):
        if not name.lower().endswith((".docx", ".xlsx", ".pdf", ".pptx")) or name.startswith("~$"):
            continue
        if keyword and str(keyword) not in name:
            continue
        p = os.path.join(d, name)
        st = os.stat(p)
        out.append(dict(name=name, path=p, size_kb=round(st.st_size / 1024), modified=dt.datetime.fromtimestamp(st.st_mtime, CST).isoformat(timespec="minutes")))
    out.sort(key=lambda r: r["modified"], reverse=True)
    return dict(files=out[:cap(limit, 10)], note="要发给用户时，把 path 交给 im_send_file；不要编造文件名。" if out else "没有找到报告文件。")


def _python():
    for p in (os.environ.get("CRUISE_PYTHON"), "/srv/cruise-monitor/venv/bin/python"):
        if p and os.path.exists(p):
            return p
    return sys.executable or "python3"


_WEEKLY_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.json$")


def _list_weekly_files() -> list:
    d = weekly_dir()
    if not os.path.isdir(d):
        return []
    out = []
    for name in os.listdir(d):
        m = _WEEKLY_FILE_RE.match(name)
        if m:
            out.append((m.group(1), os.path.join(d, name)))
    out.sort(key=lambda x: x[0], reverse=True)
    return out


def _week_bounds(day: dt.date):
    sun = day + dt.timedelta(days=6 - day.weekday())
    mon = sun - dt.timedelta(days=6)
    return mon.isoformat(), sun.isoformat()


def _load_weekly(asof=None):
    files = _list_weekly_files()
    avail = [s for s, _ in files[:8]]
    target_path = None
    target_sun = None
    if asof not in (None, ""):
        try:
            day = parse_day(asof, today())
        except ValueError:
            raise ToolError(f"日期格式错误：{asof}（应为 YYYY-MM-DD）")
        mon, sun = _week_bounds(day)
        by_day = dict(files)
        if day.isoformat() in by_day:
            target_sun = day.isoformat()
            target_path = by_day[target_sun]
        elif sun in by_day:
            target_sun = sun
            target_path = by_day[sun]
        else:
            res = {
                "missing": [f"sentinel/data/weekly/{sun}.json"],
                "week": [mon, sun],
                "note": f"该周周报尚未生成（未找到 {mon} 至 {sun} 的周报存档；周报每周一 09:00 生成）。",
            }
            if avail:
                res["available_weeks"] = avail
            return None, None, res
    else:
        if not files:
            return None, None, {
                "missing": ["sentinel/data/weekly"],
                "note": "该周周报尚未生成（存档目录暂无任何周报存档）。",
            }
        target_sun, target_path = files[0]

    try:
        with open(target_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except ValueError as e:
        raise ToolError(f"周报存档 JSON 解析失败（{os.path.basename(target_path)}）：{e}")
    except OSError as e:
        raise ToolError(f"周报存档读取失败（{os.path.basename(target_path)}）：{e}")
    if not isinstance(data, dict):
        raise ToolError(f"周报存档格式异常（{os.path.basename(target_path)}）")

    wk = data.get("week")
    if isinstance(wk, list) and len(wk) == 2 and all(wk):
        week_range = [str(wk[0]), str(wk[1])]
    else:
        mon, sun = _week_bounds(dt.date.fromisoformat(target_sun))
        week_range = [mon, sun]
    return data, week_range, None


def _format_complaint_line(c: dict) -> str:
    rid = str(c.get("rid") or "").strip()
    date_s = str(c.get("date") or "").strip()
    platform = str(c.get("platform") or "").strip()
    ship = str(c.get("ship") or "").strip()
    plat_ship = f"{platform}·{ship}" if (platform and ship) else (platform or ship)
    r_val = clean(c.get("rating"))
    if r_val is None:
        rating_s = ""
    else:
        rs = str(r_val)
        rating_s = rs if rs.endswith("分") else f"{rs}分"
    mid = " ".join(p for p in (date_s, plat_ship, rating_s) if p)
    topic = str(c.get("topic") or "").strip()
    point = str(c.get("point") or "").strip() or snip(c.get("text"), n=60)
    tail = f"{topic}：{point}" if (topic and point) else (topic or point)
    return "｜".join(p for p in (rid, mid, tail) if p)


def _render_weekly_md(data: dict, week_range: list) -> str:
    lines = [f"# 世纪游轮舆情与竞品监测周报（{week_range[0]} 至 {week_range[1]}）"]
    score = data.get("score") if isinstance(data.get("score"), dict) else {}
    total = score.get("total") if score.get("total") is not None else data.get("total")
    prev = score.get("prev")
    l3 = data.get("L3")
    ctrip_avg = data.get("ctrip_avg")
    meta = []
    if clean(total) is not None:
        t_str = f"综合评分 {clean(total)}"
        if clean(prev) is not None:
            t_str += f"（上周 {clean(prev)}）"
        meta.append(t_str)
    if clean(l3) is not None:
        meta.append(f"L3 风险 {clean(l3)}")
    if clean(ctrip_avg) is not None:
        meta.append(f"携程均分 {clean(ctrip_avg)}")
    if meta:
        lines.append("｜".join(meta))

    abstract = [a for a in (data.get("abstract") or []) if isinstance(a, dict) and (a.get("text") or a.get("label"))]
    if abstract:
        lines.append("")
        for sec in abstract:
            label = str(sec.get("label") or "").strip()
            text = str(sec.get("text") or "").strip()
            if label and text:
                lines.append(f"**{label}**：{text}")
            elif text:
                lines.append(text)
            elif label:
                lines.append(f"**{label}**")
    else:
        issues = data.get("issues") or []
        if issues:
            lines.append("")
            lines.append("## 本周主要问题")
            for it in issues:
                if isinstance(it, dict):
                    title = str(it.get("title") or "").strip()
                    if not title:
                        continue
                    tags = [x for x in (it.get("kind"), "扣分" if it.get("deduct") else None) if x]
                    suffix = f"（{'·'.join(str(x) for x in tags)}）" if tags else ""
                    lines.append(f"- {title}{suffix}")
                elif it:
                    lines.append(f"- {it}")

    complaints = [c for c in (data.get("complaints") or []) if isinstance(c, dict)]
    if complaints:
        lines.append("")
        lines.append("## 不满清单")
        for c in complaints:
            line = _format_complaint_line(c)
            if line:
                lines.append(f"- {line}")

    return "\n".join(lines)


def _match_topics(topics: list, query: str) -> list:
    q = str(query).strip().lower()
    if not q:
        return []
    valid = [t for t in topics if isinstance(t, dict)]
    exact = [t for t in valid if str(t.get("name") or "").strip().lower() == q]
    if exact:
        return exact
    sub = [t for t in valid if (n := str(t.get("name") or "").strip().lower()) and (q in n or n in q)]
    if sub:
        return sub
    tokens = [tok for tok in q.split() if tok]
    if len(tokens) > 1:
        tok_hit = [t for t in valid if (n := str(t.get("name") or "").lower()) and all(tok in n for tok in tokens)]
        if tok_hit:
            return tok_hit
    body = [t for t in valid if q in (str(t.get("summary") or "") + " " + str(t.get("judgement") or "")).lower()]
    if body:
        return body
    q_clean = re.sub(r"\s+", "", q)
    if len(q_clean) >= 2:
        q_grams = {q_clean[i:i + 2] for i in range(len(q_clean) - 1)}
        scored = []
        for t in valid:
            name = re.sub(r"\s+", "", str(t.get("name") or "").lower())
            if not name:
                continue
            hits = sum(1 for g in q_grams if g in name)
            if hits / len(q_grams) >= 0.5:
                scored.append((hits, t))
        if scored:
            scored.sort(key=lambda x: x[0], reverse=True)
            return [t for _, t in scored]
    return []


def _match_event(events: list, section):
    sec = str(section).strip()
    if not sec:
        return None
    valid = [e for e in events if isinstance(e, dict)]
    for e in valid:
        if str(e.get("section") or "").strip() == sec:
            return e
    m = re.search(r"\d+(?:\.\d+)*", sec)
    if m:
        num = m.group(0)
        for e in valid:
            if str(e.get("section") or "").strip() == num:
                return e
    low = sec.lower()
    for e in valid:
        if low in str(e.get("title") or "").lower():
            return e
    return None


def t_brief(kind="daily", asof=None):
    if kind not in ("morning", "daily", "weekly"):
        raise ToolError("kind 只能是 morning（晨报）/ daily（动态）/ weekly（周报）")
    if kind == "weekly":
        data, week_range, miss = _load_weekly(asof)
        if miss is not None:
            return miss
        md = _render_weekly_md(data, week_range)
        return dict(kind="weekly", week=week_range, md=md[:12000],
                    docx=str(data.get("docx") or ""), generated_at=str(data.get("generated_at") or ""))
    script = os.path.join(cruise_root(), "sentinel", "briefs.py")
    if not os.path.exists(script):
        return missing("sentinel/briefs.py（简报脚本尚未部署）")
    args = [_python(), script, kind, "--format", "json"]
    if asof:
        args += ["--asof", parse_day(asof, today()).isoformat()]
    env = {k: v for k, v in os.environ.items() if k != "DEEPSEEK_API_KEY"}   # 只取确定性简报，不触发 AI 解读
    env.setdefault("CRUISE_SENTINEL_DB", sentinel_db()); env.setdefault("CRUISE_COLLECT_DB", collect_db())
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=120, cwd=cruise_root(), env=env)
    except subprocess.TimeoutExpired:
        raise ToolError("简报生成超时（120 秒）")
    if p.returncode != 0:
        raise ToolError("简报脚本出错：" + snip(p.stderr.strip().splitlines()[-1] if p.stderr.strip() else f"exit {p.returncode}", n=300))
    try:
        d = json.loads(p.stdout)
    except ValueError:
        raise ToolError("简报脚本输出不是 JSON")
    md = d.get("md") or ""
    return dict(kind=kind, asof=(d.get("facts") or {}).get("asof"), md=md[:12000], truncated=len(md) > 12000)


def t_weekly_detail(week=None, rid=None, topic=None, section=None):
    data, week_range, miss = _load_weekly(week)
    if miss is not None:
        return miss
    complaints = [c for c in (data.get("complaints") or []) if isinstance(c, dict)]
    topics = [t for t in (data.get("topics") or []) if isinstance(t, dict)]
    events = [e for e in (data.get("events") or []) if isinstance(e, dict)]

    has_rid = rid not in (None, "") and str(rid).strip() != ""
    has_topic = topic not in (None, "") and str(topic).strip() != ""
    has_section = section not in (None, "") and str(section).strip() != ""

    if not (has_rid or has_topic or has_section):
        score = data.get("score") if isinstance(data.get("score"), dict) else None
        if score is None:
            score = compact({"total": data.get("total"), "L3": data.get("L3"), "ctrip_avg": data.get("ctrip_avg")})
        out = dict(
            week=week_range,
            generated_at=str(data.get("generated_at") or ""),
            docx=str(data.get("docx") or ""),
            score=score,
            complaints=[compact(dict(
                rid=c.get("rid"), tier=c.get("tier"), date=c.get("date"), platform=c.get("platform"),
                ship=c.get("ship"), rating=c.get("rating"), topic=c.get("topic"), point=c.get("point"),
                section=c.get("section"), deduct=c.get("deduct"),
            )) for c in complaints],
            topics=[compact(dict(name=t.get("name"), tendency=t.get("tendency"), count=t.get("count"))) for t in topics],
            events=[compact(dict(
                section=e.get("section"), title=e.get("title"), kind=e.get("kind"),
                rids=e.get("rids"), deduct=e.get("deduct"),
            )) for e in events],
        )
        if clean(data.get("L3")) is not None:
            out["L3"] = clean(data.get("L3"))
        if clean(data.get("ctrip_avg")) is not None:
            out["ctrip_avg"] = clean(data.get("ctrip_avg"))
        questions = [q for q in (data.get("questions") or []) if isinstance(q, dict)]
        if questions:
            out["questions"] = questions
        if not events and data.get("issues"):
            out["issues"] = data.get("issues")
        return out

    def _lookup_rid():
        q = str(rid).strip().upper()
        for c in complaints:
            if str(c.get("rid") or "").strip().upper() == q:
                res = dict(found=True, complaint=c)
                sec_id = str(c.get("section") or "").strip()
                if sec_id:
                    ev = _match_event(events, sec_id)
                    if ev:
                        res["event"] = compact(dict(section=ev.get("section"), title=ev.get("title"), kind=ev.get("kind"), rids=ev.get("rids")))
                return res
        return dict(
            found=False,
            rid=str(rid).strip(),
            available_rids=[c.get("rid") for c in complaints if c.get("rid")],
            note=f"本周周报中没有编号为 {str(rid).strip()} 的不满记录。",
        )

    def _lookup_topic():
        hits = _match_topics(topics, topic)
        if hits:
            return dict(found=True, query=str(topic).strip(), matched=len(hits), topics=hits)
        return dict(
            found=False,
            query=str(topic).strip(),
            available_topics=[t.get("name") for t in topics if t.get("name")],
            note=f"本周周报中没有匹配“{str(topic).strip()}”的议题。",
        )

    def _lookup_section():
        ev = _match_event(events, section)
        if ev:
            rids = {str(r).strip().upper() for r in (ev.get("rids") or []) if r}
            ev_sec = str(ev.get("section") or "").strip()
            rel = [c for c in complaints
                   if (rids and str(c.get("rid") or "").strip().upper() in rids)
                   or (ev_sec and str(c.get("section") or "").strip() == ev_sec)]
            return dict(found=True, event=ev, related_complaints=rel)
        return dict(
            found=False,
            section=str(section).strip(),
            available_sections=[compact(dict(section=e.get("section"), title=e.get("title"))) for e in events],
            note=f"本周周报中没有小节 {str(section).strip()} 对应的事件。",
        )

    if sum((has_rid, has_topic, has_section)) == 1:
        if has_rid:
            return dict(week=week_range, **_lookup_rid())
        if has_topic:
            return dict(week=week_range, **_lookup_topic())
        return dict(week=week_range, **_lookup_section())

    out = dict(week=week_range)
    if has_rid:
        out["complaint_result"] = _lookup_rid()
    if has_topic:
        out["topic_result"] = _lookup_topic()
    if has_section:
        out["event_result"] = _lookup_section()
    return out


# ------------------------------------------------------------------ 工具目录
def _s(desc, **props):
    return {"type": "object", "properties": {k: v for k, v in props.items()}, "additionalProperties": False, "description": desc}


STR = lambda d: {"type": "string", "description": d}          # noqa: E731
INT = lambda d, lo=1, hi=None: {"type": "integer", "description": d, "minimum": lo, **({"maximum": hi} if hi else {})}  # noqa: E731

TOOLS = {
    "brand_overview": (t_brand_overview, "某品牌在最近 N 天（含今天/asof 当天）的舆情总览：总条数、正/负/中性条数、负面占比、按平台分布、负面问题类别、风险分级条数、最需要关注的 5 条负面（带原文链接）、活跃事件数和数据截至日期。默认品牌=世纪游轮。",
                       _s("", brand=STR("品牌，如 世纪游轮、长江探索、长江行、美维、黄金、华夏、楚天、星际、总统、长航、重轮；默认 世纪"),
                          days=INT("天数，默认 7", 1, 366), asof=STR("截止日期 YYYY-MM-DD，默认今天（北京时间）"))),
    "search_items": (t_search_items, "按条件检索舆情明细（帖子/评论/点评），返回命中总数与最多 50 条摘要（含平台、日期、情感、类别、风险等级、原文链接）。默认最近 30 天。",
                     _s("", keyword=STR("关键词，空格分隔表示同时包含"), brand=STR("品牌"), platform=STR("平台，如 小红书、抖音、携程、同程"),
                        sentiment={"type": "string", "enum": ["负面", "正面", "中性"], "description": "情感"},
                        category=STR("问题类别或子类关键词，如 餐饮、服务、退改"), since=STR("开始日期 YYYY-MM-DD"), until=STR("结束日期 YYYY-MM-DD"),
                        limit=INT("返回条数，默认 20，最多 50", 1, 50))),
    "item_detail": (t_item_detail, "查看单条舆情的完整字段与正文（最多 800 字），item_id 来自其他工具结果。",
                    {**_s("", item_id=STR("条目 id")), "required": ["item_id"]}),
    "list_events": (t_list_events, "列出归并后的舆情事件（同品牌同类问题聚合），按风险等级排序；带事件说明、涉及平台、条数、代表原文链接、工单进度。风险等级 1=重大 2=重点关注 3=一般。",
                    _s("", max_level=INT("最高风险等级（含），默认 2 即一、二级", 1, 3), brand=STR("品牌，默认全部"),
                       since=STR("最后出现日期不早于 YYYY-MM-DD，默认 30 天前"), limit=INT("条数，默认 20", 1, 50))),
    "competitor_compare": (t_competitor_compare, "世纪游轮与 10 个竞品船系在最近 N 天的对比：提及条数、负面/正面条数、负面占比、互动量、交易平台平均星级、最主要负面类别。",
                           _s("", days=INT("天数，默认 7", 1, 366), asof=STR("截止日期 YYYY-MM-DD"))),
    "collection_status": (t_collection_status, "数据采集健康度：各平台最新数据日期、各采集任务最近一次运行状态与错误、社媒/热榜/指数最新时间、TikHub 今日调用量。回答“数据是不是最新”“为什么没有某平台数据”时先调它。",
                          _s("")),
    "list_cases": (t_list_cases, "舆情工单（处置台账）：默认列出未归档工单，含等级、负责部门/人、进度、核实结论、最近一次处理记录；另给按进度的计数。",
                   _s("", progress={"type": "string", "enum": ["待分配", "处理中", "已回应", "跟踪中", "已归档"], "description": "只看某个进度"},
                      limit=INT("条数，默认 20", 1, 50))),
    "hotlist_hits": (t_hotlist_hits, "最近 N 小时各平台热榜（微博/抖音等）中命中监测品牌的词条：最高排名、热度、首次/最后出现时间。",
                     _s("", hours=INT("小时数，默认 48", 1, 744))),
    "index_trend": (t_index_trend, "搜索指数趋势（百度指数、抖音指数等）：按关键词给出每个来源/指标的逐日数值、最近 7 天与前 7 天均值、缺数日期。",
                    _s("", keyword=STR("关键词或品牌，默认 世纪游轮"), days=INT("天数，默认 30", 1, 366))),
    "ota_snapshot": (t_ota_snapshot, "交易平台（携程/同程/去哪儿/飞猪等）最新商品快照：价格、销量、评分、点评数（每平台按销量取前 15），以及近 30 天点评条数、平均分、低分条数。",
                     _s("", platform=STR("平台名，默认全部"))),
    "report_files": (t_report_files, "列出已生成的报告文件（周报 Word、品牌力报告等，按修改时间倒序），返回文件名、大小、时间和本机路径；用户要“把周报文件发我”时用它找文件，再用 im_send_file 发送。",
                     _s("", limit=INT("条数，默认 10", 1, 50), keyword=STR("文件名关键词，如 周报、品牌力"))),
    "brief": (t_brief, "获取简报全文（与每日/每周推送同口径）：morning=晨报、daily=当日动态、weekly=读取正式周报存档。返回 markdown。用户要“今天的晨报/本周周报”时用它，不要自己重拼。",
              {**_s("", kind={"type": "string", "enum": ["morning", "daily", "weekly"], "description": "简报类型"},
                    asof=STR("日期 YYYY-MM-DD；周报传该周周日（不填默认最新一期）")), "required": ["kind"]}),
    "weekly_detail": (t_weekly_detail, "查询正式周报存档明细：按编号(rid)查不满全文、按议题(topic)查概述/研判/原话、按小节(section)查事件，全不填返目录。回答‘周报里 R3 是什么’‘这周大家在说欧洲河轮什么’‘3.1 那个事件详情’这类追问时用。",
                      _s("", week=STR("周报对应日期 YYYY-MM-DD（周日或该周任一天）；不填默认最新一期"),
                         rid=STR("不满编号，如 R1、R3"),
                         topic=STR("议题名关键词（模糊匹配），如 欧洲河轮"),
                         section=STR("事件小节号，如 3.1"))),
}


def call_tool(name, args):
    fn = TOOLS[name][0]
    return fn(**(args or {}))


# ------------------------------------------------------------------ JSON-RPC stdio
def reply(id_, result=None, error=None):
    msg = {"jsonrpc": "2.0", "id": id_}
    if error is not None:
        msg["error"] = error
    else:
        msg["result"] = result
    sys.stdout.write(json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def handle(msg):
    method, id_ = msg.get("method"), msg.get("id")
    params = msg.get("params") or {}
    if id_ is None:          # 通知（notifications/initialized 等）不回
        return
    if method == "initialize":
        want = params.get("protocolVersion")
        return reply(id_, {"protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
                           "capabilities": {"tools": {"listChanged": False}},
                           "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                           "instructions": "世纪游轮舆情与竞品监测的只读数据工具。数字只能来自工具结果；返回 missing 表示没有该数据。"})
    if method == "ping":
        return reply(id_, {})
    if method == "tools/list":
        return reply(id_, {"tools": [{"name": n, "description": d, "inputSchema": s, "annotations": {"readOnlyHint": True, "openWorldHint": False}}
                                     for n, (_, d, s) in TOOLS.items()]})
    if method == "tools/call":
        name = params.get("name")
        if name not in TOOLS:
            return reply(id_, error={"code": -32602, "message": f"unknown tool {name}"})
        try:
            data = call_tool(name, params.get("arguments") or {})
            return reply(id_, {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)}],
                               "isError": False})
        except ToolError as e:
            return reply(id_, {"content": [{"type": "text", "text": str(e)}], "isError": True})
        except TypeError as e:
            return reply(id_, {"content": [{"type": "text", "text": f"参数错误：{e}"}], "isError": True})
        except Exception as e:  # 数据库被锁、字段缺失等：给模型一句话，详细栈写 stderr
            traceback.print_exc(file=sys.stderr)
            return reply(id_, {"content": [{"type": "text", "text": f"工具执行失败：{type(e).__name__}: {snip(e, n=200)}"}], "isError": True})
    if method in ("resources/list", "prompts/list"):
        return reply(id_, {method.split("/")[0]: []})
    return reply(id_, error={"code": -32601, "message": f"method not found: {method}"})


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            reply(None, error={"code": -32700, "message": "parse error"})
            continue
        for m in (msg if isinstance(msg, list) else [msg]):
            handle(m)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "call":       # 调试：python3 cruise_mcp.py call brand_overview '{"days":7}'
        print(json.dumps(call_tool(sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}), ensure_ascii=False, indent=1, default=str))
    else:
        main()
