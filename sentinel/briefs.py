#!/usr/bin/env python3
"""晨报 / 每日动态 / 周报：从监测库生成企业微信消息（markdown）与结构化事实（JSON），可直接推送。

  python3 sentinel/briefs.py morning --asof 2026-12-16 [--format md|json] [--send] [--ai]
  python3 sentinel/briefs.py daily   --asof 2026-12-16 ...
  python3 sentinel/briefs.py weekly  --asof 2026-12-14 ...      # asof = 周日；--send 时附上周报 docx

- 晨报（每天 08:30）：昨天以来世纪的负面与风险、需要处理的工单、竞品要点、热榜命中、数据缺口。
- 每日动态（每天 18:00）：今天世纪与竞品的内容动态、营销动作、交易平台新评价、指数变化、热榜。
- 周报（每周一 09:00）：本周 vs 上周的声量/情感/问题结构、一级二级事件、竞品对比、数据完整性，并附 Word 周报。
所有数字都由数据库计算；--ai 时追加 DeepSeek 写的 2–3 句解读，解读里出现数据中没有的数字会被整段丢弃。
渠道未采到时写“未采到”，不写“无新增”。
"""
import argparse, datetime as dt, json, os, re, sqlite3, sys

S = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(S); DATA = os.path.join(S, "data")
sys.path.insert(0, S)
import pandas as pd  # noqa: E402
import poster as PO  # noqa: E402

SELF = "世纪"
COMP = ["长江探索", "长江行", "长航", "重轮", "美维", "黄金", "华夏", "楚天", "星际", "总统"]
OTA = ["携程", "同程", "去哪儿", "飞猪", "美团", "大众点评", "途牛"]
LV = {1: "一级", 2: "二级", 3: "三级"}
WEEKDAY = "一二三四五六日"


def sentinel_db():
    return os.environ.get("CRUISE_SENTINEL_DB", os.path.join(DATA, "sentinel.db"))


def collect_db():
    return os.environ.get("CRUISE_COLLECT_DB", os.path.join(DATA, "collect.db"))


def ro(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True) if os.path.exists(path) else None


def q(con, sql, params=()):
    if con is None:
        return pd.DataFrame()
    try:
        return pd.read_sql(sql, con, params=params)
    except Exception:
        return pd.DataFrame()


def has(con, table):
    return con is not None and bool(con.execute("select 1 from sqlite_master where name=?", (table,)).fetchone())


def display_names():
    import yaml
    E = yaml.safe_load(open(os.path.join(S, "config", "entities.yaml"), encoding="utf-8"))
    return {b: (d.get("display") or b).split("（")[0] for b, d in E["brands"].items()}


def brand_mask(df, b):
    return df.brands.fillna("").astype(str).str.split("|").map(lambda l: b in l).astype(bool) if len(df) else pd.Series(dtype=bool)


def snip(r, n=46):
    t = re.sub(r"\s+", " ", f"{r.get('title') or ''} {r.get('text') or ''}").strip()
    t = re.sub(r"[\[\]<>]", "", t)
    return t[:n] + ("…" if len(t) > n else "")


def short_url(u):
    """公众号链接只保留定位文章所需的 __biz/mid/idx/sn，去掉 chksm 等长参数（企业微信消息有长度上限）。"""
    if "mp.weixin.qq.com/s?" in u:
        keep = re.findall(r"(?:__biz|mid|idx|sn)=[^&#]+", u)
        return "https://mp.weixin.qq.com/s?" + "&".join(keep) if keep else u
    return u


def link(r):
    lab = f"{r.get('platform', '')}·{str(r.get('date', ''))[5:10]}"
    u = short_url(str(r.get("url") or ""))
    return f"[{lab}]({u})" if u.startswith("http") else f"[{lab}]"


def cn_date(d):
    d = pd.Timestamp(d)
    return f"{d.month}月{d.day}日（周{WEEKDAY[d.weekday()]}）"


# ---------------------------------------------------------------- 数据装载
def load(since, until):
    s, c = ro(sentinel_db()), ro(collect_db())
    it = q(s, "select * from items where date between ? and ?", (since, until))
    for col in ("engagement", "risk_level", "rating", "rating_star", "needs_review", "promo", "brand_event"):
        if col in it:
            it[col] = pd.to_numeric(it[col], errors="coerce")
    ev = q(s, "select * from events")
    cs = q(s, "select * from cases") if has(s, "cases") else pd.DataFrame()
    wh = q(s, "select * from watch_hits") if has(s, "watch_hits") else pd.DataFrame()
    fresh = q(s, "select platform, max(date) d from items group by platform")
    return dict(it=it, ev=ev, cs=cs, wh=wh, fresh=dict(zip(fresh.platform, fresh.d)) if len(fresh) else {}, s=s, c=c)


def gaps(asof, fresh, c):
    """本期缺数：采集台账本期未成功 + 交易平台数据截至日早于窗口。"""
    out, ok_pf = [], set()
    w0 = (pd.Timestamp(asof) - pd.Timedelta(days=1)).date().isoformat()
    if has(c, "runs"):
        r = q(c, "select platform, status, finished_at from runs where status!='running'")
        ok_pf = set(r[r.status.isin(["ok_new", "ok_no_new"]) & (r.finished_at >= w0)].platform)
        for pf, g in r.groupby("platform"):
            last = g.sort_values("finished_at").iloc[-1]
            ok = g[g.status.isin(["ok_new", "ok_no_new"]) & (g.finished_at >= w0)]
            if not len(ok):
                out.append(dict(channel=pf, reason=f"最近一次采集{ {'auth_expired': '会话失效', 'need_verify': '遇到平台校验已停止', 'partial': '部分覆盖', 'error': '异常', 'parser_broken': '页面结构变化'}.get(last.status, last.status)}"))
    known = {g["channel"] for g in out} | ok_pf    # 台账显示本期采集成功 = 确无新增，不算缺口
    for pf in OTA:
        d = fresh.get(pf)
        if d and pf not in known and d < w0:
            out.append(dict(channel=pf, reason=f"数据截至{d[5:]}"))
    return out


