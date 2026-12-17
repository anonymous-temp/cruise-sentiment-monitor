#!/usr/bin/env python3
"""Fetch exact Ctrip sold counts (已售N) for Yangtze cruise listings.

Uses the public unauthenticated cruise productSearch API
(https://m.ctrip.com/restapi/soa2/20684/productSearch), the same
endpoint the Ctrip mobile cruise search page calls. The response
includes both a fuzzy bucket (FuzzyTotalDesc, e.g. 已售1000+) and an
exact total (TOTAL / TotalDesc, e.g. 1374 / 已售1374人). The exact
TOTAL matched the Ctrip app search figures (已售960份 / 已售1374份)
for 世纪远航号 products 48329350 and 48363279.

No login. Stops immediately on captcha / 访问异常 / risk pages.
Gentle pacing (default 2.2s between requests).

Usage:
  python3 /workspace/cruise_monitor/scripts/fetch_sales.py
  python3 /workspace/cruise_monitor/scripts/fetch_sales.py --sleep 2.5
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timezone, timedelta
from typing import Any

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LISTINGS = os.path.join(ROOT, "listings.csv")
OUT_CSV = os.path.join(ROOT, "listings_sales.csv")
RAW_DIR = os.path.join(ROOT, "raw", "sales_probe", "pages")
LOG_PATH = os.path.join(ROOT, "raw", "sales_probe", "fetch_sales.log")
SUMMARY_PATH = os.path.join(ROOT, "raw", "sales_probe", "fetch_sales_summary.json")
API = "https://m.ctrip.com/restapi/soa2/20684/productSearch"
CST = timezone(timedelta(hours=8))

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

# Brand / alias keywords used after per-ship searches to fill gaps
# (blank ship fields, sub-brands). Do NOT use short generic tokens such
# as "长江行" or "长江黄金" — those match the whole Yangtze catalog (1000+
# hits, 20 pages) and are unsafe for a weekly run.
ALIAS_KEYWORDS = [
    "世纪游轮",
    "总统游轮",
    "美维游轮",
    "长江行极光",
    "长江行揽月",
    "美维凯蕾",
]

# Ship names in listings.csv that must be replaced with more precise queries.
SHIP_KEYWORD_MAP = {
    "长江行": ["长江行极光", "长江行揽月"],
}

# Abort pagination if a keyword suddenly looks like a generic catalog dump.
BROAD_TOTAL_ABORT = 400

UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
    "Mobile/15E148 Safari/604.1"
)


class RiskStop(RuntimeError):
    pass


def now_cst() -> datetime:
    return datetime.now(CST)


def ts() -> str:
    return now_cst().strftime("%Y-%m-%d %H:%M:%S CST")


def log(msg: str) -> None:
    line = time.strftime("%H:%M:%S ") + msg
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    print(line, flush=True)


def listing_keys(url: str) -> list[str]:
    """Return match keys for a listing URL: p{id} and/or c{voyaId}."""
    keys = []
    m = re.search(r"/detail/p(\d+)", url or "")
    if m:
        keys.append("p" + m.group(1))
        keys.append(m.group(1))
    m = re.search(r"/c/(\d+)", url or "")
    if m:
        keys.append("c" + m.group(1))
        keys.append("voya:" + m.group(1))
    return keys


def primary_product_id(url: str) -> str:
    m = re.search(r"/detail/p(\d+)", url or "")
    if m:
        return m.group(1)
    m = re.search(r"/c/(\d+)", url or "")
    if m:
        return m.group(1)
    return ""


def build_payload(keyword: str, page_index: int, page_size: int) -> dict:
    return {
        "requestSource": "cruise",
        "imageOption": {"autoCrop": True, "height": 427, "width": 244},
        "marketingInfo": {"allianceId": 0, "sid": 0},
        "client": {
            "locale": "zh-CN",
            "currency": "CNY",
            "channel": 115,
            "crnVersion": "",
            "version": "",
            "pageId": "",
            "location": {"cityType": 3, "cityId": 0, "lat": "0", "lon": "0"},
            "cid": "",
            "uid": "",
        },
        "destination": {"keyword": keyword, "poid": 0, "type": ""},
        "filtered": {
            "tab": "4",
            "pageIndex": int(page_index),
            "pageSize": int(page_size),
            "sort": 8,
            "items": [],
        },
        "searchOption": {"returnMode": "all", "needAdProduct": False},
        "productOption": {
            "needBasicInfo": True,
            "needPrice": True,
            "needVendor": True,
            "needComment": True,
            "needOrder": True,
            "needRanking": True,
            "needLiveCast": True,
            "tagOption": ["PRODUCT_TAG", "FAVORITE_TAG"],
        },
        "extras": {
            "req_page_flag_test": "cru",
            "NEED_ALL_FILTERS": "true",
            "NEED_NEW_CRUISE_CARD": "true",
            "NO_DEPARTURE_CITY": "true",
            "needUserDiscountPrice": "true",
            "USE_NEW_PRICE": "true",
        },
    }


def check_risk(text: str, status: int | None = None) -> None:
    low = text.lower()
    hits = [w for w in RISK_WORDS if w.lower() in low or w in text]
    if hits:
        raise RiskStop("risk/captcha words in response: %s" % ", ".join(hits))
    # HTML interstitial instead of JSON
    stripped = text.lstrip()
    if stripped.startswith("<!") or stripped.lower().startswith("<html"):
        raise RiskStop("HTML response instead of JSON (possible block/captcha)")


def search_page(keyword: str, page_index: int, page_size: int, timeout: int = 25) -> dict:
    payload = build_payload(keyword, page_index, page_size)
    data = json.dumps(payload, ensure_ascii=False).encode()
    req = urllib.request.Request(
        API,
        data=data,
        headers={
            "Content-Type": "application/json;charset=utf-8",
            "Accept": "application/json",
            "User-Agent": UA,
            "x-ctx-Locale": "zh-CN",
            "origin": "https://m.ctrip.com",
            "referer": "https://m.ctrip.com/webapp/cruise/search",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            status = resp.status
    except urllib.error.HTTPError as e:
        body = e.read() if e.fp else b""
        text = body.decode("utf-8", errors="replace")
        check_risk(text, e.code)
        raise RiskStop("HTTP %s: %s" % (e.code, text[:200])) from e
    text = body.decode("utf-8", errors="replace")
    check_risk(text, status)
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as e:
        raise RiskStop("non-JSON response: %s" % text[:200]) from e
    ack = ((doc.get("ResponseStatus") or {}).get("Ack") or "")
    if ack and ack != "Success":
        raise RiskStop("API Ack=%s" % ack)
    return doc


def slug(keyword: str) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "_", keyword).strip("_")
    return s or "kw"


def parse_product(p: dict, fetched_at: str, source_keyword: str) -> dict:
    bi = p.get("basicInfo") or {}
    extras = bi.get("extras") or {}
    voya = str(extras.get("voyaId") or "") or ""
    pid = str(p.get("id") or bi.get("id") or "")
    title = (
        extras.get("ALIAS_NAME")
        or bi.get("name")
        or bi.get("mainName")
        or ""
    )
    sub = bi.get("subName") or ""
    if sub and sub not in title:
        full_title = title
    else:
        full_title = title
    price_info = p.get("priceInfo") or {}
    price = price_info.get("price")
    if price is None:
        price = ""
    else:
        price = str(price)
    ship = ((p.get("shipInfo") or {}).get("name")) or ""
    company = (((p.get("shipInfo") or {}).get("company") or {}).get("name")) or ""
    tc = (((p.get("statistics") or {}).get("orderInfo") or {}).get("touristCounts") or {})
    exact = tc.get("TOTAL")
    exact_desc = tc.get("TotalDesc") or ""
    fuzzy = tc.get("FuzzyTotal") or ""
    fuzzy_desc = tc.get("FuzzyTotalDesc") or ""
    detail = (bi.get("detailUrl") or {})
    source_url = (
        detail.get("BST")
        or detail.get("H52BST")
        or detail.get("CRUISE_DETAIL_H5")
        or detail.get("H5")
        or ""
    )
    if not source_url:
        if p.get("productType") == "CRUISE" and voya:
            source_url = "https://cruise.ctrip.com/newpackage/c/%s.html" % voya
        elif pid:
            source_url = "https://vacations.ctrip.com/travel/detail/p%s/" % pid
    keys = []
    if pid:
        keys += [pid, "p" + pid]
    if voya:
        keys += ["c" + voya, "voya:" + voya]
    return {
        "product_id": pid,
        "voya_id": voya,
        "product_type_api": p.get("productType") or "",
        "title": full_title,
        "sub_name": sub,
        "brand_api": company,
        "ship_api": ship,
        "price_api": price,
        "exact_sold": str(exact) if exact not in (None, "") else "",
        "exact_sold_desc": exact_desc,
        "fuzzy_sold": fuzzy,
        "fuzzy_sold_desc": fuzzy_desc,
        "source_url": source_url,
        "source_keyword": source_keyword,
        "fetched_at": fetched_at,
        "match_keys": keys,
        "comment_score": (p.get("shipInfo") or {}).get("commentScore") or "",
        "comment_count": (p.get("shipInfo") or {}).get("commentCount") or "",
    }


def merge_product(store: dict[str, dict], rec: dict) -> None:
    """Keep one record per product_id (prefer one with exact_sold)."""
    pid = rec.get("product_id") or ""
    voya = rec.get("voya_id") or ""
    key = "p:" + pid if pid else ("v:" + voya if voya else None)
    if not key:
        return
    old = store.get(key)
    if not old:
        store[key] = rec
        return
    # Prefer the row that has an exact sold count
    if not old.get("exact_sold") and rec.get("exact_sold"):
        store[key] = rec


def load_listings(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def keywords_from_listings(rows: list[dict]) -> list[str]:
    ships = []
    seen = set()

    def add(kw: str) -> None:
        if kw and kw not in seen:
            seen.add(kw)
            ships.append(kw)

    for r in rows:
        s = (r.get("ship") or "").strip()
        if not s:
            continue
        if s in SHIP_KEYWORD_MAP:
            for kw in SHIP_KEYWORD_MAP[s]:
                add(kw)
        else:
            add(s)
    for a in ALIAS_KEYWORDS:
        add(a)
    return ships


def search_keyword(
    keyword: str,
    page_size: int,
    sleep_s: float,
    last_req: list,
    max_pages: int = 10,
    broad_abort: int = BROAD_TOTAL_ABORT,
) -> list[dict]:
    fetched_at = ts()
    collected = []
    page = 1
    total = None
    while page <= max_pages:
        # pace
        if last_req[0] is not None:
            wait = sleep_s - (time.time() - last_req[0])
            if wait > 0:
                time.sleep(wait)
        last_req[0] = time.time()
        log("SEARCH kw=%s page=%s pageSize=%s" % (keyword, page, page_size))
        doc = search_page(keyword, page, page_size)
        last_req[0] = time.time()
        products = doc.get("products") or []
        total = doc.get("total") if doc.get("total") is not None else total
        if (
            page == 1
            and total is not None
            and broad_abort
            and int(total) >= int(broad_abort)
        ):
            log(
                "  SKIP-BROAD kw=%s total=%s (>=%s); not paginating this keyword"
                % (keyword, total, broad_abort)
            )
            # Keep page-1 rows (may still be useful) but do not walk 1000 results.
            for p in products:
                collected.append(parse_product(p, fetched_at, keyword))
            os.makedirs(RAW_DIR, exist_ok=True)
            raw_name = "kw_%s_p%s.json" % (slug(keyword), page)
            with open(os.path.join(RAW_DIR, raw_name), "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False)
            return collected
        # persist raw page
        os.makedirs(RAW_DIR, exist_ok=True)
        raw_name = "kw_%s_p%s.json" % (slug(keyword), page)
        with open(os.path.join(RAW_DIR, raw_name), "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)
        for p in products:
            collected.append(parse_product(p, fetched_at, keyword))
        n = len(products)
        log(
            "  OK total=%s got=%s page_n=%s exact=%s"
            % (
                total,
                len(collected),
                n,
                sum(1 for r in collected if r.get("exact_sold")),
            )
        )
        if n == 0:
            break
        if total is not None and len(collected) >= int(total):
            break
        if n < page_size:
            break
        page += 1
        fetched_at = ts()
    return collected


def write_output(rows: list[dict], api_by_key: dict[str, dict], out_path: str) -> tuple[list[dict], dict]:
    fetched_at_default = ts()
    out_rows = []
    matched = 0
    exact = 0
    for r in rows:
        keys = listing_keys(r.get("listing_url") or "")
        rec = None
        for k in keys:
            # try direct product id / voya maps
            rec = api_by_key.get(k)
            if rec:
                break
            if k.startswith("p") and k[1:].isdigit():
                rec = api_by_key.get(k[1:]) or api_by_key.get("p:" + k[1:])
            if rec:
                break
            if k.startswith("c") and k[1:].isdigit():
                rec = api_by_key.get("voya:" + k[1:]) or api_by_key.get("c" + k[1:])
            if rec:
                break
        if rec:
            matched += 1
            if rec.get("exact_sold"):
                exact += 1
            sold = rec.get("exact_sold") or ""
            title = r.get("product_title") or rec.get("title") or ""
            price = r.get("price_cny_from_per_person") or rec.get("price_api") or ""
            source_url = r.get("listing_url") or rec.get("source_url") or ""
            fetched_at = rec.get("fetched_at") or fetched_at_default
            product_id = rec.get("product_id") or primary_product_id(r.get("listing_url") or "")
            # official ticket: prefer voya_id as product_id if listing is c/{voya}
            if any(k.startswith("c") and k[1:].isdigit() for k in keys) and rec.get("voya_id"):
                # keep listing's c id (voya) as product_id for official tickets,
                # and also expose api product id in the row via source consistency
                product_id = rec.get("voya_id") or product_id
        else:
            sold = ""
            title = r.get("product_title") or ""
            price = r.get("price_cny_from_per_person") or ""
            source_url = r.get("listing_url") or ""
            fetched_at = fetched_at_default
            product_id = primary_product_id(r.get("listing_url") or "")
        out_rows.append(
            {
                "product_id": product_id,
                "title": title,
                "brand": r.get("brand") or "",
                "ship": (r.get("ship") or "").strip(),
                "price": price,
                "exact_sold": sold,
                "exact_sold_desc": (rec or {}).get("exact_sold_desc") or "",
                "fuzzy_sold": (rec or {}).get("fuzzy_sold") or "",
                "fuzzy_sold_desc": (rec or {}).get("fuzzy_sold_desc") or "",
                "source_url": source_url,
                "fetched_at": fetched_at,
                "matched": "1" if rec else "0",
                "api_product_id": (rec or {}).get("product_id") or "",
                "voya_id": (rec or {}).get("voya_id") or "",
                "product_type": r.get("product_type") or "",
            }
        )
    fieldnames = [
        "product_id",
        "title",
        "brand",
        "ship",
        "price",
        "exact_sold",
        "exact_sold_desc",
        "fuzzy_sold",
        "fuzzy_sold_desc",
        "source_url",
        "fetched_at",
        "matched",
        "api_product_id",
        "voya_id",
        "product_type",
    ]
    with open(out_path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(out_rows)
    stats = {"listings": len(rows), "matched": matched, "exact": exact}
    return out_rows, stats


def index_api(products: list[dict]) -> dict[str, dict]:
    idx: dict[str, dict] = {}

    def put(k: str, rec: dict) -> None:
        if not k:
            return
        old = idx.get(k)
        if not old or (not old.get("exact_sold") and rec.get("exact_sold")):
            idx[k] = rec

    for rec in products:
        for k in rec.get("match_keys") or []:
            put(k, rec)
        put(rec.get("product_id") or "", rec)
        if rec.get("voya_id"):
            put("voya:" + rec["voya_id"], rec)
            put("c" + rec["voya_id"], rec)
        put("p:" + (rec.get("product_id") or ""), rec)
    return idx


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Fetch exact Ctrip cruise sold counts")
    ap.add_argument("--listings", default=LISTINGS)
    ap.add_argument("--out", default=OUT_CSV)
    ap.add_argument("--sleep", type=float, default=2.2, help="seconds between API requests")
    ap.add_argument("--page-size", type=int, default=50)
    ap.add_argument(
        "--keywords",
        default="",
        help="comma-separated keywords (default: ships in listings + aliases)",
    )
    args = ap.parse_args(argv)

    os.makedirs(RAW_DIR, exist_ok=True)
    rows = load_listings(args.listings)
    if args.keywords:
        keywords = [k.strip() for k in args.keywords.split(",") if k.strip()]
    else:
        keywords = keywords_from_listings(rows)
    log(
        "start listings=%s keywords=%s sleep=%s pageSize=%s"
        % (len(rows), len(keywords), args.sleep, args.page_size)
    )

    store: dict[str, dict] = {}
    last_req = [None]  # mutable last request timestamp
    try:
        for kw in keywords:
            recs = search_keyword(kw, args.page_size, args.sleep, last_req)
            for rec in recs:
                merge_product(store, rec)
    except RiskStop as e:
        log("STOP: %s" % e)
        # still write whatever we have
        api_products = list(store.values())
        idx = index_api(api_products)
        out_rows, stats = write_output(rows, idx, args.out)
        summary = {
            "stopped": True,
            "reason": str(e),
            "fetched_at": ts(),
            "api_products": len(api_products),
            **stats,
        }
        with open(SUMMARY_PATH, "w", encoding="utf-8") as fh:
            json.dump(summary, fh, ensure_ascii=False, indent=2)
        log("wrote partial %s matched=%s exact=%s" % (args.out, stats["matched"], stats["exact"]))
        return 2

    api_products = list(store.values())
    idx = index_api(api_products)
    out_rows, stats = write_output(rows, idx, args.out)

    # coverage / known-case checks
    known = {
        "48363279": "1374",
        "48329350": "960",
    }
    known_ok = {}
    for pid, expected in known.items():
        hit = next((r for r in out_rows if r["product_id"] == pid or r.get("api_product_id") == pid), None)
        known_ok[pid] = {
            "expected": expected,
            "got": (hit or {}).get("exact_sold"),
            "match": (hit or {}).get("exact_sold") == expected,
        }

    # top products by sales per brand
    tops: dict[str, list] = {}
    by_brand: dict[str, list] = {}
    for r in out_rows:
        if not r.get("exact_sold"):
            continue
        by_brand.setdefault(r["brand"], []).append(r)
    top_report = {}
    for brand, items in by_brand.items():
        items = sorted(items, key=lambda x: int(x["exact_sold"]), reverse=True)
        top_report[brand] = [
            {
                "product_id": x["product_id"],
                "ship": x["ship"],
                "title": x["title"][:80],
                "price": x["price"],
                "exact_sold": int(x["exact_sold"]),
            }
            for x in items[:8]
        ]

    coverage_by_brand = {}
    for r in out_rows:
        b = r["brand"] or "(blank)"
        d = coverage_by_brand.setdefault(b, {"listings": 0, "exact": 0})
        d["listings"] += 1
        if r.get("exact_sold"):
            d["exact"] += 1

    summary = {
        "stopped": False,
        "fetched_at": ts(),
        "api_products": len(api_products),
        "api_with_exact": sum(1 for p in api_products if p.get("exact_sold")),
        "listings": stats["listings"],
        "listings_matched": stats["matched"],
        "listings_with_exact": stats["exact"],
        "coverage_pct": round(100.0 * stats["exact"] / stats["listings"], 1) if stats["listings"] else 0,
        "known_cases": known_ok,
        "coverage_by_brand": coverage_by_brand,
        "top_by_brand": top_report,
        "out": args.out,
    }
    with open(SUMMARY_PATH, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)

    log(
        "DONE listings=%s matched=%s exact=%s coverage=%s%% api_products=%s"
        % (
            stats["listings"],
            stats["matched"],
            stats["exact"],
            summary["coverage_pct"],
            len(api_products),
        )
    )
    for pid, info in known_ok.items():
        log("  known %s expected=%s got=%s ok=%s" % (pid, info["expected"], info["got"], info["match"]))
    for brand, d in coverage_by_brand.items():
        log("  brand %s exact %s/%s" % (brand, d["exact"], d["listings"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
