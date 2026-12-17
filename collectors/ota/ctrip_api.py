#!/usr/bin/env python3
"""携程邮轮船舶点评（公开接口，不登录）。

  python3 collectors/ota/ctrip_api.py crawl [--since-days 7 | --since 2026-01-01] [--ships 世纪梦想号,长江云帆] [--max-pages 40]
  python3 collectors/ota/ctrip_api.py ships                     # 列出 config/ctrip_ships.yaml 里的船与页面链接

- 接口：m.ctrip.com/restapi/soa2/20047/listComments，queryId=shipId，sortType=1（按时间倒序；不传时是“智能排序”，新旧混排）。
- 每页 50 条，按时间倒序翻页，碰到早于窗口起点的点评就停（--since 首次回填年内数据，日常 --since-days 7，周一 30 回看追评与商家回复）。
- 入库与同程等登录采集共用 collect.db：reviews（平台“携程”+原生 commentId，内容/评分/商家回复变化记新版本）、runs/run_objects 台账；
  结束后导出 sentinel/data/ext/ota_ctrip.csv，merge_ext → engine 照常处理。
- 礼貌访问：两次请求间隔 ≥1.5 秒；返回 HTML、非 JSON 或状态里出现验证/风控字样时立即停止本次采集（台账记“遇到验证·已停止”），不绕过。
- 不保存昵称、头像、用户ID 原文（只存不可逆摘要）；分项评分、出游类型、商家回复保存在 raw 里供报告使用。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from typing import Any, Callable, Optional

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from common import CST, Review, Target, author_hash, norm_date  # noqa: E402
from store import Store  # noqa: E402

API = "https://m.ctrip.com/restapi/soa2/20047/listComments"
PLATFORM = "携程"
SHIPS_YAML = os.path.join(HERE, "config", "ctrip_ships.yaml")
PAGE_SIZE = 50
SLEEP = 1.6
RISK_WORDS = ("captcha", "验证码", "访问异常", "风控", "punish", "slider", "riskcontrol", "risk_control", "拦截", "人机验证")


class RiskStop(RuntimeError):
    """返回不是正常 JSON，或状态里有验证/风控字样。"""


def load_ships(path: str = SHIPS_YAML) -> list[dict]:
    return yaml.safe_load(open(path, encoding="utf-8"))["ships"]


def ship_url(s: dict) -> str:
    return f"https://cruise.ctrip.com/newpackage/poi/{s['slug']}?shipId={s['ship_id']}" if s.get("slug") else ""


def _post(payload: dict, timeout: float = 25) -> tuple[int, str]:
    import urllib.request
    req = urllib.request.Request(API, data=json.dumps(payload, ensure_ascii=False).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", "ignore")


def check(text: str) -> dict:
    """只看接口状态字段，不扫点评正文（正文里常有“频繁”等词）。"""
    s = text.lstrip()
    if s.startswith("<") or not s:
        raise RiskStop("返回的不是 JSON（可能是验证页）")
    try:
        d = json.loads(text)
    except ValueError:
        raise RiskStop("返回无法解析为 JSON：" + text[:120])
    status = json.dumps({k: d.get(k) for k in ("ResponseStatus", "ret")}, ensure_ascii=False).lower()
    hit = [w for w in RISK_WORDS if w.lower() in status]
    if hit:
        raise RiskStop("接口状态含 " + "、".join(hit))
    if (d.get("ret") or {}).get("code") not in (0, None):
        raise RiskStop(f"接口返回错误 {d.get('ret')}")
    return d


def fetch(ship_id: int, page: int, post: Callable[[dict], tuple[int, str]] = _post) -> dict:
    payload = {"ucpBizId": 8, "scene": "SHIP_QUERY", "queryId": int(ship_id), "sortType": 1,
               "paging": {"pageSize": PAGE_SIZE, "pageNo": int(page)}}
    code, text = post(payload)
    if code != 200:
        raise RiskStop(f"HTTP {code}")
    return check(text)


def to_review(c: dict, s: dict) -> Optional[Review]:
    text = str(c.get("content") or "").strip()
    cid = str(c.get("commentId") or "").strip()
    if not cid or not text:
        return None
    score = c.get("score")
    try:
        score = float(score)
    except (TypeError, ValueError):
        score = None
    replies = c.get("replies") or []
    rep = replies[0] if replies else {}
    sub = {str(x.get("title")): x.get("score") for x in (c.get("subItems") or []) if x.get("title")}
    raw = dict(tour_type=(c.get("tourTypeInfo") or {}).get("tourTypeName", ""), sub_scores=sub, room=c.get("ovaryRoomNameText") or "",
               staffs=[x.get("name") or x.get("staffName") for x in (c.get("staffs") or []) if isinstance(x, dict)],
               essential=bool(c.get("essential")), product_id=c.get("productId"), ip=c.get("ipAttributionName") or "",
               photos=len(c.get("attachments") or []))
    return Review(platform=PLATFORM, review_id=cid, object_type="ship", object_id=str(s["ship_id"]), content=text,
                  publish_time=norm_date(c.get("commentTime")), rating_raw=score, rating_scale="5star", rating_5=score,
                  object_title=s["ship"], brand=s["brand"], ship=s["ship"], mapping_status="已核验", author_hash=author_hash(c.get("userId")),
                  reply_text=str(rep.get("content") or "").strip(), reply_time=norm_date(rep.get("replyTime")),
                  likes=int(c.get("likeAmount") or 0), has_media=bool(c.get("attachments")), url=ship_url(s), source_channel="ctrip_api", raw=raw)


def crawl_ship(s: dict, since: str, max_pages: int, post=_post, sleep=time.sleep) -> tuple[list[Review], bool, int]:
    """返回 (窗口内点评, 是否读到窗口起点之前=完整, 总点评数)。"""
    out, total, complete = [], 0, False
    for p in range(1, max_pages + 1):
        d = fetch(s["ship_id"], p, post)
        total = int(d.get("totalCount") or total or 0)
        cs = d.get("comments") or []
        for c in cs:
            r = to_review(c, s)
            if r is None:
                continue
            if r.publish_time and r.publish_time[:10] < since:
                complete = True
                continue
            out.append(r)
        if complete or len(cs) < PAGE_SIZE:
            complete = True
            break
        sleep(SLEEP)
    return out, complete, total


def run(since: str, only: Optional[set] = None, max_pages: int = 40, store: Optional[Store] = None, post=_post, sleep=time.sleep,
        log: Callable[[str], None] = print) -> dict:
    st = store or Store()
    ships = [s for s in load_ships() if not only or s["ship"] in only]
    run_id = st.start_run(PLATFORM, since, dt.datetime.now(CST).date().isoformat())
    stats, err, status = dict(ships=0, rows=0, new=0, updated=0, site_totals={}), "", "ok"
    try:
        for i, s in enumerate(ships):
            t = Target(platform=PLATFORM, object_type="ship", object_id=str(s["ship_id"]), title=s["ship"], brand=s["brand"], ship=s["ship"],
                       mapping_status="已核验", url=ship_url(s))
            st.upsert_targets([t])
            reviews, complete, total = crawl_ship(s, since, max_pages, post, sleep)
            res = st.save_object(run_id, PLATFORM, t, reviews, complete=complete)
            stats["ships"] += 1
            stats["site_totals"][s["ship"]] = total
            for k in ("rows", "new", "updated"):
                stats[k] += res[k]
            log(f"[携程] {s['ship']}：窗口内 {res['rows']} 条，新增 {res['new']}，更新 {res['updated']}（全站 {total}）")
            if i < len(ships) - 1:
                sleep(SLEEP)
    except RiskStop as e:
        status, err = "need_verify", str(e)
        log(f"[携程] 遇到验证/异常，已停止：{e}")
    except Exception as e:      # 网络等异常：已入库的船保留，台账记异常
        status, err = "error", f"{type(e).__name__}: {e}"
        log(f"[携程] 异常：{err}")
    led = st.finish_run(run_id, status, len(ships), err, dict(stats, since=since))
    path, n = st.export_ext(PLATFORM)
    log(f"[携程] {led['status']}：{stats['ships']}/{len(ships)} 条船，新增 {stats['new']}，更新 {stats['updated']}；导出 {path}（{n} 行）")
    if store is None:
        st.c.close()
    return dict(led, **stats, export=path)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="携程邮轮船舶点评（公开接口）")
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("crawl")
    p.add_argument("--since-days", type=int, default=7)
    p.add_argument("--since", default="", help="窗口起点 YYYY-MM-DD（优先于 --since-days）")
    p.add_argument("--ships", default="")
    p.add_argument("--max-pages", type=int, default=40)
    sp.add_parser("ships")
    a = ap.parse_args(argv)
    if a.cmd == "ships":
        for s in load_ships():
            print(f"{s['brand']:<6}{s['ship']:<10}{s['ship_id']:>6}  {ship_url(s)}")
        return
    since = a.since or (dt.datetime.now(CST).date() - dt.timedelta(days=a.since_days)).isoformat()
    r = run(since, {x for x in a.ships.split(",") if x} or None, a.max_pages)
    print(json.dumps({k: v for k, v in r.items() if k != "site_totals"}, ensure_ascii=False, default=str))
    if r["status"] not in ("ok_new", "ok_no_new"):
        sys.exit(2)


if __name__ == "__main__":
    main()
