#!/usr/bin/env python3
"""生成业务人员使用的离线监控看板（单文件HTML，内嵌数据，可筛选、可导出CSV）。输出 web/世纪游轮舆情监控看板_YYYYMMDD.html"""
import os, json, sqlite3, datetime as dt, pandas as pd
S = os.path.dirname(os.path.abspath(__file__)); DATA = os.path.join(S, "data")
D = json.load(open(os.path.join(DATA, "dashboard.json")))
c = sqlite3.connect(os.path.join(DATA, "sentinel.db"))
it = pd.read_sql("select item_id, source_type, platform, primary_brand, brands, match_type, ships, route, product, voyage, date, title, text, author, account_type, url, rating, engagement, sentiment, category, subtype, problem_type, dept, risk_level, info_status, ai_verification, event_id from items where brands != '' or category != ''", c)
cases = pd.read_sql("select * from cases", c).drop(columns=["snapshot"], errors="ignore")
logs = pd.read_sql("select * from case_log order by id", c)
c.close()
it["text"] = (it.title.fillna("") + " " + it.text.fillna("")).str.strip().str.replace(r"\s+", " ", regex=True).str[:220]
it = it.drop(columns=["title"]).fillna("")
cols = list(it.columns); rows = it.values.tolist()
payload = dict(D=D, cols=cols, rows=rows, cases=cases.fillna("").to_dict("records"), logs=logs.fillna("").to_dict("records"))
html = open(os.path.join(S, "web", "dashboard_template.html"), encoding="utf-8").read()
out = os.path.join(S, "web", f"世纪游轮舆情监控看板_{D['asof'].replace('-', '')}.html")
open(out, "w", encoding="utf-8").write(html.replace("/*__DATA__*/null", json.dumps(payload, ensure_ascii=False, default=str)))
print(out, round(os.path.getsize(out) / 1e6, 1), "MB", len(rows), "rows")
