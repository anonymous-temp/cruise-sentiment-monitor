#!/usr/bin/env python3
"""携程公开检索：业务部门名单中尚未纳入的 6 家（长江探索/长航/重轮/华夏/楚天/星际）的产品与已售（份）。
只抓第 1 页(≤50条)；间隔 2.5s；遇风险词立即停止。输出 weekly/ctrip_extra_brands_YYYYMMDD.csv
"""
import csv, os, sys, time, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fetch_sales as F
KW = ["长江探索", "华夏神女", "长航游轮", "重庆轮船", "楚天游轮", "星际游轮"]
rows = []; stat = {}
for kw in KW:
    prods = []
    for pg in range(1, 6):
        try: doc = F.search_page(kw, pg, 50)
        except F.RiskStop as e:
            print("STOP", kw, str(e)[:100]); stat[kw] = "risk_stop"; break
        got = doc.get("products") or []
        prods += got; time.sleep(2.5)
        if len(got) < 50: break
    if stat.get(kw) == "risk_stop": break
    doc = {"products": prods}
    r = doc.get("result") or doc
    prods = (doc.get("products") or (doc.get("result") or {}).get("products") or r.get("productList") or [])
    if not prods:
        for k, v in doc.items():
            if isinstance(v, list) and v and isinstance(v[0], dict) and ("basicInfo" in v[0]): prods = v
    ts = F.ts()
    for p in prods:
        try: rows.append(dict(F.parse_product(p, ts, kw), kw=kw))
        except Exception as e: pass
    stat[kw] = len(prods); print(kw, len(prods), flush=True); time.sleep(2.5)
out = os.path.join(F.ROOT, "weekly", "ctrip_extra_brands_20261126.csv")
if rows:
    keys = list(rows[0]); 
    with open(out, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=keys); w.writeheader(); w.writerows(rows)
print(stat, len(rows), out)
