#!/usr/bin/env python3
"""读取 monitor/*.csv，输出 monitor/summary.json（图表可用）与 monitor/_analysis_dump.txt（写 findings 用）。"""
import json, os, re, collections
import pandas as pd, yaml
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); MON = os.path.join(ROOT, "monitor")
T = yaml.safe_load(open(os.path.join(MON, "themes.yaml")))
TH = {t["id"]: t["name"] for t in T["themes"]}
BR = ["世纪", "长江行", "长江黄金", "美维", "总统", "长江探索", "长航", "重轮", "华夏", "楚天", "星际"]
P = pd.read_csv(os.path.join(MON, "posts.csv")); C = pd.read_csv(os.path.join(MON, "comments.csv"))
A = pd.read_csv(os.path.join(MON, "llm_answers.csv")); L = pd.read_csv(os.path.join(MON, "llm_citations.csv"))
COV = pd.read_csv(os.path.join(MON, "social_coverage.csv"))
for df in (P, C, A, L): 
    for c in ("brand_mentions", "brands_mentioned", "tags", "ships", "ships_mentioned"):
        if c in df: df[c] = df[c].fillna("")
num = lambda s: pd.to_numeric(s, errors="coerce").fillna(0)
P["eng"] = num(P.likes) + num(P.collects) + num(P.comments) + num(P.shares)
P["year"] = P.date.astype(str).str[:4]
U = P.sort_values("eng", ascending=False).drop_duplicates(["platform", "post_id"])  # 去重帖
U["has"] = U.brand_mentions.str.len() > 0
out = {"generated_from": "monitor/*.csv", "coverage": {}, "social": {}, "llm": {}, "themes": {}}
dump = []
def say(*a): dump.append(" ".join(str(x) for x in a))

# 覆盖
cov = COV.groupby("platform").agg(jobs=("query", "size"), ok=("platform_status", lambda x: (x == "ok").sum()),
      partial=("platform_status", lambda x: (x == "partial").sum()), failed=("platform_status", lambda x: (~x.isin(["ok", "partial"])).sum()),
      posts=("post_count", "sum")).reset_index()
out["coverage"]["social_by_platform"] = cov.to_dict("records")
out["coverage"]["social_jobs"] = int(COV[["query", "sort", "page"]].drop_duplicates().shape[0])
out["coverage"]["posts_rows"] = len(P); out["coverage"]["unique_posts"] = len(U); out["coverage"]["comments_rows"] = len(C)
out["coverage"]["llm_answers"] = len(A); out["coverage"]["llm_by_status"] = A.groupby(["provider", "source"]).size().unstack(fill_value=0).to_dict("index")
say("== COVERAGE"); say(cov.to_string()); say("unique posts", len(U), "comments", len(C)); say(A.groupby(["provider","source","status"]).size().to_string())

# 社媒声量：按平台 × 品牌（去重帖）
def sov(df):
    r = {}
    for b in BR:
        m = df[df.brand_mentions.str.contains(b)]
        r[b] = dict(posts=int(len(m)), eng=float(m.eng.sum()), pos=int((m.sentiment == "正向").sum()), neg=int((m.sentiment == "负向").sum()),
                    neu=int((m.sentiment == "中性").sum()), y2026=int((m.year == "2026").sum()))
    tp = sum(v["posts"] for v in r.values()) or 1; te = sum(v["eng"] for v in r.values()) or 1
    for v in r.values(): v["sov_posts_pct"] = round(100 * v["posts"] / tp, 1); v["sov_eng_pct"] = round(100 * v["eng"] / te, 1)
    return r