def hotlist(c, since_ts):
    if not has(c, "hotlist_snapshots"):
        return []
    h = q(c, "select platform, board, rank, word, hot_value, url, matched_brand, matched_term, ts from hotlist_snapshots "
             "where ts>=? and coalesce(matched_brand,'')!=''", (since_ts,))
    if not len(h):
        return []
    h = h.sort_values("rank").drop_duplicates(["platform", "word"])
    return h.head(10).to_dict("records")


METRIC_NAME = {"search_index": "搜索指数", "feed_index": "资讯指数", "douyin_search": "搜索热度", "douyin_composite": "综合热度"}


def metric_name(m):
    m = str(m or "")
    if m.endswith("search_hot_list"):
        return "搜索热度"
    if m.endswith(".hot_list"):
        return "综合热度"
    return METRIC_NAME.get(m, m)


def index_moves(c, asof):
    """主关键词的最新指数与前 7 日均值（百度/抖音分开，不相加）。
    2026-12-16：末尾连续为 0 而之前有数 = 当天还没出数（第三方抖音热度最近一天常返回 0），不当作“跌到 0、-100%”。"""
    if not has(c, "index_daily"):
        return []
    import analytics as A
    prim = A.primary_keywords()
    d = q(c, "select date, platform, metric, provider, keyword, brand, value from index_daily where status='ok' and value is not null "
             "and device in ('all','') and region in ('全国','') and date<=?", (asof,))
    out = []
    for b, kw in prim.items():
        x = d[d.keyword == kw]
        for (pf, m, prov), g in x.groupby(["platform", "metric", "provider"]):
            g = g.sort_values("date")
            while len(g) > 1 and g.iloc[-1].value == 0 and (g.value > 0).any():
                g = g.iloc[:-1]
            last = g.iloc[-1]
            prev = g[(g.date < last.date) & (g.date >= (pd.Timestamp(last.date) - pd.Timedelta(days=7)).date().isoformat())]
            base = prev.value.mean() if len(prev) else None
            out.append(dict(brand=b, keyword=kw, platform=pf, metric=m, metric_name=metric_name(m), third_party=prov == "tikhub", date=last.date, value=round(float(last.value), 1),
                            avg7=None if base is None else round(float(base), 1),
                            change_pct=None if not base else round((last.value - base) / base * 100, 1)))
    return out


def sent_counts(df):
    v = df.sentiment.value_counts() if len(df) else pd.Series(dtype=int)
    return dict(n=int(len(df)), pos=int(v.get("正面", 0)), neu=int(v.get("中性", 0)), neg=int(v.get("负面", 0)),
                eng=int(df.engagement.fillna(0).sum()) if len(df) else 0)


def risk_list(df, k=5):
    if not len(df):
        return []
    x = df[(df.category.fillna("") != "") | (df.sentiment == "负面")].copy()
    x["rl"] = x.risk_level.fillna(9).replace(0, 9)
    x = x[x.get("dup_of", pd.Series("", index=x.index)).fillna("") == ""]
    x = x.sort_values(["rl", "engagement"], ascending=[True, False]).head(k)
    return [dict(platform=r.platform, date=r.date, ships=r.ships or "", subtype=r.subtype or "负面", level=int(r.rl) if r.rl < 9 else None,
                 needs_review=int(r.get("needs_review") or 0), url=r.url, title=r.title, text=r.text, engagement=int(r.engagement or 0)) for _, r in x.iterrows()]


def comp_summary(df, names, k_per=1):
    rows = []
    for b in COMP:
        g = df[brand_mask(df, b)] if len(df) else df
        if not len(g):
            continue
        top = g.sort_values("engagement", ascending=False)
        promo = g[(g.get("promo", 0).fillna(0) == 1) | (g.get("brand_event", 0).fillna(0) == 1)]
        pick = (promo if len(promo) else top).sort_values("engagement", ascending=False).head(k_per)
        rows.append(dict(brand=b, name=names.get(b, b), **sent_counts(g),
                         highlights=[dict(platform=r.platform, date=r.date, url=r.url, title=r.title, text=r.text, engagement=int(r.engagement or 0),
                                          promo=int((r.get("promo") or 0) == 1 or (r.get("brand_event") or 0) == 1)) for _, r in pick.iterrows()]))
    return sorted(rows, key=lambda r: (-r["n"], -r["eng"]))


def cases_status(cs, now):
    if not len(cs):
        return dict(open=0, by_progress={}, overdue=[])
    o = cs[cs.progress != "已归档"].copy()
    o["age_h"] = (pd.Timestamp(now) - pd.to_datetime(o.created_at, errors="coerce", utc=True).dt.tz_convert(None)).dt.total_seconds() / 3600
    lvl = pd.to_numeric(o.risk_level, errors="coerce")
    over = o[((lvl == 1) & (o.progress == "待分配") & (o.age_h > 2)) | ((lvl == 2) & (o.progress == "待分配") & (o.age_h > 24)) |
             ((lvl <= 2) & o.progress.isin(["待分配", "处理中"]) & (o.age_h > 72))]
    return dict(open=int(len(o)), by_progress=o.progress.value_counts().to_dict(),
                overdue=[dict(case_id=r.case_id, level=int(r.risk_level), progress=r.progress, subtype=r.subtype, age_h=int(r.age_h)) for _, r in over.head(5).iterrows()])


