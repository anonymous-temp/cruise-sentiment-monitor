#!/usr/bin/env python3
"""携程：补采名单内其他竞品品牌（华夏/长航/星际/长江探索）的公开点评。
沿用 api_ingest 的公开点评接口、1.8秒以上间隔、遇限流即停；不登录、不绕验证。"""
import sys, csv, os
sys.path.insert(0, "/workspace/cruise_monitor")
import api_ingest as a
SH = [  # (船名[与entities一致], 监测品牌, shipId, slug)
 ("华夏二号","华夏",908,"damei-chinese_goddess_two"), ("华夏三号","华夏",922,"damei-chinese_goddess_three"), ("华夏五号","华夏",882,"damei-chinese_goddess_5"),
 ("长江壹号","长航",914,"yangtze_shipping-yangtze_1"), ("长江贰号","长航",902,"yangtze_shipping-yangtze_2"), ("长江叁号","长航",927,"yangtze_shipping-yangtze_3"),
 ("星际水晶","星际",909,"interstellar_cruise-interstellar_crystal"), ("星际阿波罗","星际",921,"interstellar_cruise-xing_ji_a_bo_luo"),
 ("星际领航","星际",917,"interstellar_cruise-xing_ji_ling_hang"), ("星际雅典娜","星际",920,"interstellar_cruise-xing_ji_ya_dian_na"),
 ("长江印象","星际",941,"interstellar_cruise-yangtza_river_impression"), ("长江探索号","长江探索",918,"orient_royal_cruise-yangzi_explorer"),
]
rows = list(csv.DictReader(open(a.SHIPS, encoding="utf-8-sig"))); cols = list(rows[0].keys()); have = {r["ship"] for r in rows}
for n, b, sid, slug in SH:
    a.BRAND[n] = "Z" + n; a.BMAP["Z" + n] = b
    if n not in have:
        rows.append(dict(platform="携程", brand=b, ship=n, ship_url=f"https://cruise.ctrip.com/newpackage/poi/{slug}?shipId={sid}", site_rating="", site_review_count="0", reviews_collected="0", positive_auto="0", negative_auto="0", note="20261127补采"))
with open(a.SHIPS, "w", encoding="utf-8-sig", newline="") as fh:
    w = csv.DictWriter(fh, fieldnames=cols); w.writeheader(); w.writerows(rows)
for m in a.load_ship_meta():
    if m["name"] in {s[0] for s in SH}:
        r = a.process_ship(m, target=None, reuse=True); print(r, flush=True)
        if r["blocked"]: print("STOP: 限流/拦截，停止", flush=True); break
