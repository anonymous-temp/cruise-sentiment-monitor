#!/usr/bin/env python3
"""携程：补采名单内其他竞品品牌（华夏/长航/星际/长江探索）的公开点评。
沿用 api_ingest 的公开点评接口、1.8秒以上间隔、遇限流即停；不登录、不绕验证。"""
import sys, csv, os
sys.path.insert(0, "/workspace/cruise_monitor")
import api_ingest as a
SH = [
 ("长江如歌","楚天",1499,"b.c.s-chang_jiang_ru_ge"), ("长江神话","楚天",7526,"b.c.s-changjiangshenhua"),
 ("长江发现","楚天",939,"b.c.s-yangtze__discovery"), ("长江传说","楚天",912,"b.c.s-yangtze_legend"),
 ("长江云帆","重轮",7533,"chonglun_jituan_jianjie-chonglun_changjiang_yunfan"),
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
