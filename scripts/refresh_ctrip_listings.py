#!/usr/bin/env python3
"""Refresh listings.csv 起价 / next departure from this week's productSearch
payloads (raw/sales_probe/pages), add newly appeared products for monitored
ships, and write a dated listings_price_basis with cabin / promo / type tags.

Does not invent cabin types: cabin is parsed from minPriceRemark with the
same regex as verify/parse_remarks.py. If a field cannot be refreshed, the
previous listings.csv value is kept.

Ctrip list 起价 is a list-page starting price, not a selling price.
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse, parse_qs

ROOT = "/workspace/cruise_monitor"
PAGES = os.path.join(ROOT, "raw", "sales_probe", "pages")
LISTINGS = os.path.join(ROOT, "listings.csv")
SALES = os.path.join(ROOT, "listings_sales.csv")
WEEKLY = os.path.join(ROOT, "weekly")
CST = timezone(timedelta(hours=8))
TODAY = datetime.now(CST).strftime("%Y%m%d")
WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

# listings.csv ship-name convention
SHIP_TO_LISTINGS = {
    "黄金2": "黄金2号",
    "黄金3": "黄金3号",
    "黄金5": "黄金5号",
    "黄金6": "黄金6号",
    "黄金8": "黄金8号",
    "世纪江山如诗观光船": "世纪江山如诗",
    "长江行·极光": "长江行",
    "长江行·揽月": "长江行",
    "长江行极光": "长江行",
    "长江行揽月": "长江行",
}

BRAND_MAP = {
    "世纪游轮": "世纪游轮(冠达)",
    "世纪": "世纪游轮(冠达)",
    "长江黄金游轮": "长江黄金游轮",
    "长江黄金": "长江黄金游轮",
    "总统游轮": "总统游轮",
    "美维": "美维(美国维多利亚系列)",
    "美国维多利亚": "美维(美国维多利亚系列)",
    "维多利亚": "美维(美国维多利亚系列)",
    "长江行游轮": "长江行游轮",
    "长江行": "长江行游轮",
}

MONITORED_BRANDS = set(BRAND_MAP.values())


def ts() -> str:
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S CST")


def listing_pid(url: str) -> str:
    m = re.search(r"/detail/p(\d+)", url or "")
    if m:
        return m.group(1)
    m = re.search(r"/c/(\d+)", url or "")
    if m:
        return m.group(1)
    return ""


def fmt_price(v) -> str:
    if v in (None, ""):
        return ""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    if x == int(x):
        return str(int(x))
    return str(x)


def fmt_dep(iso: str) -> str:
    if not iso:
        return ""
    try:
        dt = datetime.strptime(iso[:10], "%Y-%m-%d")
    except ValueError:
        return iso
    return "%04d %02d-%02d %s" % (dt.year, dt.month, dt.day, WEEKDAYS[dt.weekday()])


def parse_remark(remark_html: str) -> dict:
    rem = re.sub(r"<[^>]+>", "", remark_html or "")
    cabin = occ = ""
    m = re.search(r"查询出发日为(\d{4}-\d{2}-\d{2})\s*(.*?)，选择的情况下", rem)
    if m:
        s = m.group(2)
        mo = re.search(r"（([^）]*)）\s*$", s)
        if mo:
            occ = mo.group(1)
            cabin = s[: mo.start()].strip()
        else:
            cabin = s.strip()
    w = re.search(r"【(\d{4}/\d{2}/\d{2})】到【(\d{4}/\d{2}/\d{2})】", rem)
    return {
        "price_cabin": cabin,
        "price_occupancy": occ,
        "window_from": w.group(1) if w else "",
        "window_to": w.group(2) if w else "",
        "remark": rem[:400],
    }


def category_and_area(p: dict) -> tuple[str, str]:
    cat = ""
    area = ((p.get("basicInfo") or {}).get("extras") or {}).get("LINE_AREA") or ""
    for g in p.get("tagGroups") or []:
        if g.get("groupCode") == "PT_CATEGORY_TAG":
            for t in g.get("tags") or []:
                if t.get("tagName"):
                    cat = t["tagName"]
                    break
    return cat, area


def product_type_label(cat: str, area: str) -> str:
    if cat and area:
        return "%s·%s" % (cat, area)
    return cat or area or ""


def resource_tags(p: dict) -> str:
    tags = []
    for g in p.get("tagGroups") or []:
        if g.get("groupCode") in ("PT_RESOURCE_TAG", "COMPETITIVENESS_TAG"):
            for t in g.get("tags") or []:
                n = (t.get("tagName") or "").strip()
                if n and n not in tags:
                    tags.append(n)
    return "|".join(tags)


def source_url(p: dict) -> str:
    bi = p.get("basicInfo") or {}
    extras = bi.get("extras") or {}
    voya = str(extras.get("voyaId") or "") or ""
    pid = str(p.get("id") or bi.get("id") or "")
    detail = bi.get("detailUrl") or {}
    url = (
        detail.get("BST")
        or detail.get("H52BST")
        or detail.get("CRUISE_DETAIL_H5")
        or detail.get("H5")
        or ""
    )
    if url:
        return url.split("?")[0].rstrip("/") + ("/" if "/detail/p" in url else "")
    if p.get("productType") == "CRUISE" and voya:
        return "https://cruise.ctrip.com/newpackage/c/%s.html" % voya
    if pid:
        return "https://vacations.ctrip.com/travel/detail/p%s/" % pid
    return ""


def norm_url_key(url: str) -> str:
    if not url:
        return ""
    u = url.strip()
    # drop query for official c/ urls; keep p{id}
    pid = listing_pid(u)
    if pid:
        if "/c/" in u or "newpackage/c/" in u:
            return "c:" + pid
        return "p:" + pid
    return u.split("?")[0].rstrip("/")


def map_brand(company: str, ship: str, title: str) -> str:
    blob = " ".join([company or "", ship or "", title or ""])
    for k, v in (
        ("长江行", "长江行游轮"),
        ("长江黄金", "长江黄金游轮"),
        ("总统", "总统游轮"),
        ("美维", "美维(美国维多利亚系列)"),
        ("维多利亚", "美维(美国维多利亚系列)"),
        ("世纪", "世纪游轮(冠达)"),
    ):
        if k in blob:
            return v
    return BRAND_MAP.get(company or "", "")


def map_ship(api_ship: str, title: str, brand: str) -> str:
    s = (api_ship or "").strip()
    if s in SHIP_TO_LISTINGS:
        return SHIP_TO_LISTINGS[s]
    if re.fullmatch(r"黄金[0-9]", s):
        return s + "号"
    if "江山如诗" in s:
        return "世纪江山如诗"
    if s.startswith("长江行"):
        return "长江行"
    if s:
        return s
    # fallback from title
    for name in (
        "世纪远航号",
        "世纪凯歌号",
        "世纪荣耀号",
        "世纪绿洲号",
        "世纪梦想号",
        "世纪传奇号",
        "世纪之星",
        "世纪江山如诗",
        "黄金2号",
        "黄金3号",
        "黄金5号",
        "黄金6号",
        "黄金8号",
        "长江奇迹",
        "长江记忆",
        "美维凯悦",
        "美维凯娜",
        "美维凯璇",
        "美维凯蒂",
        "美维凯珍",
        "美维凯蕾",
        "总统八号",
        "总统七号",
        "总统六号",
        "总统二号",
    ):
        if name in (title or ""):
            return name
    if "极光" in (title or "") or "揽月" in (title or ""):
        return "长江行"
    return ""


def build_title(p: dict) -> str:
    bi = p.get("basicInfo") or {}
    ex = bi.get("extras") or {}
    alias = (ex.get("ALIAS_NAME") or "").strip()
    name = (bi.get("name") or bi.get("mainName") or "").strip()
    sub = (bi.get("subName") or "").strip()
    ship = ((p.get("shipInfo") or {}).get("name") or ex.get("ShipName") or "").strip()
    company = (((p.get("shipInfo") or {}).get("company") or {}).get("name") or "").strip()
    days = ex.get("DAYS") or ex.get("DAY_NIGHT_DESC") or ""
    line = (ex.get("SHIP_LINE_INFO") or "").strip()
    area = (ex.get("LINE_AREA") or "").strip()
    # Prefer a listings-like "brand·ship·area·route·N天N晚" when parts exist
    parts = []
    if company:
        parts.append(company.replace(" ", ""))
    if ship and ship not in "".join(parts):
        parts.append(ship)
    if area and area not in "".join(parts):
        parts.append(area)
    if alias and alias not in "".join(parts):
        parts.append(alias)
    elif line and line not in "".join(parts):
        parts.append(line)
    if days and "天" not in "".join(parts):
        nights = ex.get("NIGHTS")
        if nights not in (None, ""):
            parts.append("%s天%s晚" % (days, nights))
        elif "天" not in str(days):
            parts.append("%s天" % days)
        else:
            parts.append(str(days))
    if len(parts) >= 3:
        return "·".join(parts)
    if name and sub and sub not in name:
        return name + "·" + sub
    return name or sub or alias


def classify_type(row: dict) -> dict:
    """船票 / 套餐 / 观光船 / 长线 / 海外 — same rules as verify/recompute.py."""
    ptype = row.get("product_type") or ""
    title = row.get("title") or row.get("product_title") or ""
    ship = (row.get("ship") or "").strip()
    area = row.get("line_area") or ""
    try:
        days = float(row.get("days") or 0) if row.get("days") not in (None, "") else 0
    except (TypeError, ValueError):
        days = 0
    if not days:
        m = re.search(r"(\d+)天", title)
        days = float(m.group(1)) if m else 0
    try:
        price = float(row.get("api_price") or row.get("price") or 0)
    except (TypeError, ValueError):
        price = 0
    is_ticket = ("船票" in ptype) or (row.get("api_type") == "CRUISE")
    is_pkg = ("套餐" in ptype) or (str(row.get("is_package")).lower() == "true" and "船票" not in ptype)
    # category tag is authoritative for 船票 vs 套餐 when present
    if "船票" in ptype:
        is_ticket, is_pkg = True, False
    elif "套餐" in ptype:
        is_ticket, is_pkg = False, True
    is_sight = ("江山如诗" in ship) or ("观光船" in title) or ("观光船" in ptype)
    is_eu = ("欧洲" in ptype) or ("欧洲" in area) or (ship == "世纪之星") or ("欧洲" in title)
    is_long = (ship == "世纪传奇号") and (
        price >= 15000 or days >= 6 or ("上海" in title)
    )
    tags = []
    if is_ticket:
        tags.append("船票")
    if is_pkg:
        tags.append("套餐")
    if is_sight:
        tags.append("观光船")
    if is_long:
        tags.append("长线")
    if is_eu:
        tags.append("海外")
    promo = ""
    try:
        ap = float(row["api_price"]) if row.get("api_price") not in (None, "") else None
        ao = float(row["api_original"]) if row.get("api_original") not in (None, "") else None
        if ap is not None and ao is not None:
            promo = "促销价" if ao > ap + 1 else "原价"
    except (TypeError, ValueError):
        promo = ""
    return {
        "type_tags": "|".join(tags),
        "is_ticket": "1" if is_ticket else "0",
        "is_package_tag": "1" if is_pkg else "0",
        "is_sightseeing": "1" if is_sight else "0",
        "is_longhaul": "1" if is_long else "0",
        "is_overseas": "1" if is_eu else "0",
        "price_promo": promo,
    }


def parse_product(p: dict, source_file: str) -> dict:
    bi = p.get("basicInfo") or {}
    ex = bi.get("extras") or {}
    pi = p.get("priceInfo") or {}
    voya = str(ex.get("voyaId") or "") or ""
    pid = str(p.get("id") or bi.get("id") or "")
    ship_info = p.get("shipInfo") or {}
    company = ((ship_info.get("company") or {}).get("name")) or ""
    ship_api = ship_info.get("name") or ex.get("ShipName") or ""
    title = build_title(p)
    brand = map_brand(company, ship_api, title)
    ship = map_ship(ship_api, title, brand)
    cat, area = category_and_area(p)
    ptype = product_type_label(cat, area or ex.get("LINE_AREA") or "")
    parsed = parse_remark(pi.get("minPriceRemark") or "")
    tc = (((p.get("statistics") or {}).get("orderInfo") or {}).get("touristCounts") or {})
    url = source_url(p)
    rec = {
        "product_id": pid,
        "voya_id": voya,
        "api_id": pid,
        "api_ship": ship_api,
        "api_type": p.get("productType") or "",
        "api_price": pi.get("price"),
        "api_original": pi.get("originalPrice"),
        "api_dep": pi.get("departureDate") or "",
        "vendor": (p.get("vendorInfo") or {}).get("vendorFullName") or "",
        "sale_mode": ex.get("SALE_MODE") or "",
        "line_area": area or ex.get("LINE_AREA") or "",
        "ship_line": ex.get("SHIP_LINE_INFO") or "",
        "days": ex.get("DAYS") or "",
        "is_package": ex.get("IS_PACKAGE") or "",
        "title_api": title,
        "brand": brand,
        "ship": ship,
        "product_type": ptype,
        "source_url": url,
        "comment_score": ship_info.get("commentScore") or "",
        "comment_count": ship_info.get("commentCount") or "",
        "feature_tags": resource_tags(p),
        "exact_sold": tc.get("TOTAL") if tc.get("TOTAL") not in (None, "") else "",
        "exact_sold_desc": tc.get("TotalDesc") or "",
        "fuzzy_sold": tc.get("FuzzyTotal") or "",
        "fuzzy_sold_desc": tc.get("FuzzyTotalDesc") or "",
        "source_file": os.path.basename(source_file),
        "company": company,
        **parsed,
    }
    rec.update(classify_type(rec))
    return rec


def load_api_products(pages_dir: str) -> dict:
    """Index by p:{id} and c:{voya}."""
    store = {}
    files = sorted(
        os.path.join(pages_dir, f)
        for f in os.listdir(pages_dir)
        if f.endswith(".json") and f.startswith("kw_")
    )
    for path in files:
        try:
            doc = json.load(open(path, encoding="utf-8"))
        except Exception:
            continue
        for p in doc.get("products") or []:
            rec = parse_product(p, path)
            keys = []
            if rec["product_id"]:
                keys.append("p:" + rec["product_id"])
            if rec["voya_id"]:
                keys.append("c:" + rec["voya_id"])
            for k in keys:
                old = store.get(k)
                if not old or (not old.get("exact_sold") and rec.get("exact_sold")):
                    store[k] = rec
    return store, files


def monitored_ship_set(listings: list[dict]) -> set:
    ships = set()
    for r in listings:
        s = (r.get("ship") or "").strip()
        if s:
            ships.add(s)
    # always include ships.csv names normalized to listings convention
    ships.update(
        [
            "世纪远航号",
            "世纪凯歌号",
            "世纪荣耀号",
            "世纪绿洲号",
            "世纪梦想号",
            "世纪传奇号",
            "世纪之星",
            "世纪江山如诗",
            "黄金2号",
            "黄金3号",
            "黄金5号",
            "黄金6号",
            "黄金8号",
            "长江奇迹",
            "长江记忆",
            "美维凯悦",
            "美维凯娜",
            "美维凯璇",
            "美维凯蒂",
            "美维凯珍",
            "美维凯蕾",
            "总统八号",
            "总统七号",
            "总统六号",
            "总统二号",
            "长江行",
        ]
    )
    return ships


def fill_blank_ship(r: dict) -> str:
    s = (r.get("ship") or "").strip()
    if s:
        return s
    title = r.get("product_title") or ""
    if "世纪传奇号" in title or "世纪传奇" in title:
        return "世纪传奇号"
    return s


def update_listings(listings: list[dict], api: dict, monitored: set) -> dict:
    # index api also by product id without prefix for safety
    by_key = api
    matched = 0
    updated_price = 0
    updated_dep = 0
    unmatched = []
    used_keys = set()
    out = []
    for r in listings:
        r = dict(r)
        r["ship"] = fill_blank_ship(r)
        url = r.get("listing_url") or ""
        key = norm_url_key(url)
        rec = by_key.get(key)
        if not rec:
            # try the other prefix
            pid = listing_pid(url)
            if pid:
                rec = by_key.get("p:" + pid) or by_key.get("c:" + pid)
        if rec:
            matched += 1
            if rec.get("product_id"):
                used_keys.add("p:" + rec["product_id"])
            if rec.get("voya_id"):
                used_keys.add("c:" + rec["voya_id"])
            new_price = fmt_price(rec.get("api_price"))
            new_dep = fmt_dep(rec.get("api_dep") or "")
            if new_price:
                if r.get("price_cny_from_per_person") != new_price:
                    updated_price += 1
                r["price_cny_from_per_person"] = new_price
            if new_dep:
                if r.get("next_departure_shown") != new_dep:
                    updated_dep += 1
                r["next_departure_shown"] = new_dep
            if rec.get("comment_score"):
                r["ship_site_rating"] = fmt_price(rec["comment_score"]) if False else (
                    ("%.1f" % float(rec["comment_score"])) if str(rec["comment_score"]).replace(".", "", 1).isdigit() or _is_float(rec["comment_score"]) else r.get("ship_site_rating") or ""
                )
            if rec.get("comment_count") not in (None, ""):
                r["ship_site_review_count"] = str(int(float(rec["comment_count"]))) if _is_float(rec["comment_count"]) else str(rec["comment_count"])
            # keep existing title / product_type unless empty
            if not (r.get("product_type") or "").strip() and rec.get("product_type"):
                r["product_type"] = rec["product_type"]
        else:
            unmatched.append(
                {
                    "product_id": listing_pid(url),
                    "brand": r.get("brand"),
                    "ship": r.get("ship"),
                    "title": r.get("product_title"),
                    "url": url,
                    "product_type": r.get("product_type"),
                }
            )
        out.append(r)

    # new products for monitored ships not already in listings
    existing_keys = set()
    for r in out:
        k = norm_url_key(r.get("listing_url") or "")
        if k:
            existing_keys.add(k)
        pid = listing_pid(r.get("listing_url") or "")
        if pid:
            existing_keys.add("p:" + pid)
            existing_keys.add("c:" + pid)

    new_rows = []
    skipped_unmonitored = []
    seen_new = set()
    for k, rec in api.items():
        pid_key = "p:" + rec["product_id"] if rec.get("product_id") else ""
        voya_key = "c:" + rec["voya_id"] if rec.get("voya_id") else ""
        if (pid_key and pid_key in existing_keys) or (voya_key and voya_key in existing_keys):
            continue
        dedupe = pid_key or voya_key or k
        if dedupe in seen_new:
            continue
        brand = rec.get("brand") or ""
        ship = rec.get("ship") or ""
        if brand not in MONITORED_BRANDS or ship not in monitored:
            skipped_unmonitored.append(
                {
                    "product_id": rec.get("product_id"),
                    "voya_id": rec.get("voya_id"),
                    "brand": brand,
                    "ship": ship or rec.get("api_ship"),
                    "title": rec.get("title_api"),
                    "url": rec.get("source_url"),
                }
            )
            continue
        seen_new.add(dedupe)
        existing_keys.add(dedupe)
        url = rec.get("source_url") or ""
        new_rows.append(
            {
                "platform": "携程",
                "brand": brand,
                "ship": ship,
                "ship_site_rating": ("%.1f" % float(rec["comment_score"])) if _is_float(rec.get("comment_score")) else "",
                "ship_site_review_count": str(int(float(rec["comment_count"]))) if _is_float(rec.get("comment_count")) else "",
                "product_title": rec.get("title_api") or "",
                "product_type": rec.get("product_type") or "",
                "next_departure_shown": fmt_dep(rec.get("api_dep") or ""),
                "price_cny_from_per_person": fmt_price(rec.get("api_price")),
                "price_note": '起价(每人)，列表页"起"价',
                "sales_count": "列表页未显示",
                "feature_text": "",
                "tags": rec.get("feature_tags") or "",
                "listing_url": url,
                "list_page_no": "new-20261126",
            }
        )

    out.extend(new_rows)
    return {
        "rows": out,
        "matched": matched,
        "updated_price": updated_price,
        "updated_dep": updated_dep,
        "unmatched_listings": unmatched,
        "new_products": new_rows,
        "skipped_unmonitored": skipped_unmonitored,
    }


def _is_float(v) -> bool:
    try:
        float(v)
        return v not in (None, "")
    except (TypeError, ValueError):
        return False


def write_csv(path: str, rows: list[dict], fieldnames: list[str]) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def build_price_basis(listing_rows: list[dict], api: dict) -> list[dict]:
    sales_by_id = {}
    if os.path.exists(SALES):
        for r in csv.DictReader(open(SALES, encoding="utf-8-sig")):
            sales_by_id[r.get("product_id") or ""] = r
            if r.get("api_product_id"):
                sales_by_id.setdefault(r["api_product_id"], r)
    out = []
    for r in listing_rows:
        url = r.get("listing_url") or ""
        pid = listing_pid(url)
        key = norm_url_key(url)
        rec = api.get(key) or api.get("p:" + pid) or api.get("c:" + pid) or {}
        sold = sales_by_id.get(pid) or {}
        row = {
            "product_id": pid,
            "title": r.get("product_title") or rec.get("title_api") or "",
            "brand": r.get("brand") or "",
            "ship": (r.get("ship") or "").strip(),
            "price": r.get("price_cny_from_per_person") or "",
            "exact_sold": sold.get("exact_sold") or rec.get("exact_sold") or "",
            "exact_sold_desc": sold.get("exact_sold_desc") or rec.get("exact_sold_desc") or "",
            "fuzzy_sold": sold.get("fuzzy_sold") or rec.get("fuzzy_sold") or "",
            "fuzzy_sold_desc": sold.get("fuzzy_sold_desc") or rec.get("fuzzy_sold_desc") or "",
            "source_url": url,
            "fetched_at": sold.get("fetched_at") or ts(),
            "matched": "1" if rec else "0",
            "api_product_id": rec.get("product_id") or sold.get("api_product_id") or "",
            "voya_id": rec.get("voya_id") or sold.get("voya_id") or "",
            "product_type": r.get("product_type") or rec.get("product_type") or "",
            "key": rec.get("product_id") or pid,
            "api_id": rec.get("api_id") or rec.get("product_id") or "",
            "api_ship": rec.get("api_ship") or "",
            "api_type": rec.get("api_type") or "",
            "api_price": rec.get("api_price") if rec.get("api_price") not in (None, "") else "",
            "api_original": rec.get("api_original") if rec.get("api_original") not in (None, "") else "",
            "api_dep": rec.get("api_dep") or "",
            "price_cabin": rec.get("price_cabin") or "",
            "price_occupancy": rec.get("price_occupancy") or "",
            "window_from": rec.get("window_from") or "",
            "window_to": rec.get("window_to") or "",
            "vendor": rec.get("vendor") or "",
            "sale_mode": rec.get("sale_mode") or "",
            "line_area": rec.get("line_area") or "",
            "ship_line": rec.get("ship_line") or "",
            "days": rec.get("days") or "",
            "is_package": rec.get("is_package") or "",
            "remark": rec.get("remark") or "",
        }
        row.update(classify_type({**row, **rec}))
        out.append(row)
    return out


def rebuild_sales(listing_rows: list[dict], api: dict, existing_sales: list[dict]) -> list[dict]:
    prev = {}
    for r in existing_sales:
        k = r.get("product_id") or ""
        if k:
            prev[k] = r
        if r.get("api_product_id"):
            prev.setdefault(r["api_product_id"], r)
    out = []
    for r in listing_rows:
        url = r.get("listing_url") or ""
        pid = listing_pid(url)
        key = norm_url_key(url)
        rec = api.get(key) or api.get("p:" + pid) or api.get("c:" + pid)
        old = prev.get(pid) or {}
        if rec:
            sold = rec.get("exact_sold") if rec.get("exact_sold") not in (None, "") else old.get("exact_sold") or ""
            product_id = pid
            if key.startswith("c:") and rec.get("voya_id"):
                product_id = rec.get("voya_id") or pid
            out.append(
                {
                    "product_id": product_id,
                    "title": r.get("product_title") or rec.get("title_api") or "",
                    "brand": r.get("brand") or "",
                    "ship": (r.get("ship") or "").strip(),
                    "price": r.get("price_cny_from_per_person") or fmt_price(rec.get("api_price")),
                    "exact_sold": str(sold) if sold not in (None, "") else "",
                    "exact_sold_desc": rec.get("exact_sold_desc") or old.get("exact_sold_desc") or "",
                    "fuzzy_sold": rec.get("fuzzy_sold") or old.get("fuzzy_sold") or "",
                    "fuzzy_sold_desc": rec.get("fuzzy_sold_desc") or old.get("fuzzy_sold_desc") or "",
                    "source_url": url,
                    "fetched_at": old.get("fetched_at") or ts(),
                    "matched": "1",
                    "api_product_id": rec.get("product_id") or "",
                    "voya_id": rec.get("voya_id") or "",
                    "product_type": r.get("product_type") or "",
                }
            )
        else:
            # keep previous sales row if any, else a unmatched stub
            if old:
                row = dict(old)
                row["title"] = r.get("product_title") or row.get("title") or ""
                row["brand"] = r.get("brand") or row.get("brand") or ""
                row["ship"] = (r.get("ship") or row.get("ship") or "").strip()
                row["price"] = r.get("price_cny_from_per_person") or row.get("price") or ""
                row["source_url"] = url or row.get("source_url") or ""
                row["product_type"] = r.get("product_type") or row.get("product_type") or ""
                row["matched"] = row.get("matched") or "0"
                out.append(row)
            else:
                out.append(
                    {
                        "product_id": pid,
                        "title": r.get("product_title") or "",
                        "brand": r.get("brand") or "",
                        "ship": (r.get("ship") or "").strip(),
                        "price": r.get("price_cny_from_per_person") or "",
                        "exact_sold": "",
                        "exact_sold_desc": "",
                        "fuzzy_sold": "",
                        "fuzzy_sold_desc": "",
                        "source_url": url,
                        "fetched_at": ts(),
                        "matched": "0",
                        "api_product_id": "",
                        "voya_id": "",
                        "product_type": r.get("product_type") or "",
                    }
                )
    return out


SALES_FIELDS = [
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


def main() -> int:
    os.makedirs(WEEKLY, exist_ok=True)
    listings = list(csv.DictReader(open(LISTINGS, encoding="utf-8-sig")))
    list_fields = list(listings[0].keys())
    api, files = load_api_products(PAGES)
    # unique products
    uniq = {}
    for rec in api.values():
        uniq[rec.get("product_id") or rec.get("voya_id") or id(rec)] = rec
    monitored = monitored_ship_set(listings)
    result = update_listings(listings, api, monitored)
    write_csv(LISTINGS, result["rows"], list_fields)
    snap = os.path.join(ROOT, "listings_snapshots", "listings_%s.csv" % TODAY)
    write_csv(snap, result["rows"], list_fields)

    existing_sales = []
    if os.path.exists(SALES):
        existing_sales = list(csv.DictReader(open(SALES, encoding="utf-8-sig")))
    sales_rows = rebuild_sales(result["rows"], api, existing_sales)
    write_csv(SALES, sales_rows, SALES_FIELDS)

    basis = build_price_basis(result["rows"], api)
    basis_fields = list(basis[0].keys()) if basis else []
    basis_path = os.path.join(WEEKLY, "listings_price_basis_%s.csv" % TODAY)
    write_csv(basis_path, basis, basis_fields)

    n_cabin = sum(1 for r in basis if r.get("price_cabin"))
    n_promo = sum(1 for r in basis if r.get("price_promo"))
    type_counts = Counter(r.get("type_tags") or "(untagged)" for r in basis)
    unmatched_ids = [u["product_id"] for u in result["unmatched_listings"]]
    summary = {
        "fetched_at": ts(),
        "api_pages": len(files),
        "api_index_keys": len(api),
        "api_unique_products": len(uniq),
        "listings_before": len(listings),
        "listings_after": len(result["rows"]),
        "listings_matched": result["matched"],
        "updated_price": result["updated_price"],
        "updated_dep": result["updated_dep"],
        "unmatched_listings": result["unmatched_listings"],
        "new_products": [
            {
                "product_id": listing_pid(r["listing_url"]),
                "brand": r["brand"],
                "ship": r["ship"],
                "title": r["product_title"],
                "price": r["price_cny_from_per_person"],
                "dep": r["next_departure_shown"],
                "product_type": r["product_type"],
                "url": r["listing_url"],
            }
            for r in result["new_products"]
        ],
        "skipped_unmonitored_n": len(result["skipped_unmonitored"]),
        "skipped_unmonitored_ships": sorted(
            Counter(
                (x.get("brand") or "") + "/" + (x.get("ship") or "")
                for x in result["skipped_unmonitored"]
            ).items(),
            key=lambda kv: -kv[1],
        ),
        "price_basis": basis_path,
        "price_cabin_tagged": n_cabin,
        "price_promo_tagged": n_promo,
        "type_tag_counts": dict(type_counts),
        "snapshots": {"listings": snap, "sales_working": SALES},
    }
    summary_path = os.path.join(WEEKLY, "listings_refresh_%s.json" % TODAY)
    with open(summary_path, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)
    print(
        "listings %s->%s matched=%s price_upd=%s dep_upd=%s new=%s unmatched=%s cabin=%s/%s"
        % (
            len(listings),
            len(result["rows"]),
            result["matched"],
            result["updated_price"],
            result["updated_dep"],
            len(result["new_products"]),
            len(result["unmatched_listings"]),
            n_cabin,
            len(basis),
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
