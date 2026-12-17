#!/usr/bin/env python3
"""交易平台点评负面五大类标注（业务部门口径）。输出 weekly/negative_categories_<date>.csv 与汇总 .json。不改动 reviews.csv。"""
import sys, os, json, datetime as dt
import pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from neg_taxonomy import neg_category, PRIORITY
R = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); D = dt.date.today().strftime("%Y%m%d")
rows = []
for f in ("reviews.csv", "fliggy_reviews.csv"):
    df = pd.read_csv(os.path.join(R, f)); df["rating_5"] = pd.to_numeric(df.rating_5, errors="coerce")
    df = df[(df.sentiment_auto == "负向") | (df.rating_5 <= 3)].copy()
    for _, r in df.iterrows():
        allc, prim = neg_category(r.review_text, "负向")
        rows.append(dict(platform=r.platform, brand=r.brand, ship=r.ship, review_date=r.review_date, depart_date=r.depart_date, rating_5=r.rating_5,
                         sentiment_auto=r.sentiment_auto, neg_categories=allc, neg_primary=prim, review_text=str(r.review_text)[:800]))
o = pd.DataFrame(rows); o.to_csv(os.path.join(R, "weekly", f"negative_categories_{D}.csv"), index=False, encoding="utf-8-sig")
o["y"] = o.review_date.astype(str).str[:4]
s = {"rows": len(o), "by_primary": o.neg_primary.value_counts().to_dict(),
     "by_brand_primary": {b: g.neg_primary.value_counts().to_dict() for b, g in o.groupby("brand")},
     "y2026_by_primary": o[o.y == "2026"].neg_primary.value_counts().to_dict(),
     "any_category_counts": {c: int(o.neg_categories.str.contains(c).sum()) for c in PRIORITY}}
json.dump(s, open(os.path.join(R, "weekly", f"negative_categories_{D}_summary.json"), "w"), ensure_ascii=False, indent=1)
print(json.dumps(s, ensure_ascii=False))