# ---------------------------------------------------------------- 三种简报
def excerpt(r, n=220):
    t = re.sub(r"\s+", " ", f"{r.get('title') or ''} {r.get('text') or ''}").strip()
    return t[:n]


def poster(r):
    return PO.kind(r.get("author"), r.get("account_type"), excerpt(r, 400))


def item_view(r, iid, names, n=220):
    """交给模型的原帖摘录：只给写作需要的字段（不给作者名，只给发帖方类别：品牌官方/分销商/达人/网友/媒体）。"""
    return dict(id=iid, brand=names.get(r.get("primary_brand"), r.get("primary_brand")) if iid.startswith("c") else SELF,
                platform=r.get("platform"), date=str(r.get("date") or "")[5:10], type=r.get("source_type"), ships=r.get("ships") or "", poster=poster(r),
                engagement=int(r.get("engagement") or 0), rating=None if pd.isna(r.get("rating")) else r.get("rating"),
                sentiment=r.get("sentiment"), promo=int((r.get("promo") or 0) == 1 or (r.get("brand_event") or 0) == 1), text=excerpt(r, n), url=r.get("url") or "")


def comp_candidates(it, names, per=5, cap=40):
    """竞品原帖候选：每个品牌按“官方号优先、营销/品牌事件其次、再按互动”取前几条，同文去重。"""
    out = []
    for b in COMP:
        g = it[(it.primary_brand == b) & (it.get("dup_of", pd.Series("", index=it.index)).fillna("") == "")] if len(it) else it
        if not len(g):
            continue
        g = g.assign(_o=g.get("account_type", pd.Series("", index=g.index)).fillna("").str.contains("官方").astype(int),
                     _p=((g.get("promo", 0).fillna(0) == 1) | (g.get("brand_event", 0).fillna(0) == 1)).astype(int), _k=g.text.fillna("").str[:40])
        g = g.sort_values(["_o", "_p", "engagement"], ascending=False).drop_duplicates("_k").head(per)
        out += [item_view(r, f"c{len(out) + i + 1}", names) for i, (_, r) in enumerate(g.iterrows())]
    return out[:cap]


def _likes(df):
    return pd.to_numeric(df.get("likes", pd.Series(0, index=df.index)), errors="coerce").fillna(0)


def self_candidates(cen, names, k=12, it=None):
    """世纪原帖候选（带正文与帖子下的评论）：2026-12-18 业主要分析“说了什么、说明什么”，只给标题写不出来，评论区的提问和吐槽是重点。"""
    if not len(cen):
        return []
    g = cen[cen.source_type == "内容"].sort_values("engagement", ascending=False).head(k)
    com = it[it.source_type == "评论区"] if it is not None and len(it) and "parent_id" in it else None
    out = []
    for i, (_, r) in enumerate(g.iterrows()):
        v = item_view(r, f"s{i + 1}", names, 360)
        if com is not None:
            cm = com[com.parent_id == r.item_id]
            v["评论区"] = [excerpt(x, 80) for _, x in cm.assign(_l=_likes(cm)).sort_values("_l", ascending=False).head(4).iterrows()]
        out.append(v)
    return out


def self_comments(cen, self_items, k=8):
    """不挂在候选原帖下的世纪相关评论（按点赞），只作分析材料，不作来源。"""
    c = cen[cen.source_type == "评论区"] if len(cen) else cen
    if not len(c):
        return []
    shown = {t for x in self_items for t in x.get("评论区", [])}
    c = c.assign(_l=_likes(c)).sort_values("_l", ascending=False)
    return [dict(platform=r["platform"], likes=int(r["_l"]), text=t) for _, r in c.iterrows() if (t := excerpt(r, 100)) not in shown][:k]


def poster_mix(cen):
    """世纪相关内容的发帖方构成（与口径行的总条数一致）：分销商推广不算口碑，业务要知道声量里有多少是渠道在发。"""
    g = cen
    if not len(g):
        return {}
    v = g.apply(lambda r: poster(r.to_dict()), axis=1).value_counts()
    return {k: int(v[k]) for k in PO.KINDS if v.get(k)}


def risk_candidates(cen, names, k=3):
    return [dict(item_view(dict(r, primary_brand=SELF), f"r{i + 1}", names, 300), level=r["level"], subtype=r["subtype"], needs_review=r["needs_review"])
            for i, r in enumerate(risk_list(cen, k))]


def baseline_change(c, it_all_self_n, asof, days_in_window):
    """较前 7 日日均的变化（%）。系统采集满 8 天前不算，避免拿不完整的历史做对比。"""
    first = first_collect_date(c)
    if not first or first > (pd.Timestamp(asof) - pd.Timedelta(days=8)).date().isoformat():
        return None
    s = ro(sentinel_db())
    d0, d1 = (pd.Timestamp(asof) - pd.Timedelta(days=7 + days_in_window)).date().isoformat(), (pd.Timestamp(asof) - pd.Timedelta(days=days_in_window)).date().isoformat()
    prev = q(s, "select brands from items where date between ? and ?", (d0, d1))
    n7 = int(prev.brands.fillna("").str.split("|").map(lambda l: SELF in l).sum()) if len(prev) else 0
    if not n7:
        return None
    return round((it_all_self_n / days_in_window - n7 / 7) / (n7 / 7) * 100)


