"""抖音指数扩展（TikHub 第三方数据，非抖音官方指数）：搜索关联词（周）、人群画像、品牌库探测。与 index_daily 同库（collect.db）。

接口（2026-12-15 实测，均为 POST + URL 查询参数，0.001 美元/次）：
- /api/v1/douyin/index/fetch_relation_word  keyword, start_date(周一), end_date(必须是周日), app_name=aweme
    → data.relation_word_list[]（内容关联词：relation_word, relation_score, score_rank, search_hot, search_ratio）
      data.search_relation_word_list[]（搜索关联词：同上 + score_rate “新”/涨幅, correlation_change, query_list）
- /api/v1/douyin/index/fetch_portrait  keyword, start_date, end_date, app_name
    → data.data[]：name_en(age/gender/province/city/yuntu_city_level/douyin_interest_category/province_city), label_list[]{name_zh, value, tgi}
- /api/v1/douyin/index/fetch_brand_valid_info  keyword_list（逗号分隔）
    → data.keyword_info[]：keyword, brand_info[]{brand_name, brand_id, category_name}（空 = 不在抖音品牌库）, brand_status, yuntu_status

表：douyin_relation_words / douyin_portrait / douyin_brand_probe（主键含周/区间结束日，重跑幂等）。
本模块不自带 HTTP：调用方传入 call(path, params) → dict（collectors/tikhub 的 Client.post_q，带预算与计费流水）。
"""
from __future__ import annotations

import datetime as dt
import json
from typing import Any, Callable, Iterable, Optional

import idx_common as C

REL = "/api/v1/douyin/index/fetch_relation_word"
PORTRAIT = "/api/v1/douyin/index/fetch_portrait"
BRAND = "/api/v1/douyin/index/fetch_brand_valid_info"
LEDGER = "抖音指数·扩展"
METHOD = "tikhub/douyin-index（第三方抖音热度，非官方指数）@2026-12-15"

SCHEMA = """
create table if not exists douyin_relation_words(
  week_start text, week_end text not null, keyword text not null, kind text not null, rank int, word text not null, score real,
  search_hot real, search_ratio real, score_rate text, is_new int, related_items text, method_version text, collected_at text,
  primary key(week_end, keyword, kind, word));
create table if not exists douyin_portrait(
  period_start text, period_end text not null, keyword text not null, dimension text not null, dimension_zh text, label text not null,
  value real, tgi real, method_version text, collected_at text, primary key(period_end, keyword, dimension, label));
create table if not exists douyin_brand_probe(
  probe_date text not null, keyword text not null, brand text, in_library int, brand_id text, brand_name text, category text,
  brand_status text, yuntu_status text, method_version text, collected_at text, primary key(probe_date, keyword));
"""


def ensure(conn) -> None:
    conn.executescript(SCHEMA)


def last_full_week(today: Optional[dt.date] = None) -> tuple[str, str]:
    """最近一个完整自然周（周一~周日）。关联词接口要求结束日为周日。"""
    t = today or C.today()
    sunday = t - dt.timedelta(days=(t.weekday() + 1) % 7 or 7)       # 周日当天也取上一周（当天数据未出全）
    monday = sunday - dt.timedelta(days=6)
    return monday.isoformat(), sunday.isoformat()


def _d8(s: str) -> str:
    return s.replace("-", "")