out["social"]["sov_all"] = sov(U)
out["social"]["sov_by_platform"] = {pf: sov(U[U.platform == pf]) for pf in T["platforms_social"]}
out["social"]["sov_theme_queries_only"] = sov(U[U.theme.str.startswith("T")])
say("== SOV all"); say(pd.DataFrame(out["social"]["sov_all"]).T.to_string())
say("== SOV theme-queries only (非品牌词)"); say(pd.DataFrame(out["social"]["sov_theme_queries_only"]).T.to_string())
for pf in T["platforms_social"]: say("--", pf); say(pd.DataFrame(out["social"]["sov_by_platform"][pf]).T[["posts", "sov_posts_pct", "sov_eng_pct", "pos", "neg"]].to_string())
# 评论里的品牌提及
cb = {b: dict(n=int(C.brand_mentions.str.contains(b).sum()), neg=int((C.brand_mentions.str.contains(b) & (C.sentiment == "负向")).sum()),
              pos=int((C.brand_mentions.str.contains(b) & (C.sentiment == "正向")).sum())) for b in BR}
out["social"]["comment_brand_mentions"] = cb; say("== comment brand mentions", cb)
# 世纪相关帖/评论的标签分布
cent_p = U[U.brand_mentions.str.contains("世纪")]
cent_c = C[C.brand_mentions.str.contains("世纪") | C.post_brand_mentions.fillna("").str.contains("世纪")]
def tagdist(df): 
    c = collections.Counter(t for x in df.tags for t in str(x).split("|") if t); return dict(c.most_common())
out["social"]["century_post_tags"] = tagdist(cent_p); out["social"]["century_comment_tags"] = tagdist(cent_c)
out["social"]["century_neg_comment_tags"] = tagdist(cent_c[cent_c.sentiment == "负向"])
say("== century post tags", out["social"]["century_post_tags"]); say("century neg comment tags", out["social"]["century_neg_comment_tags"])
ships = collections.Counter(s for x in U.ships for s in str(x).split("|") if s)
out["social"]["ship_mentions_posts"] = dict(ships.most_common(30)); say("== ships in posts", ships.most_common(30))
say("== century posts by year", cent_p.year.value_counts().to_dict())

# LLM
A["c"] = A.brands_mentioned.str.contains("世纪")
def llmstat(df):
    r = {"answers": int(len(df))}
    for b in BR + ["其他"]:
        m = df.brands_mentioned.str.contains(b); first = df.mention_order.fillna("").str.split(">").str[0] == b
        r[b] = dict(mention_rate=round(100 * m.mean(), 1) if len(df) else 0, first_rate=round(100 * first.mean(), 1) if len(df) else 0)
    rk = pd.to_numeric(df.century_rank, errors="coerce"); r["century_avg_rank"] = round(rk.mean(), 2) if rk.notna().any() else None
    r["century_sentiment"] = df.century_sentiment.value_counts().to_dict()
    return r
out["llm"]["overall"] = llmstat(A)
out["llm"]["by_provider"] = {p: llmstat(A[A.provider == p]) for p in T["providers_llm"]}
out["llm"]["by_theme"] = {t: llmstat(A[A.theme == t]) for t in list(TH) + ["品牌", "竞品"]}
say("== LLM overall", json.dumps(out["llm"]["overall"], ensure_ascii=False))
for p, v in out["llm"]["by_provider"].items(): say(p, json.dumps(v, ensure_ascii=False))
for p, v in out["llm"]["by_theme"].items(): say(p, json.dumps(v, ensure_ascii=False))
sh = collections.Counter(s for x in A.ships_mentioned for s in str(x).split("|") if s); out["llm"]["ship_mentions"] = dict(sh.most_common(30)); say("== LLM ships", sh.most_common(30))
# 引用来源
def site(d):
    d = str(d)
    for k, v in [("xiaohongshu", "小红书"), ("zhihu", "知乎"), ("ctrip", "携程"), ("tuniu", "途牛"), ("mafengwo", "马蜂窝"), ("qunar", "去哪儿"), ("fliggy", "飞猪"),
                 ("ly.com", "同程"), ("douyin", "抖音"), ("bilibili", "B站"), ("weibo", "微博"), ("qq.com", "腾讯/公众号"), ("weixin", "微信公众号"), ("baidu", "百度系"),
                 ("sohu", "搜狐"), ("163.com", "网易"), ("toutiao", "今日头条"), ("century", "世纪官网"), ("cjyl", "长江行官网"), ("csdn", "CSDN"), ("sina", "新浪"), ("ifeng", "凤凰"),
                 ("thepaper", "澎湃"), ("people", "人民网"), ("xinhua", "新华网"), ("gov.cn", "政府网站"), ("dianping", "大众点评"), ("meituan", "美团"), ("yangtze", "长江相关站"), ("sanxia", "三峡相关站"), ("36kr", "36氪")]:
        if k in d: return v
    return "其他:" + d