def platform_mix(df, k=3):
    v = df[~df.platform.isin(OTA)].platform.value_counts().head(k).index.tolist() if len(df) else []
    o = [p for p in OTA if len(df) and (df.platform == p).any()]
    return v, o


def ota_today(it):
    rows = []
    ota = it[it.platform.isin(OTA)] if len(it) else it
    for pf, g in (ota.groupby("platform") if len(ota) else []):
        st = pd.to_numeric(g.get("rating_star"), errors="coerce")
        sc = g[brand_mask(g, SELF)]
        ss = pd.to_numeric(sc.get("rating_star"), errors="coerce")
        rows.append(dict(platform=pf, n=int(len(g)), self=int(len(sc)), self_avg=round(float(ss.mean()), 2) if ss.notna().any() else None,
                         self_low=int((ss < 3.5).sum()), low=int((st < 3.5).sum())))
    return sorted(rows, key=lambda r: -r["n"])


def morning(asof):
    A = pd.Timestamp(asof); since = (A - pd.Timedelta(days=1)).date().isoformat()
    L = load(since, asof); it, names = L["it"], display_names()
    cen = it[brand_mask(it, SELF)] if len(it) else it
    soc, ota = platform_mix(cen)
    F = dict(kind="morning", asof=asof, window=[since, asof], self=sent_counts(cen), change7=baseline_change(L["c"], len(cen), asof, 2),
             platforms=soc, ota_platforms=ota, risks=risk_candidates(cen, names, 3), comp_items=comp_candidates(it, names),
             self_items=(si := self_candidates(cen, names, it=it)), self_comments=self_comments(cen, si), self_mix=poster_mix(cen),
             competitors=[{k: v for k, v in c.items() if k != "highlights"} for c in comp_summary(it, names)],
             hotlist=hotlist(L["c"], since), gaps=gaps(asof, L["fresh"], L["c"]))
    return F


def daily(asof):
    L = load(asof, asof); it, names = L["it"], display_names()
    cen = it[brand_mask(it, SELF)] if len(it) else it
    soc, ota = platform_mix(cen)
    F = dict(kind="daily", asof=asof, window=[asof, asof], self=sent_counts(cen), platforms=soc, ota_platforms=ota,
             risks=risk_candidates(cen, names, 3), comp_items=comp_candidates(it, names, per=4), self_items=(si := self_candidates(cen, names, it=it)), self_comments=self_comments(cen, si), self_mix=poster_mix(cen),
             competitors=[{k: v for k, v in c.items() if k != "highlights"} for c in comp_summary(it, names)],
             ota=ota_today(it), index=index_moves(L["c"], asof), hotlist=hotlist(L["c"], asof), gaps=gaps(asof, L["fresh"], L["c"]))
    return F


def first_collect_date(c):
    """本系统开始采集的日期（采集台账最早一次运行）。早于它的周期只有搜索顺带回溯到的少量内容，不能做环比。"""
    if not has(c, "runs"):
        return None
    r = q(c, "select min(started_at) d from runs")
    return str(r.d.iloc[0])[:10] if len(r) and r.d.iloc[0] else None


def weekly(asof):
    A = pd.Timestamp(asof); w0, p0, p1 = (A - pd.Timedelta(days=6)), (A - pd.Timedelta(days=13)), (A - pd.Timedelta(days=7))
    L = load(p0.date().isoformat(), asof); it, names = L["it"], display_names()
    since = first_collect_date(L["c"])
    prev_ok = not since or since <= p0.date().isoformat()
    wk = it[it.date >= w0.date().isoformat()] if len(it) else it
    pw = it[it.date <= p1.date().isoformat()] if len(it) else it
    cw, cp = (wk[brand_mask(wk, SELF)], pw[brand_mask(pw, SELF)]) if len(it) else (it, it)
    ev = L["ev"]
    hot_ev = ev[(ev.brand == SELF) & (pd.to_numeric(ev.risk_level, errors="coerce") <= 2) & (ev.last_date >= w0.date().isoformat())] if len(ev) else ev
    comp = []
    for b in [SELF] + COMP:
        g = wk[brand_mask(wk, b)] if len(wk) else wk
        star = pd.to_numeric(g.get("rating_star"), errors="coerce").dropna() if len(g) else pd.Series(dtype=float)
        comp.append(dict(brand=b, name=names.get(b, b), **sent_counts(g), neg_rate=round(float((g.sentiment == "负面").mean() * 100), 1) if len(g) else None,
                         ota_star=round(float(star.mean()), 2) if len(star) >= 5 else None, ota_star_n=int(len(star))))
    cats = cw[cw.category.fillna("") != ""].category.value_counts().to_dict() if len(cw) else {}
    subs = cw[cw.subtype.fillna("") != ""].subtype.value_counts().head(5).to_dict() if len(cw) else {}
    F = dict(kind="weekly", asof=asof, window=[w0.date().isoformat(), asof], prev=[p0.date().isoformat(), p1.date().isoformat()],
             self=sent_counts(cw), self_prev=sent_counts(cp) if prev_ok else None, collect_since=since, categories=cats, subtypes=subs,
             events=[dict(level=int(r.risk_level), subtype=r.subtype, ship=r.ship or "", platforms=r.platforms, n=int(r.n_items), last_date=r.last_date)
                     for _, r in hot_ev.sort_values(["risk_level", "last_date"], ascending=[True, False]).head(8).iterrows()],
             competitors=sorted(comp, key=lambda r: -r["n"]), cases=cases_status(L["cs"], dt.datetime.now()),
             index=index_moves(L["c"], asof), gaps=gaps(asof, L["fresh"], L["c"]))
    return F