def _num(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_relation(j: dict, keyword: str, week_start: str, week_end: str) -> list[dict]:
    d = j.get("data") or {}
    out = []
    for kind, key in (("content", "relation_word_list"), ("search", "search_relation_word_list")):
        for i, r in enumerate(d.get(key) or [], 1):
            w = str(r.get("relation_word") or "").strip()
            if not w:
                continue
            rel = r.get("content_list") or r.get("query_list") or []
            out.append(dict(week_start=week_start, week_end=week_end, keyword=keyword, kind=kind, rank=int(r.get("score_rank") or i), word=w,
                            score=_num(r.get("relation_score")), search_hot=_num(r.get("search_hot")), search_ratio=_num(r.get("search_ratio")),
                            score_rate=str(r.get("score_rate") or ""), is_new=1 if str(r.get("score_rate") or "") == "新" else 0,
                            related_items=json.dumps([x if isinstance(x, str) else {k: x.get(k) for k in ("title", "url")} for x in rel[:5]], ensure_ascii=False)))
    return out


def parse_portrait(j: dict, keyword: str, start: str, end: str, skip: Iterable[str] = ("province_city",)) -> list[dict]:
    out = []
    for dim in (j.get("data") or {}).get("data") or []:
        name = dim.get("name_en") or ""
        if name in skip:
            continue
        for lb in dim.get("label_list") or []:
            out.append(dict(period_start=start, period_end=end, keyword=keyword, dimension=name, dimension_zh=dim.get("name_zh", ""),
                            label=str(lb.get("name_zh") or lb.get("label_id") or ""), value=_num(lb.get("value")), tgi=_num(lb.get("tgi"))))
    return out


def parse_brand(j: dict, brand_of: dict, probe_date: str) -> list[dict]:
    out = []
    for k in (j.get("data") or {}).get("keyword_info") or []:
        bi = k.get("brand_info") or []
        b0 = bi[0] if bi else {}
        out.append(dict(probe_date=probe_date, keyword=k.get("keyword", ""), brand=brand_of.get(k.get("keyword", ""), ""), in_library=1 if bi else 0,
                        brand_id=str(b0.get("brand_id") or ""), brand_name=b0.get("brand_name", ""), category=b0.get("category_name", ""),
                        brand_status=str(k.get("brand_status") or ""), yuntu_status=str(k.get("yuntu_status") or "")))
    return out


def _save(conn, table: str, rows: list[dict]) -> int:
    if not rows:
        return 0
    ts = C.now_iso()
    with conn:
        for r in rows:
            r = dict(r, method_version=METHOD, collected_at=ts)
            cols = list(r)
            conn.execute(f"insert or replace into {table}({','.join(cols)}) values({','.join('?' * len(cols))})", [r[c] for c in cols])
    return len(rows)


def run_extras(store, call: Callable[[str, dict], dict], keywords: list[str], brand_keywords: dict, today: Optional[dt.date] = None,
               portrait_days: int = 30, log: Callable[[str], None] = print, budget_error: type = Exception) -> dict:
    """store：index_store.IndexStore；keywords：做关联词+画像的主关键词；brand_keywords：{品牌名关键词: 品牌键}。
    遇到 budget_error（调用方的预算异常类型）即停止，台账记 partial。"""
    ensure(store.c)
    ws, we = last_full_week(today)
    pe = (today or C.today()) - dt.timedelta(days=1)
    ps = pe - dt.timedelta(days=portrait_days - 1)
    rid = store.start_run(LEDGER, ws, pe.isoformat())
    res = dict(relation=0, portrait=0, brands=[], errors=[])
    expected = len(keywords) * 2 + (1 if brand_keywords else 0)
    status = "ok"

    def obj(key, st_, n, note=""):
        store.ledger.c.execute("insert or replace into run_objects values(?,?,?,?,?,?,?,?,?,?,?,?)",
                               (rid, LEDGER, key, "", st_, n, n if st_ == "ok" else 0, 0, "", "", note[:300], C.now_iso()))
        store.ledger.c.commit()

    try:
        for kw in keywords:
            try:
                rows = parse_relation(call(REL, {"keyword": kw, "start_date": _d8(ws), "end_date": _d8(we), "app_name": "aweme"}), kw, ws, we)
                res["relation"] += _save(store.c, "douyin_relation_words", rows)
                obj(f"relation:{kw}", "ok", len(rows), f"周 {ws}~{we}")
            except budget_error:
                raise
            except Exception as e:
                res["errors"].append(f"relation:{kw}: {e}"[:200])
                obj(f"relation:{kw}", "error", 0, str(e))
            try:
                rows = parse_portrait(call(PORTRAIT, {"keyword": kw, "start_date": _d8(ps.isoformat()), "end_date": _d8(pe.isoformat()),
                                                      "app_name": "aweme"}), kw, ps.isoformat(), pe.isoformat())
                res["portrait"] += _save(store.c, "douyin_portrait", rows)
                obj(f"portrait:{kw}", "ok", len(rows), f"{ps}~{pe}")
            except budget_error:
                raise
            except Exception as e:
                res["errors"].append(f"portrait:{kw}: {e}"[:200])
                obj(f"portrait:{kw}", "error", 0, str(e))
        if brand_keywords:
            names = list(brand_keywords)
            rows = []
            for i in range(0, len(names), 10):
                rows += parse_brand(call(BRAND, {"keyword_list": ",".join(names[i:i + 10])}), brand_keywords, C.today().isoformat())
            _save(store.c, "douyin_brand_probe", rows)
            res["brands"] = [dict(keyword=r["keyword"], brand=r["brand"], in_library=bool(r["in_library"]), brand_name=r["brand_name"],
                                  category=r["category"]) for r in rows]
            obj("brand_probe", "ok", len(rows), "在库：" + "、".join(r["keyword"] for r in rows if r["in_library"]))
    except budget_error as e:
        status = "partial"
        res["errors"].append(f"budget: {e}")
    led = store.finish_run(rid, status, expected, "; ".join(res["errors"])[:500],
                           dict(week=[ws, we], portrait=[ps.isoformat(), pe.isoformat()], keywords=keywords, label="第三方抖音热度（TikHub），非官方指数"))
    res["status"] = led["status"]
    log(f"[抖音指数扩展] {led['status']} 关联词{res['relation']} 画像{res['portrait']} 品牌探测{len(res['brands'])}")
    return res


def load_relation_words(conn, keyword: str, week_end: Optional[str] = None, kind: str = "search", top: int = 20) -> list[dict]:
    ensure(conn)
    we = week_end or (conn.execute("select max(week_end) from douyin_relation_words where keyword=?", (keyword,)).fetchone()[0] or "")
    cur = conn.execute("select * from douyin_relation_words where keyword=? and week_end=? and kind=? order by rank limit ?", (keyword, we, kind, top))
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]
