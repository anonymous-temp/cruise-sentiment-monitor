#!/usr/bin/env python3
"""Weekly incremental Ctrip ship-level public review refresh.

For each ship in ships.csv, fetch listComments page 1 (reuse=False) to
refresh site_rating / site_review_count, then keep fetching subsequent
NEW pages only until a review already in reviews.csv is seen (dedupe key:
ship + review_date + first 60 chars of text), or until new pages are
exhausted. Does not re-download the historical raw archive.

Raw pages are saved under raw/weekly_YYYYMMDD/.
Stops immediately on captcha / 风险 / 访问异常.
No login. Sleep ~2s between requests.
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys
import time
import urllib.error
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta

ROOT = "/workspace/cruise_monitor"
sys.path.insert(0, ROOT)

import api_ingest
from api_ingest import (
    fetch_page,
    map_comment,
    load_ship_meta,
    current_held,
)
from append_reviews import append, key as rowkey

CST = timezone(timedelta(hours=8))
TODAY = datetime.now(CST).strftime("%Y%m%d")
RAW_WEEK = os.path.join(ROOT, "raw", "weekly_%s" % TODAY)
LOG = os.path.join(RAW_WEEK, "refresh_reviews.log")
SUMMARY = os.path.join(RAW_WEEK, "refresh_reviews_summary.json")
SLEEP = 2.0
PAGE_SIZE = 10

RISK_WORDS = (
    "captcha",
    "验证码",
    "访问异常",
    "风控",
    "punish",
    "slider",
    "riskcontrol",
    "risk_control",
    "拦截",
    "频繁",
    "人机验证",
)


class RiskStop(RuntimeError):
    pass


def ts() -> str:
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S CST")


def log(msg: str) -> None:
    os.makedirs(RAW_WEEK, exist_ok=True)
    line = time.strftime("%H:%M:%S ") + msg
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    print(line, flush=True)


def check_risk(text: str) -> None:
    """Flag captcha / 访问异常 / risk interstitials.

    Do NOT scan review bodies: ordinary comments often contain words such as
    频繁, which would be false positives.
    """
    stripped = text.lstrip()
    if stripped.startswith("<!") or stripped.lower().startswith("<html"):
        raise RiskStop("HTML response instead of JSON (possible block/captcha)")
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        low = text.lower()
        hits = [w for w in RISK_WORDS if w.lower() in low or w in text]
        raise RiskStop(
            "non-JSON response; risk_words=%s snippet=%s"
            % (", ".join(hits) or "none", text[:200])
        )
    parts = []
    rs = doc.get("ResponseStatus") or {}
    parts.append(json.dumps(rs, ensure_ascii=False))
    if "ret" in doc:
        parts.append(json.dumps(doc.get("ret") or {}, ensure_ascii=False))
    for k, v in doc.items():
        if k in ("comments", "commentAggregation", "selectObject", "businessListExtResp"):
            continue
        if isinstance(v, str):
            parts.append(v)
    blob = "\n".join(parts)
    low = blob.lower()
    hits = [w for w in RISK_WORDS if w.lower() in low or w in blob]
    if hits:
        raise RiskStop("risk/captcha words in API status/ret: %s" % ", ".join(hits))



def load_ok_page(path: str):
    if not os.path.exists(path) or os.path.getsize(path) < 50:
        return None
    try:
        d = json.load(open(path, encoding="utf-8"))
    except Exception:
        return None
    if (d.get("ret") or {}).get("code") == 0 and "comments" in d:
        return d
    return None

def page_path(name: str, page: int) -> str:
    slug = re.sub(r"[^\w\u4e00-\u9fff]+", "_", name)
    return os.path.join(RAW_WEEK, "%s_p%s.json" % (slug, page))


def fmt_site_rating(score, total) -> str:
    if total in (0, "0", None) or score in (None, ""):
        if total in (0, "0"):
            return "暂无点评"
        return ""
    try:
        x = float(score)
    except (TypeError, ValueError):
        return str(score)
    if x == int(x):
        return str(int(x))
    return ("%s" % x).rstrip("0").rstrip(".") if "." in ("%s" % x) else str(x)
    # keep one decimal like existing 4.8 when needed
    # (overridden below)


def fmt_rating_like_ships(score, total) -> str:
    if total in (0, "0") or (score in (None, "") and total in (0, "0", None)):
        return "暂无点评"
    if score in (None, ""):
        return ""
    try:
        x = float(score)
    except (TypeError, ValueError):
        return str(score)
    return ("%.1f" % x).rstrip("0").rstrip(".") if False else ("%.1f" % x)


def load_existing_keys():
    rows = list(csv.DictReader(open(os.path.join(ROOT, "reviews.csv"), encoding="utf-8-sig")))
    return set(rowkey(r) for r in rows), rows


def fetch_and_save(name: str, ship_id: int, page: int) -> dict:
    try:
        code, raw = fetch_page(ship_id, page, page_size=PAGE_SIZE)
    except urllib.error.HTTPError as e:
        body = e.read() if e.fp else b""
        text = body.decode("utf-8", errors="replace")
        check_risk(text)
        raise RiskStop("HTTP %s: %s" % (e.code, text[:200])) from e
    text = raw.decode("utf-8", errors="replace")
    check_risk(text)
    path = page_path(name, page)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(raw)
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as e:
        raise RiskStop("non-JSON response: %s" % text[:200]) from e
    ack = ((doc.get("ResponseStatus") or {}).get("Ack") or "")
    if ack and ack != "Success":
        raise RiskStop("API Ack=%s" % ack)
    ret = (doc.get("ret") or {}).get("code")
    if ret not in (0, None):
        raise RiskStop("ret=%s" % (doc.get("ret"),))
    return doc


def process_ship_incremental(meta, seen: set) -> dict:
    name, sid, url = meta["name"], meta["ship_id"], meta["url"]
    added_rows = []
    pages_fetched = 0
    site_total = meta.get("site") or 0
    site_rating = ""
    hit_existing = False
    exhausted = False
    page = 1
    while True:
        log("FETCH %s p%s" % (name, page))
        doc = fetch_and_save(name, sid, page)
        pages_fetched += 1
        if page == 1:
            agg = doc.get("commentAggregation") or {}
            site_total = doc.get("totalCount")
            if site_total is None:
                site_total = agg.get("totalCount")
            site_rating = fmt_rating_like_ships(agg.get("scoreAvg"), site_total)
        comments = doc.get("comments") or []
        n = len(comments)
        log(
            "  OK %s p%s n=%s total=%s rating=%s"
            % (name, page, n, site_total, site_rating)
        )
        new_on_page = 0
        old_on_page = 0
        for c in comments:
            row = map_comment(c, name, url, page)
            k = rowkey(row)
            if k in seen:
                old_on_page += 1
                hit_existing = True
            else:
                seen.add(k)
                added_rows.append(row)
                new_on_page += 1
        log("  page new=%s already_held=%s" % (new_on_page, old_on_page))
        if hit_existing:
            break
        if n == 0:
            exhausted = True
            break
        if site_total is not None and page * PAGE_SIZE >= int(site_total):
            exhausted = True
            break
        if n < PAGE_SIZE:
            exhausted = True
            break
        time.sleep(SLEEP)
        page += 1

    added = 0
    if added_rows:
        added, _ = append(added_rows)
    return {
        "name": name,
        "pages_fetched": pages_fetched,
        "site_review_count": site_total,
        "site_rating": site_rating,
        "new_mapped": len(added_rows),
        "added": added,
        "hit_existing": hit_existing,
        "exhausted": exhausted,
        "sentiment": Counter(r.get("sentiment_auto") or "" for r in added_rows),
        "blocked": None,
    }


def update_ships(site_meta: dict) -> None:
    path = os.path.join(ROOT, "ships.csv")
    rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
    cols = list(rows[0].keys())
    held, allr = current_held()
    pos = Counter(r["ship"] for r in allr if r.get("sentiment_auto") == "正向")
    neu = Counter(r["ship"] for r in allr if r.get("sentiment_auto") == "中性")
    neg = Counter(r["ship"] for r in allr if r.get("sentiment_auto") == "负向")
    for r in rows:
        name = r["ship"]
        r["reviews_collected"] = str(held.get(name, 0))
        r["positive_auto"] = str(pos.get(name, 0))
        r["negative_auto"] = str(neg.get(name, 0))
        info = site_meta.get(name)
        if not info:
            continue
        if info.get("site_review_count") not in (None, ""):
            r["site_review_count"] = str(info["site_review_count"])
        if info.get("site_rating"):
            r["site_rating"] = str(info["site_rating"])
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def main() -> int:
    os.makedirs(RAW_WEEK, exist_ok=True)
    started = ts()
    log("start incremental review refresh raw=%s sleep=%s" % (RAW_WEEK, SLEEP))
    seen, _ = load_existing_keys()
    log("existing review keys=%s" % len(seen))
    metas = load_ship_meta()
    log("ships=%s" % len(metas))
    results = []
    site_meta = {}
    blocked = None
    already = []
    pending = []
    for meta in metas:
        p1 = page_path(meta["name"], 1)
        if load_ok_page(p1):
            already.append(meta)
        else:
            pending.append(meta)
    if already:
        log("resume skip already-fetched p1: %s" % ", ".join(m["name"] for m in already))
    try:
        for i, meta in enumerate(pending):
            rec = process_ship_incremental(meta, seen)
            results.append(rec)
            site_meta[rec["name"]] = rec
            log(
                "SHIP %s added=%s site=%s rating=%s hit_existing=%s exhausted=%s"
                % (
                    rec["name"],
                    rec["added"],
                    rec["site_review_count"],
                    rec["site_rating"],
                    rec["hit_existing"],
                    rec["exhausted"],
                )
            )
            update_ships(site_meta)
            if i < len(pending) - 1:
                time.sleep(SLEEP)
    except RiskStop as e:
        blocked = str(e)
        log("STOP: %s" % e)
        # persist whatever site meta we already have
        update_ships(site_meta)

    # final ships rollup (in case last append happened after a mid-loop update)
    update_ships(site_meta)

    by_ship = []
    for rec in results:
        sent = rec.get("sentiment") or Counter()
        by_ship.append(
            {
                "ship": rec["name"],
                "added": rec["added"],
                "new_mapped": rec["new_mapped"],
                "pages_fetched": rec["pages_fetched"],
                "site_review_count": rec["site_review_count"],
                "site_rating": rec["site_rating"],
                "positive": int(sent.get("正向", 0)),
                "neutral": int(sent.get("中性", 0)),
                "negative": int(sent.get("负向", 0)),
                "hit_existing": rec["hit_existing"],
                "exhausted": rec["exhausted"],
            }
        )
    summary = {
        "started_at": started,
        "finished_at": ts(),
        "raw_dir": RAW_WEEK,
        "ships_attempted": len(results),
        "ships_total": len(metas),
        "added_total": sum(r["added"] for r in results),
        "blocked": blocked,
        "by_ship": by_ship,
    }
    with open(SUMMARY, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)
    log(
        "DONE added_total=%s ships=%s/%s blocked=%s"
        % (summary["added_total"], len(results), len(metas), blocked or "no")
    )
    return 2 if blocked else 0


PREV_SHIPS = os.path.join(ROOT, "listings_snapshots", "ships_20261121.csv")
EXTRA_SUMMARY = os.path.join(RAW_WEEK, "refresh_reviews_extra_summary.json")
MAX_EXTRA_PAGE = 5
MATERIAL_GAP = 2  # held-below-site gap treated as material when site count did not rise


def load_prev_site_counts():
    rows = list(csv.DictReader(open(PREV_SHIPS, encoding="utf-8-sig")))
    out = {}
    for r in rows:
        try:
            out[r["ship"]] = int(r["site_review_count"] or 0)
        except (TypeError, ValueError):
            out[r["ship"]] = 0
    return out


def select_extra_ships(metas):
    """Ships whose site count rose vs last week, or held is materially below site.

    Skip when held already exceeds site (known historical offset).
    """
    prev = load_prev_site_counts()
    selected = []
    skipped = []
    for m in metas:
        name, site, held = m["name"], int(m.get("site") or 0), int(m.get("held") or 0)
        prev_site = prev.get(name, 0)
        if held > site:
            skipped.append({"ship": name, "reason": "held_gt_site", "site": site, "held": held, "prev_site": prev_site})
            continue
        site_up = site > prev_site
        gap = site - held
        material = gap >= MATERIAL_GAP
        if site_up or material:
            selected.append({
                **m,
                "prev_site": prev_site,
                "site_delta": site - prev_site,
                "gap": gap,
                "reason": "site_up" if site_up else "material_gap",
            })
        else:
            skipped.append({
                "ship": name,
                "reason": "no_site_increase_and_no_material_gap",
                "site": site,
                "held": held,
                "prev_site": prev_site,
                "gap": gap,
            })
    return selected, skipped


def process_ship_extra_pages(meta, seen: set) -> dict:
    """Fetch pages 2..5. Map every comment; append only new ones.

    Do not stop at the first already-held review. Stop early if two
    consecutive pages add 0 new reviews, when page 5 is reached, or
    when page * pageSize >= site total.
    """
    name, sid, url = meta["name"], meta["ship_id"], meta["url"]
    site_total = meta.get("site") or 0
    site_rating = ""
    p1 = load_ok_page(page_path(name, 1))
    if p1:
        agg = p1.get("commentAggregation") or {}
        site_total = p1.get("totalCount")
        if site_total is None:
            site_total = agg.get("totalCount")
        site_rating = fmt_rating_like_ships(agg.get("scoreAvg"), site_total)

    added_rows = []
    pages_fetched = 0
    reused_pages = 0
    zero_streak = 0
    stop_reason = None
    exhausted = False
    page_details = []
    page = 2
    while page <= MAX_EXTRA_PAGE:
        path = page_path(name, page)
        doc = load_ok_page(path)
        reused = doc is not None
        if doc is None:
            log("FETCH %s p%s" % (name, page))
            doc = fetch_and_save(name, sid, page)
        else:
            log("REUSE %s p%s" % (name, page))
            reused_pages += 1
        pages_fetched += 1
        if doc.get("totalCount") is not None:
            site_total = doc.get("totalCount")
        agg = doc.get("commentAggregation") or {}
        if agg.get("scoreAvg") not in (None, "") and not site_rating:
            site_rating = fmt_rating_like_ships(agg.get("scoreAvg"), site_total)

        comments = doc.get("comments") or []
        n = len(comments)
        new_on_page = 0
        old_on_page = 0
        for c in comments:
            row = map_comment(c, name, url, page)
            k = rowkey(row)
            if k in seen:
                old_on_page += 1
            else:
                seen.add(k)
                added_rows.append(row)
                new_on_page += 1
        log(
            "  OK %s p%s n=%s new=%s already_held=%s total=%s"
            % (name, page, n, new_on_page, old_on_page, site_total)
        )
        page_details.append({
            "page": page,
            "n": n,
            "new": new_on_page,
            "already_held": old_on_page,
            "reused": reused,
        })
        if new_on_page == 0:
            zero_streak += 1
        else:
            zero_streak = 0

        if zero_streak >= 2:
            stop_reason = "two_consecutive_zero"
            break
        if site_total is not None and page * PAGE_SIZE >= int(site_total):
            stop_reason = "page_covers_site_total"
            exhausted = True
            break
        if n == 0 or n < PAGE_SIZE:
            stop_reason = "short_or_empty_page"
            exhausted = True
            break
        if page >= MAX_EXTRA_PAGE:
            stop_reason = "reached_page_5"
            break
        if not reused:
            time.sleep(SLEEP)
        page += 1

    added = 0
    if added_rows:
        added, _ = append(added_rows)
    return {
        "name": name,
        "reason": meta.get("reason"),
        "prev_site": meta.get("prev_site"),
        "site_delta": meta.get("site_delta"),
        "gap_before": meta.get("gap"),
        "pages_fetched": pages_fetched,
        "pages_reused": reused_pages,
        "page_details": page_details,
        "site_review_count": site_total,
        "site_rating": site_rating,
        "new_mapped": len(added_rows),
        "added": added,
        "stop_reason": stop_reason,
        "exhausted": exhausted,
        "sentiment": Counter(r.get("sentiment_auto") or "" for r in added_rows),
        "review_dates": [r.get("review_date") or "" for r in added_rows],
        "blocked": None,
    }


def main_extra_pages() -> int:
    os.makedirs(RAW_WEEK, exist_ok=True)
    started = ts()
    log("start extra-pages follow-up raw=%s sleep=%s max_page=%s" % (RAW_WEEK, SLEEP, MAX_EXTRA_PAGE))
    seen, _ = load_existing_keys()
    log("existing review keys=%s" % len(seen))
    metas = load_ship_meta()
    selected, skipped = select_extra_ships(metas)
    log(
        "extra-pages ships=%s skipped=%s"
        % (len(selected), len(skipped))
    )
    for rec in selected:
        log(
            "  TARGET %s reason=%s site=%s prev=%s held=%s gap=%s"
            % (rec["name"], rec["reason"], rec["site"], rec["prev_site"], rec["held"], rec["gap"])
        )
    for rec in skipped:
        log(
            "  SKIP %s reason=%s site=%s held=%s prev=%s"
            % (rec["ship"], rec["reason"], rec.get("site"), rec.get("held"), rec.get("prev_site"))
        )

    results = []
    site_meta = {}
    blocked = None
    try:
        for i, meta in enumerate(selected):
            rec = process_ship_extra_pages(meta, seen)
            results.append(rec)
            site_meta[rec["name"]] = rec
            log(
                "SHIP %s added=%s site=%s rating=%s stop=%s exhausted=%s"
                % (
                    rec["name"],
                    rec["added"],
                    rec["site_review_count"],
                    rec["site_rating"],
                    rec["stop_reason"],
                    rec["exhausted"],
                )
            )
            update_ships(site_meta)
            if i < len(selected) - 1:
                time.sleep(SLEEP)
    except RiskStop as e:
        blocked = str(e)
        log("STOP: %s" % e)
        update_ships(site_meta)

    update_ships(site_meta)

    by_ship = []
    for rec in results:
        sent = rec.get("sentiment") or Counter()
        by_ship.append(
            {
                "ship": rec["name"],
                "reason": rec.get("reason"),
                "added": rec["added"],
                "new_mapped": rec["new_mapped"],
                "pages_fetched": rec["pages_fetched"],
                "pages_reused": rec["pages_reused"],
                "page_details": rec["page_details"],
                "site_review_count": rec["site_review_count"],
                "site_rating": rec["site_rating"],
                "positive": int(sent.get("正向", 0)),
                "neutral": int(sent.get("中性", 0)),
                "negative": int(sent.get("负向", 0)),
                "review_dates": rec.get("review_dates") or [],
                "stop_reason": rec["stop_reason"],
                "exhausted": rec["exhausted"],
            }
        )
    summary = {
        "started_at": started,
        "finished_at": ts(),
        "raw_dir": RAW_WEEK,
        "ships_selected": [m["name"] for m in selected],
        "ships_skipped": skipped,
        "ships_attempted": len(results),
        "ships_selected_n": len(selected),
        "added_total": sum(r["added"] for r in results),
        "blocked": blocked,
        "by_ship": by_ship,
    }
    with open(EXTRA_SUMMARY, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)
    log(
        "DONE extra-pages added_total=%s ships=%s/%s blocked=%s"
        % (summary["added_total"], len(results), len(selected), blocked or "no")
    )
    return 2 if blocked else 0


if __name__ == "__main__":
    if "--extra-pages" in sys.argv:
        sys.exit(main_extra_pages())
    sys.exit(main())