L["site"] = L.domain.map(site)
out["llm"]["citations_total"] = int(len(L)); out["llm"]["citation_sites"] = L.site.value_counts().head(30).to_dict()
out["llm"]["citation_sites_by_provider"] = {p: L[L.provider == p].site.value_counts().head(10).to_dict() for p in T["providers_llm"]}
out["llm"]["citation_domains"] = L.domain.value_counts().head(40).to_dict()
cc = L[L.brand_mentions.fillna("").str.contains("世纪")]
out["llm"]["century_citations"] = dict(n=int(len(cc)), sites=cc.site.value_counts().head(15).to_dict())
say("== citations sites", out["llm"]["citation_sites"]); say("by provider", json.dumps(out["llm"]["citation_sites_by_provider"], ensure_ascii=False))
say("domains", out["llm"]["citation_domains"]); say("century cites", out["llm"]["century_citations"])
say("cite years", L.date.astype(str).str[:4].value_counts().to_dict())

# 主题
for tid, name in TH.items():
    tp = U[U.theme == tid]; tc = C[C.theme == tid]; ta = A[A.theme == tid]; tl = L[L.theme == tid]
    qs = tc[tc.text.astype(str).str.contains(r"[?？]|吗|怎么|哪|多少|如何|推荐|值得")]
    o = dict(name=name, posts=int(len(tp)), eng=float(tp.eng.sum()), comments=int(len(tc)), by_platform=tp.platform.value_counts().to_dict(),
             sov=sov(tp), post_tags=tagdist(tp), comment_tags=tagdist(tc), question_comments=int(len(qs)),
             sentiment=tp.sentiment.value_counts().to_dict(), llm=llmstat(ta), llm_cite_sites=tl.site.value_counts().head(10).to_dict(),
             top_posts=tp.head(8)[["platform", "title", "author", "date", "eng", "brand_mentions", "url"]].to_dict("records"))
    out["themes"][tid] = o
    say(f"\n######## {tid} {name}: posts {len(tp)} eng {tp.eng.sum():.0f} comments {len(tc)} plat {o['by_platform']}")
    say("sov", {b: (v["posts"], v["sov_posts_pct"], v["sov_eng_pct"]) for b, v in o["sov"].items()}); say("tags", o["post_tags"]); say("ctags", o["comment_tags"])
    say("sent", o["sentiment"]); say("llm", json.dumps(o["llm"], ensure_ascii=False)); say("cites", o["llm_cite_sites"])
    for r in o["top_posts"]: say("  TOP", r["platform"], r["date"], int(r["eng"]), r["brand_mentions"], "|", str(r["title"])[:60], "|", r["url"][:120] if isinstance(r["url"], str) else "")
    for _, r in qs.sort_values("likes", ascending=False).head(25).iterrows(): say("  Q", r.platform, r.likes, str(r.text)[:90].replace("\n", " "))
    for _, r in ta.iterrows(): say("  LLM", r.provider, r.question, "|", r.mention_order, "| ships:", r.ships_mentioned)
json.dump(out, open(os.path.join(MON, "summary.json"), "w"), ensure_ascii=False, indent=1, default=str)
open(os.path.join(MON, "_analysis_dump.txt"), "w").write("\n".join(dump)); print("ok", len(dump))