# ---------------------------------------------------------------- markdown
def _gap_md(F):
    if not F["gaps"]:
        return '<font color="comment">数据完整性：各渠道本期均已采集</font>'
    return '<font color="warning">本期未采到：</font>' + "；".join(f"{g['channel']}（{g['reason']}）" for g in F["gaps"]) + '<font color="comment">——这些渠道的“无负面/无新增”不能当作确无问题</font>'


def _risk_md(rs):
    out = []
    for i, r in enumerate(rs, 1):
        tag = f"{LV.get(r['level'], '')}" + ("·待复核" if r.get("needs_review") else "")
        out.append(f"{i}. {link(r)} " + " ".join(x for x in (r['ships'], r['subtype']) if x) + f"{('｜' + tag) if tag else ''}：{snip(r)}")
    return out


def _index_md(F):
    out = []
    for x in F.get("index") or []:
        if x["brand"] not in (SELF, "行业"):
            continue
        lab = f"{x['platform']}{x.get('metric_name') or ''}{'（第三方）' if x['third_party'] else ''}·{x['keyword']}"
        chg = f"，较前7日均值{x['change_pct']:+.0f}%" if x["change_pct"] is not None else ""
        out.append(f"{lab} {x['date'][5:]}：{x['value']:g}{chg}")
    return out


LVTAG = {1: '<font color="warning">【高】</font>', 2: '<font color="warning">【中】</font>', 3: "【低】"}


def md_link(label, url):
    u = short_url(str(url or ""))
    return f"[{label}]({u})" if u.startswith("http") else ""


def caliber(F, window_word):
    """口径一句：时间窗、平台、总量、情感分布（有满 7 天历史时加较前 7 日日均变化）。"""
    s = F["self"]; plats = "、".join(F.get("platforms") or [])
    src = (f"社交媒体（{plats}等）" if plats else "社交媒体") + (f"与{'、'.join(F['ota_platforms'])}点评" if F.get("ota_platforms") else "")
    neg = f'<font color="warning">负面 {s["neg"]}</font>' if s["neg"] else "负面 0"
    chg = F.get("change7")
    return (f"> {window_word}，{src}中世纪相关内容 **{s['n']}** 条：正面 {s['pos']}｜中性 {s['neu']}｜{neg}"
            + (f"；较前 7 日日均 {chg:+d}%" if isinstance(chg, (int, float)) else ""))


def risk_lines(F, W):
    byid = {r["id"]: r for r in F["risks"]}
    out = []
    for i, r in enumerate(W["重点舆情"], 1):
        x = byid[r["id"]]
        body = "。".join(v.rstrip("。") for v in (r["事件"], ("传播：" + r["传播"]) if r["传播"] else "", ("研判：" + r["研判"]) if r["研判"] else "") if v)
        out.append(f"{i}. {LVTAG.get(x['level'], '')}{x['platform']}｜{body}。{md_link('原帖', x['url'])}")
    if out:
        return out
    for i, x in enumerate(F["risks"], 1):     # 模型不可用：模板写法
        what = " ".join(v for v in (x["ships"], x["subtype"]) if v)
        out.append(f"{i}. {LVTAG.get(x['level'], '')}{x['platform']}｜{what}：{x['text'][:60]}… {md_link('原帖', x['url'])}")
    return out


def comp_lines(F, W):
    byid = {c["id"]: c for c in F["comp_items"]}
    out = []
    for c in W["竞品动态"]:
        xs = [byid[i] for i in c["来源"]]
        tail = f"（{xs[0]['platform']} {xs[0]['date']}）" if len(xs) == 1 else f"（{'、'.join(dict.fromkeys(x['platform'] for x in xs))}，共 {len(xs)} 条）"
        out.append(f"- **{c['品牌']}**：{c['动态']}{tail}。" + md_link("来源", next((x["url"] for x in xs if x.get("url")), "")))
    if out:
        return out
    seen = set()
    for c in F["comp_items"]:                 # 模型不可用：只列营销/品牌事件类原帖，每个品牌一条
        if c["promo"] and c["brand"] not in seen:
            seen.add(c["brand"])
            who = "" if c.get("poster") == "品牌官方" else f"{c.get('poster') or '网友'}发布："
            out.append(f"- **{c['brand']}**：{who}{c['text'][:40]}（{c['platform']} {c['date']}）{md_link('来源', c['url'])}")
    return out[:5]


def self_lines(F, W, fallback=3):
    """世纪动态：每条句末附平台与互动；一条合写了几条原帖时附“共 N 条”。"""
    byid = {x["id"]: x for x in F["self_items"]}
    def tail(d, src):
        xs = [byid[i] for i in src]
        if len(xs) > 1:
            plats = "、".join(dict.fromkeys(x["platform"] for x in xs))
            return f"（{plats}，共 {len(xs)} 条）"
        x = xs[0]       # 句中已写了互动数时，句末只附平台
        said = re.search(rf"互动(?:量|数)?\s*{x['engagement']}(?!\d)", d.replace(",", ""))
        return f"（{x['platform']}）" if said or not x["engagement"] else f"（{x['platform']}，互动 {x['engagement']:,}）"
    url = lambda src: next((byid[i]["url"] for i in src if byid[i].get("url")), "")      # 合写时链到第一条有网址的原帖（视频号没有网址）
    out = [f"- {d['动态']}{tail(d['动态'], d['来源'])}。{md_link('原帖', url(d['来源']))}" for d in W["世纪动态"]]
    if not out:         # 模型不可用：列互动最高的几条
        out = [f"- {x['platform']}：{x['text'][:40]}…（互动 {x['engagement']:,}）{md_link('原帖', x['url'])}" for x in F["self_items"][:fallback]]
    return out


def render_morning(F, W):
    s = F["self"]
    L = [f"## 世纪游轮舆情晨报｜{cn_date(F['asof'])}", caliber(F, f"{int(F['window'][0][5:7])}月{int(F['window'][0][8:])}日以来")]
    pts = W["要点"] or [f"世纪昨日以来相关内容 {s['n']} 条，负面 {s['neg']} 条" + ("，详见重点舆情" if F["risks"] else "，口碑平稳") + "。"]
    L += ["", "**今日要点**"] + [f"{i}. {t}" for i, t in enumerate(pts, 1)]
    rl = risk_lines(F, W)
    if rl:
        L += ["", "**重点舆情**"] + rl
    sl = self_lines(F, W, fallback=0)
    if sl:
        L += ["", "**世纪动态**"] + sl
    cl = comp_lines(F, W)
    if cl:
        L += ["", "**竞品动态**"] + cl
    if F.get("hotlist"):
        L += ["", "**热榜**"] + [f"- {h['platform']}{h['board'] or ''} 第 {int(h['rank'])} 位：{h['word']}" for h in F["hotlist"][:3]]
    if W["AI解读"]:
        L += ["", f"**AI 解读**：{W['AI解读']}"]
    return "\n".join(L)


def render_daily(F, W):
    s = F["self"]
    L = [f"## 世纪游轮每日动态｜{cn_date(F['asof'])}", caliber(F, "今日") + f"，互动 {s['eng']:,}"]
    sl = self_lines(F, W)
    if sl:
        L += ["", "**世纪动态**"] + sl
    rl = risk_lines(F, W)
    if rl:
        L += ["", "**负面与风险**"] + rl
    cl = comp_lines(F, W)
    if cl:
        L += ["", "**竞品动态**"] + cl
    if F.get("ota"):
        L += ["", "**交易平台新评价**"] + [f"- {o['platform']} {o['n']} 条" + (f"，其中世纪 {o['self']} 条" + (f"、均分 {o['self_avg']}" if o["self_avg"] else "")
                                                                          + (f"、低于 3.5 分 {o['self_low']} 条" if o["self_low"] else "") if o["self"] else "（均为竞品）") for o in F["ota"]]
    im = _index_md(F)
    if im:
        L += ["", "**搜索热度**（抖音为第三方数据；各指标分开看，不相加）"] + [f"- {x}" for x in im]
    if F.get("hotlist"):
        L += ["", "**热榜**"] + [f"- {h['platform']}{h['board'] or ''} 第 {int(h['rank'])} 位：{h['word']}" for h in F["hotlist"][:3]]
    if W["AI解读"]:
        L += ["", f"**AI 解读**：{W['AI解读']}"]
    return "\n".join(L)


def render(F, ai_text=""):
    k = F["kind"]; s = F["self"]
    if k == "morning":
        L = [f"## 世纪游轮舆情晨报｜{cn_date(F['asof'])}",
             f"> 昨日以来世纪相关 **{s['n']}** 条：正面 {s['pos']}｜中性 {s['neu']}｜<font color=\"warning\">负面 {s['neg']}</font>",
             f"> 一级/二级事件：{sum(e['level'] == 1 for e in F['events'])} / {sum(e['level'] == 2 for e in F['events'])}｜待人工复核 {F['review']} 条",
             f"> 未归档工单 {F['cases']['open']} 件" + (f"，其中超期 <font color=\"warning\">{len(F['cases']['overdue'])}</font> 件" if F['cases']['overdue'] else "")]
        if F["events"]:
            L += ["", "**风险事件**"] + [f"- {LV[e['level']]}｜{e['subtype']}{('｜' + e['ship']) if e['ship'] else ''}｜{e['platforms'].replace('|', '、')} {e['n']} 条（最近 {e['last_date'][5:]}）" for e in F["events"]]
        if F["risks"]:
            L += ["", "**需要关注的内容**"] + _risk_md(F["risks"])
        if F["watch"]:
            L += ["", "**专项盯防命中**"] + [f"- {w['watch_id']}｜{LV.get(w['level'], '')}｜{w['platform']} {w['date'][5:]}：{w['basis'][:50]}" for w in F["watch"]]
        if F["cases"]["overdue"]:
            L += ["", "**超期工单**"] + [f"- {c['case_id']}｜{LV.get(c['level'], '')}｜{c['progress']}｜{c['subtype']}｜已 {c['age_h']} 小时" for c in F["cases"]["overdue"]]
        if F["competitors"]:
            L += ["", "**竞品要点**"] + [f"- {c['name']}：{c['n']} 条（负面 {c['neg']}）" + (f"｜{link(c['highlights'][0])} {snip(c['highlights'][0], 30)}" if c["highlights"] else "") for c in F["competitors"]]
    elif k == "daily":
        L = [f"## 每日动态｜{cn_date(F['asof'])}",
             f"> 世纪今日 **{s['n']}** 条，互动 {s['eng']:,}；负面 {s['neg']} 条"]
        if F["self_top"]:
            L += ["", "**世纪热门内容**"] + [f"- {link(r)} {snip(r, 40)}（互动 {r['engagement']:,}）" for r in F["self_top"]]
        if F["risks"]:
            L += ["", "**世纪负面/风险**"] + _risk_md(F["risks"])
        if F["competitors"]:
            L += ["", "**竞品声量（今日）**"] + [f"{i}. {c['name']}：{c['n']} 条，互动 {c['eng']:,}，负面 {c['neg']}" + (f"｜{link(c['highlights'][0])} {snip(c['highlights'][0], 28)}" if c["highlights"] else "")
                                            for i, c in enumerate(F["competitors"][:6], 1)]
        if F["moves"]:
            L += ["", "**竞品营销动作**"] + [f"- {m['brand']}｜{link(m)} {snip(m, 36)}（互动 {m['engagement']:,}）" for m in F["moves"]]
        if F["ota"]:
            L += ["", "**交易平台新评价**", "；".join(f"{o['platform']} {o['n']} 条（世纪 {o['self']}，负面 {o['neg']}）" for o in F["ota"])]
        im = _index_md(F)
        if im:
            L += ["", "**搜索指数**（各平台、各指标分开看，不相加）"] + [f"- {x}" for x in im]
    else:
        p = F["self_prev"]
        chg = (lambda a, b: f"{(a - b) / b * 100:+.0f}%" if b else "—")
        L = [f"## 世纪游轮舆情与竞品周报｜{F['window'][0][5:]} 至 {F['window'][1][5:]}",
             f"> 世纪相关 **{s['n']}** 条" + (f"（上周 {p['n']}，{chg(s['n'], p['n'])}）" if p else "") + f"，互动 {s['eng']:,}",
             f"> 正面 {s['pos']}｜中性 {s['neu']}｜<font color=\"warning\">负面 {s['neg']}</font>" + (f"（上周负面 {p['neg']}）" if p else ""),
             f"> 一级/二级事件：{sum(e['level'] == 1 for e in F['events'])} / {sum(e['level'] == 2 for e in F['events'])}｜未归档工单 {F['cases']['open']} 件"]
        if not p:
            L.append(f"> <font color=\"comment\">系统 {F['collect_since'][5:]} 开始采集，上周数据不完整，本期不做环比</font>")
        if F["subtypes"]:
            L += ["", "**主要问题**：" + "、".join(f"{k_}{v}条" for k_, v in F["subtypes"].items())]
        if F["events"]:
            L += ["", "**本周风险事件**"] + [f"- {LV[e['level']]}｜{e['subtype']}{('｜' + e['ship']) if e['ship'] else ''}｜{e['platforms'].replace('|', '、')} {e['n']} 条" for e in F["events"]]
        L += ["", "**竞品对比（本周）**"] + [f"- {c['name']}：{c['n']} 条，互动 {c['eng']:,}，负面率 {c['neg_rate'] if c['neg_rate'] is not None else '—'}%"
                                          + (f"，交易平台星级 {c['ota_star']}（{c['ota_star_n']} 条）" if c["ota_star"] is not None else "") for c in F["competitors"] if c["n"]]
        im = _index_md(F)
        if im:
            L += ["", "**搜索指数**"] + [f"- {x}" for x in im]
    if F.get("hotlist"):
        L += ["", "**热榜命中**"] + [f"- {h['platform']}{h['board'] or ''} 第{int(h['rank'])}位：{h['word']}（{h['matched_brand']}）" for h in F["hotlist"][:5]]
    if ai_text:
        L += ["", f"**AI 解读**（DeepSeek，仅供参考）：{ai_text}"]
    L += ["", _gap_md(F), '<font color="comment">内部资料，勿外传｜系统初判，需业务核实</font>']
    return "\n".join(L)


# ---------------------------------------------------------------- AI 解读（数字校验）
def deepseek_key():
    if os.environ.get("DEEPSEEK_API_KEY"):
        return os.environ["DEEPSEEK_API_KEY"]
    for p in (os.environ.get("CRUISE_DEEPSEEK_ENV", ""), "/srv/cruise-monitor/assistant.env", os.path.expanduser("~/.config/dsh/deepseek.env")):
        if p and os.path.exists(p):
            for ln in open(p, encoding="utf-8"):
                if ln.strip().startswith("DEEPSEEK_API_KEY="):
                    return ln.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def numbers_ok(text, facts_json):
    """解读里的每个数字都必须在事实 JSON 里出现过（允许 1 位小数/百分比的写法差异）。"""
    pool = set(re.findall(r"\d+(?:\.\d+)?", facts_json))
    for n in re.findall(r"\d+(?:\.\d+)?", text):
        if n not in pool and n.rstrip("0").rstrip(".") not in pool:
            return False
    return True


def comparisons(F):
    """世纪与各竞品的多少/高低结论（由程序算好）。2026-12-16 实跑：模型把“世纪互动 306”写成“低于重轮的 150”。"""
    s = F["self"]; out = []
    word = lambda a, b, more, less: "持平" if a == b else (more if a > b else less)
    for c in F.get("competitors") or []:
        if c.get("brand") == SELF or not c.get("n"):
            continue
        out.append({"竞品": c.get("name") or c.get("brand"), "声量": "世纪" + word(s["n"], c["n"], "更多", "更少"),
                    "互动": "世纪" + word(s["eng"], c.get("eng", 0), "更高", "更低")})
    return out


AI_SYSTEM = ("你是游轮品牌的舆情分析师，读者是市场、销售、客服等业务人员。根据给定的事实写 2–3 句中文解读，总共不超过 150 字："
             "指出最值得业务留意的变化，只做研判，不写建议、措施或责任部门。规则：只能使用事实里出现过的数字；世纪与竞品比多少、比高低，只能按“对比结论”给出的方向写（用自然的话说，不加引号，不出现“对比结论”字样），不要自己比较数字；"
             "不要编造数字、链接或原文；不要提字段、JSON、数据结构、空值等技术词；数据有缺口时用一句话提醒；不要用标题和列表。")


def ai_commentary(F, timeout=40):
    key = deepseek_key()
    if not key:
        return ""
    slim = {k: v for k, v in F.items() if k not in ("risks", "self_top", "moves")}
    slim["对比结论"] = comparisons(F)
    if slim.get("index"):   # 指数变化是“较前 7 日均值”，不是较前一日（模型曾写成“较前日下滑”）
        slim["index"] = [{"平台": x["platform"], "指标": x.get("metric_name"), "关键词": x["keyword"], "日期": x["date"], "数值": x["value"],
                          "前7日均值": x["avg7"], "较前7日均值变化%": x["change_pct"]} for x in slim["index"]]
    fj = json.dumps(slim, ensure_ascii=False, default=str)
    import requests
    try:
        r = requests.post(os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com") + "/chat/completions", timeout=timeout,
                          headers={"Authorization": f"Bearer {key}"},
                          json={"model": os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"), "temperature": 0.2, "max_tokens": 300,
                                "messages": [{"role": "system", "content": AI_SYSTEM},
                                             {"role": "user", "content": fj[:12000]}]}).json()
        text = r["choices"][0]["message"]["content"].strip().replace("\n", " ")
    except Exception:
        return ""
    return text if numbers_ok(text, fj) else ""


# ---------------------------------------------------------------- 入口
EMPTY_W = {"要点": [], "重点舆情": [], "竞品动态": [], "世纪动态": [], "AI解读": ""}


def build(kind, asof, ai=False):
    F = {"morning": morning, "daily": daily, "weekly": weekly}[kind](asof)
    if kind == "weekly":
        txt = ai_commentary(F) if ai else ""
        return dict(md=render(F, txt), facts=F, ai=bool(txt))
    import brief_writer as BW
    W = BW.compose({k: v for k, v in F.items() if k not in ("risks", "comp_items", "self_items", "gaps")}, F["risks"], F["comp_items"], F["self_items"],
                   comparisons(F), {display_names().get(b, b) for b in COMP}) if ai else dict(EMPTY_W)
    md = render_morning(F, W) if kind == "morning" else render_daily(F, W)
    return dict(md=md, facts=F, writer=W, ai=any(W.values()))


def gap_notice(kind, asof, F):
    """数据缺口发运维群，不进业务简报（2026-12-16 业主要求业务版不写内部表述）。"""
    if not F.get("gaps"):
        return ""
    return f"【数据缺口】{ {'morning': '晨报', 'daily': '每日动态', 'weekly': '周报'}[kind]} {asof[5:]}：" + "；".join(f"{g['channel']}（{g['reason']}）" for g in F["gaps"])


def weekly_report(asof, ai=True):
    """周报（2026-12-16 起）：sentinel/weekly/build.py 生成 Word 与企业微信摘要，结构对齐 2026-10 定稿周报。"""
    sys.path.insert(0, os.path.join(S, "weekly"))
    import build as WB
    return WB.build(asof, ai)


def _engine_report(a, asof):
    """分析引擎的使用情况：每一步都应由 dsh 完成；退回直连或失败时发运维群。"""
    import brief_writer as BW
    e = BW.ENGINE
    print(f"[分析引擎] dsh 完成 {e['dsh']} 次，退回直连 {e['direct']} 次，失败 {e['failed']} 次" + (f"；最后错误：{e['last_error']}" if e["last_error"] else ""), file=sys.stderr)
    if a.send and (e["direct"] or e["failed"]):
        import push
        push.send_text(f"【分析引擎】{a.kind} {asof}：dsh 完成 {e['dsh']} 次，退回直接调用 DeepSeek {e['direct']} 次，失败 {e['failed']} 次。{e['last_error']}", "ops")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["morning", "daily", "weekly"])
    ap.add_argument("--asof", default=None, help="默认：晨报/动态=今天，周报=最近的周日")
    ap.add_argument("--format", choices=["md", "json"], default="md")
    ap.add_argument("--send", action="store_true"); ap.add_argument("--group", default="business")
    ap.add_argument("--ai", action="store_true", help="追加 DeepSeek 解读（数字不在数据里会被丢弃）")
    a = ap.parse_args(argv)
    today = dt.date.today()
    asof = a.asof or (today - dt.timedelta(days=(today.weekday() + 1) % 7 or 7)).isoformat() if a.kind == "weekly" and not a.asof else (a.asof or today.isoformat())
    if a.kind == "weekly":
        r = weekly_report(asof, a.ai)
        _engine_report(a, asof)
        print(r["md"])
        print(r["docx"], file=sys.stderr)
        if r.get("gaps"):
            print("数据缺口（只发运维群）：" + r["gaps"], file=sys.stderr)
        if a.send:
            import push
            res = push.send_markdown(r["md"], a.group, "weekly") + push.send_file(r["docx"], a.group)
            print("push:", res, file=sys.stderr)
            if r.get("gaps"):                      # 数据缺口只发运维群，不进业务周报（2026-12-17 业主：接口故障不要写进报告）
                push.send_text(f"【数据缺口】周报 {asof[5:]}：" + r["gaps"], "ops")
            if any(x[0] == "failed" for x in res):
                sys.exit(3)
        return
    out = build(a.kind, asof, a.ai)
    _engine_report(a, asof)
    if a.format == "json":
        print(json.dumps(dict(md=out["md"], facts=out["facts"], ai=out["ai"]), ensure_ascii=False, default=str))
    else:
        print(out["md"])
    if a.send:
        import push
        res = push.send_markdown(out["md"], a.group, a.kind)
        note = gap_notice(a.kind, asof, out["facts"])
        if note:
            push.send_text(note, "ops")
        print("push:", res, file=sys.stderr)
        if any(r[0] == "failed" for r in res):
            sys.exit(3)


if __name__ == "__main__":
    main()
