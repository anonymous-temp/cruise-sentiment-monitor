#!/usr/bin/env python3
"""监控看板数据、周报指标（三.1–三.3）、竞品对比（二.2）、品牌力与节点评估（四）。
输出: data/dashboard.json, data/brandpower_*.csv, data/campaign_eval.csv
用法: python3 sentinel/analytics.py --asof 2026-11-26
"""
import os, re, json, sqlite3, argparse, datetime as dt
import pandas as pd, numpy as np, yaml
S = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(S); DATA = os.path.join(S, "data")
import sys; sys.path.insert(0, S)
import engine as E
CAMP = yaml.safe_load(open(os.path.join(S, "config", "campaigns.yaml")))["campaigns"]
ORDER = ["世纪", "长江探索", "长江行", "长航", "重轮", "美维", "黄金", "华夏", "楚天", "星际", "总统"]
SUGGEST = {"餐饮品质": "复核餐标与菜品轮换、酒水品质，公开各船餐饮标准", "客房设施": "排查空调/隔音/渗水等设施问题，形成船舶维保清单",
    "卫生环境": "加强客房与公区保洁抽检", "服务体验": "提升网络信号、医务与贵宾服务一致性", "岸上游览": "优化岸上景点讲解与购物停留时长，提前告知二选一景点体力要求",
    "行程安排与节奏": "在行前通知中说明每日节奏与早起安排，上水/下水差异写清楚", "船上活动": "丰富船上活动并明确收费项目",
    "中转安排": "枯水期改登船港时提前告知并优化接驳大巴", "低水位影响": "建立水位/升船机检修提前告知机制", "景点取消": "景点或自费项目取消时主动通知并说明替代方案",
    "登离船异常": "优化登离船排队与行李流程", "价格差异": "统一渠道价格口径，清楚列示自费/升级项目与儿童、外籍价格规则", "退改签": "明确各渠道退改规则并在下单页显著提示",
    "房型降级": "严控超售与房型调整，调整须事前告知并补偿", "工作人员服务态度": "针对点名岗位开展服务复训", "投诉处理不及时": "建立渠道投诉24小时响应机制，与OTA客服打通",
    "实际体验与宣传不符": "核对宣传物料与实际配置一致性", "综合体验差": "逐条回访差评用户，定位具体环节"}

def load():
    c = sqlite3.connect(E.DB)
    it = pd.read_sql("select * from items", c); ev = pd.read_sql("select * from events", c)
    cs = pd.read_sql("select * from cases", c) if c.execute("select name from sqlite_master where name='cases'").fetchone() else pd.DataFrame()
    al = pd.read_sql("select * from alerts", c) if c.execute("select name from sqlite_master where name='alerts'").fetchone() else pd.DataFrame()
    c.close(); it["d"] = pd.to_datetime(it["date"], errors="coerce"); return it, ev, cs, al

def senti_counts(df):
    v = df.sentiment.value_counts(); n = int(v.sum())
    return {k: int(v.get(k, 0)) for k in ("正面", "中性", "负面")} | {"合计": n, "负面占比": round(v.get("负面", 0) / n * 100, 1) if n else 0, "正面占比": round(v.get("正面", 0) / n * 100, 1) if n else 0}

def brand_rows(it, b):
    return it[it.brands.fillna("").astype(str).str.split("|").map(lambda l: b in l).astype(bool)]   # 空表时 map 结果是 object 型，需转 bool 才是行筛选

def llm_metrics():
    p = os.path.join(ROOT, "monitor", "llm_answers.csv")
    if not os.path.exists(p): return {}
    a = pd.read_csv(p); a = a[a.answer.notna()]
    out = {}
    for b in ORDER:
        hits = a.answer.map(lambda t: b in E.detect_brands(t)[0])
        first = a.answer.map(lambda t: _first_brand(t) == b)
        out[b] = dict(提及率=round(hits.mean() * 100, 1), 首推率=round(first.mean() * 100, 1), 样本=len(a))
    return out
def _first_brand(t):
    pos = {b: m.start() for b, rx in E.BRAND_RX.items() if (m := rx.search(t or ""))}
    return min(pos, key=pos.get) if pos else ""

def campaign_eval(it, asof=None):
    """传播节点评估：基线取活动前28天（整4周，避免星期结构偏差）；基线为0或缺失时不计算变化率；可用天数按 asof 截断。"""
    today = pd.Timestamp(asof) if asof else pd.Timestamp(dt.date.today())
    rows = []
    for c in CAMP:
        st, en = pd.Timestamp(c["start"]), pd.Timestamp(c["end"])
        wins = {"基线(前28天)": (st - pd.Timedelta(days=28), st - pd.Timedelta(days=1)), "宣发期": (st, en),
                "宣发后7天": (en + pd.Timedelta(days=1), en + pd.Timedelta(days=7)), "宣发后30天": (en + pd.Timedelta(days=1), en + pd.Timedelta(days=30))}
        for b in ["世纪", "美维", "黄金", "长江行"]:
            br = brand_rows(it, b); base = None
            for w, (a0, a1) in wins.items():
                g = br[(br.d >= a0) & (br.d <= a1)]; days = (a1 - a0).days + 1
                avail = min(days, max(0, (today - a0).days + 1))
                if avail <= 0: continue
                content = g[g.source_type == "内容"]
                m = dict(日均提及=round(len(g) / avail, 2), 日均内容=round(len(content) / avail, 2), 日均互动=round(content.engagement.sum() / avail, 1),
                         正面占比=round((g.sentiment == "正面").mean() * 100, 1) if len(g) else np.nan, 负面占比=round((g.sentiment == "负面").mean() * 100, 1) if len(g) else np.nan,
                         用户自发占比=round((content.account_type == "普通用户").mean() * 100, 1) if len(content) else np.nan)
                r = dict(节点=c["name"], 节点ID=c["id"], 品牌=b, 窗口=w, 起=str(a0.date()), 止=str(a1.date()), 有效天数=avail, **m)
                if w.startswith("基线"): base = m
                elif base:
                    for k in ("日均提及", "日均内容", "日均互动"):
                        r[k + "变化率%"] = round((m[k] - base[k]) / base[k] * 100, 1) if base[k] else None
                    for k in ("正面占比", "负面占比"):
                        r[k + "变化pp"] = round(m[k] - base[k], 1) if m[k] == m[k] and base[k] == base[k] else None
                rows.append(r)
    df = pd.DataFrame(rows); df.to_csv(os.path.join(DATA, "campaign_eval.csv"), index=False, encoding="utf-8-sig"); return df

# 推荐倾向（2026-12-15）：先识别反对表达（不推荐/不值/别去…），去掉这些短语后再看推荐表达，避免“不推荐”同时计入两边
REC_RX = re.compile(r"推荐|值得|还会再|下次还|会再来|安利|首选|必选|闭眼入")
NOTREC_RX = re.compile(r"不(?:太|怎么|是很|建议)?推荐|不值得?|别去|避雷|千万别|不建议|劝退|踩雷|再也不(?:会|来|坐|选|去)|慎选|慎重选择|不要(?:订|选|坐|去)")
MIN_REC_N = 10      # 有效样本不足时不给推荐倾向
def rec_stance(t):
    t = str(t or ""); neg = bool(NOTREC_RX.search(t)); pos = bool(REC_RX.search(NOTREC_RX.sub("", t)))
    return "混合" if pos and neg else ("反对" if neg else ("推荐" if pos else ""))

def brandpower(it, llm):
    it = it[it.d.notna() & (it.d >= "2025-01-01")].copy(); it["月"] = it.d.dt.to_period("M").astype(str); it["季"] = it.d.dt.to_period("Q").astype(str); it["年"] = it.d.dt.year.astype(str)
    out = {}
    for per in ("月", "季", "年"):
        rows = []
        for b in ORDER:
            br = brand_rows(it, b)
            for k, g in br.groupby(per):
                content = g[g.source_type == "内容"]
                st = g.text.map(rec_stance); rec, notrec, mix = int((st == "推荐").sum()), int((st == "反对").sum()), int((st == "混合").sum()); valid = rec + notrec + mix
                rows.append(dict(周期=k, 品牌=b, 提及量=len(g), 内容发布量=len(content), 互动量=float(content.engagement.sum()),
                    推荐条数=rec, 反对条数=notrec, 混合或不确定=mix, 推荐表态有效样本=valid,
                    用户自发量=int((content.account_type == "普通用户").sum()), 官方=int((content.account_type == "官方").sum()), 达人=int((content.account_type == "达人").sum()), 媒体=int((content.account_type == "媒体").sum()),
                    正面占比=round((g.sentiment == "正面").mean() * 100, 1), 负面占比=round((g.sentiment == "负面").mean() * 100, 1),
                    推荐倾向=round((rec - notrec) / valid * 100, 1) if valid >= MIN_REC_N else None,
                    推荐倾向说明="" if valid >= MIN_REC_N else f"样本不足（有效{valid}条<{MIN_REC_N}）", 搜索指数=None))
        df = pd.DataFrame(rows)
        if len(df):
            tot = df.groupby("周期").提及量.transform("sum"); df["声量占比%"] = (df.提及量 / tot * 100).round(1)
            df = attach_search_index(df, per)
        df.to_csv(os.path.join(DATA, f"brandpower_{ {'月':'monthly','季':'quarterly','年':'annual'}[per] }.csv"), index=False, encoding="utf-8-sig"); out[per] = df
    return out

def geo_topics(it, llm_df):
    """GEO选题：评论区高频提问 + 正面亮点 + AI问答缺位主题。"""
    c = brand_rows(it, "世纪")
    qs = c[c.text.fillna("").str.contains(r"[?？]|吗|怎么|哪个|多少|能不能|值不值|有没有") & (c.source_type == "评论区")]
    topic_q = qs.topics.fillna("").str.split("|").explode().value_counts()
    pos = c[c.sentiment == "正面"].topics.fillna("").str.split("|").explode().value_counts()
    T = {"餐饮": "世纪各船餐饮标准与特色菜（含VIP餐厅差异）", "客房": "房型怎么选：楼层、左右舷、阳台房与套房差异", "航线行程": "上水还是下水、每日行程节奏与必去景点",
         "价格性价比": "价格构成说明：含什么、自费项目（升船机/烽烟三国）、儿童与外籍价格", "适老亲子": "带父母/带娃坐世纪游轮的省心指南（步行量、医务、儿童设施）",
         "服务": "管家式服务与接送站行李转运说明", "船况设施": "电力推进静音、新船设施（梦想号/远航号）对比", "娱乐活动": "船上演艺与NPC互动、烽烟三国是否赠送", "安全保障": "安全与晕船：电推平稳、医务配置"}
    rows = []
    for t, n in topic_q.items():
        if t and t in T: rows.append(dict(选题方向=T[t], 依据=f"评论区相关提问{int(n)}条；正面提及{int(pos.get(t, 0))}条", 主题=t, 权重=int(n) * 2 + int(pos.get(t, 0)) // 10))
    if llm_df is not None and len(llm_df):
        miss = llm_df[~llm_df.answer.fillna("").map(lambda t: "世纪" in E.detect_brands(t)[0])].groupby("theme").size().sort_values(ascending=False)
        names = {t["id"]: t["name"] for t in yaml.safe_load(open(os.path.join(ROOT, "monitor", "themes.yaml")))["themes"]}
        for th, n in miss.head(4).items():
            rows.append(dict(选题方向=f"AI助手问答主题「{names.get(th, th)}」中世纪未被提及，补充权威问答内容", 依据=f"{int(n)}条AI回答未提及世纪", 主题="AI问答", 权重=int(n)))
    return pd.DataFrame(rows, columns=["选题方向", "依据", "主题", "权重"]).sort_values("权重", ascending=False).drop_duplicates("选题方向").head(10)

def build(asof):
    it, ev, cs, al = load(); A = pd.Timestamp(asof)
    w0, w1 = A - pd.Timedelta(days=6), A; p0, p1 = A - pd.Timedelta(days=13), A - pd.Timedelta(days=7)
    cen = brand_rows(it, "世纪")
    wk, pw = cen[(cen.d >= w0) & (cen.d <= w1)], cen[(cen.d >= p0) & (cen.d <= p1)]
    negwk = wk[wk.category != ""]
    llm = llm_metrics(); llm_df = pd.read_csv(os.path.join(ROOT, "monitor", "llm_answers.csv")) if os.path.exists(os.path.join(ROOT, "monitor", "llm_answers.csv")) else None
    # 每周趋势（近26周）
    weeks = []
    for k in range(25, -1, -1):
        a1 = A - pd.Timedelta(days=7 * k); a0 = a1 - pd.Timedelta(days=6); g = cen[(cen.d >= a0) & (cen.d <= a1)]
        weeks.append(dict(周=str(a1.date())[5:], 正面=int((g.sentiment == "正面").sum()), 中性=int((g.sentiment == "中性").sum()), 负面=int((g.sentiment == "负面").sum()), 问题条目=int((g.category != "").sum())))
    months = []
    for m, g in cen[cen.d >= "2025-12-01"].groupby(cen.d.dt.to_period("M").astype(str)):
        months.append(dict(月=m, 提及=len(g), 负面=int((g.sentiment == "负面").sum()), 正面占比=round((g.sentiment == "正面").mean() * 100, 1)))
    # 负面分类对比
    cat_wk = negwk.category.value_counts().to_dict(); cat_pw = pw[pw.category != ""].category.value_counts().to_dict()
    sub_wk = negwk.subtype.value_counts().head(10).to_dict()
    # 竞品声量（近90天，内容）
    c90 = it[(it.d >= A - pd.Timedelta(days=90)) & (it.source_type == "内容")]
    vol = []
    for b in ORDER:
        g = brand_rows(c90, b)
        vol.append(dict(品牌=b, 名单内=(E.ENT["brands"][b].get("doc_list", True)), 内容量=len(g), 互动量=float(g.engagement.sum()), 官方=int((g.account_type == "官方").sum()),
                        达人=int((g.account_type == "达人").sum()), 媒体=int((g.account_type == "媒体").sum()), 普通用户=int((g.account_type == "普通用户").sum()),
                        AI提及率=llm.get(b, {}).get("提及率"), AI首推率=llm.get(b, {}).get("首推率")))
    vol = pd.DataFrame(vol); vol["内容占比%"] = (vol.内容量 / max(1, vol.内容量.sum()) * 100).round(1); vol["互动占比%"] = (vol.互动量 / max(1, vol.互动量.sum()) * 100).round(1)
    # 口碑维度对比（全部可得评价与评论）
    dims = ["餐饮", "客房", "服务", "航线行程", "船况设施", "娱乐活动", "价格性价比", "适老亲子"]
    rep = []
    for b in ORDER:
        g = brand_rows(it[it.source_type != "内容"], b)
        for dname in dims:
            x = g[g.topics.fillna("").str.contains(dname) & g.sentiment.isin(["正面", "负面"])]
            if len(x) >= 10: rep.append(dict(品牌=b, 维度=dname, 样本=len(x), 正面占比=round((x.sentiment == "正面").mean() * 100, 1), 负面占比=round((x.sentiment == "负面").mean() * 100, 1)))
    rep = pd.DataFrame(rep)
    # 竞品动态（近30天：营销/新品/活动类，按互动排序）
    comp = it[(it.d >= A - pd.Timedelta(days=30)) & (it.source_type == "内容") & (it.primary_brand.isin([b for b in ORDER if b != "世纪"])) & ((it.promo == 1) | (it.brand_event == 1))]
    comp_moves = comp.sort_values("engagement", ascending=False).head(25)[["primary_brand", "platform", "date", "title", "text", "engagement", "account_type", "url", "promo", "brand_event"]]
    comp_hot = it[(it.d >= A - pd.Timedelta(days=30)) & (it.source_type == "内容") & (it.primary_brand.isin([b for b in ORDER if b != "世纪"]))].sort_values("engagement", ascending=False).head(15)[["primary_brand", "platform", "date", "title", "text", "engagement", "url"]]
    # 当日/本期待办
    today_neg = cen[(cen.d >= A - pd.Timedelta(days=1)) & (cen.category != "")]
    sel = ["item_id", "platform", "source_type", "date", "ships", "route", "category", "subtype", "problem_type", "dept", "risk_level", "info_status", "engagement", "url", "title", "text", "ai_verification", "match_type"]
    recent_neg = cen[(cen.d >= w0) & (cen.category != "")].sort_values(["risk_level", "date"], ascending=[True, False])[sel]
    hi_ev = ev[(ev.brand == "世纪") & (ev.risk_level <= 2)].sort_values(["risk_level", "last_date"], ascending=[True, False])
    case_stat = cs.groupby("progress").size().to_dict() if len(cs) else {}
    todo = cs[(cs.progress != "已归档")].sort_values(["risk_level", "rep_date"], ascending=[True, False]) if len(cs) else pd.DataFrame()
    pos_hl = cen[(cen.sentiment == "正面") & (cen.source_type != "内容")].topics.fillna("").str.split("|").explode().value_counts().drop("", errors="ignore").head(8).to_dict()
    neg_focus = cen[cen.category != ""].subtype.value_counts().head(8)
    improve = [dict(问题=k, 条数=int(v), 建议=SUGGEST.get(k, "")) for k, v in neg_focus.items()]
    bp = brandpower(it, llm); ce = campaign_eval(it, asof); geo = geo_topics(it, llm_df)
    cstat = collection_status(asof); gaps = data_gaps(it, asof, cstat)
    fact = cen[cen.needs_factcheck == 1].sort_values("date", ascending=False)[sel + ["verification_note"]].head(30)
    brand_evt = cen[(cen.brand_event == 1) & (cen.source_type == "内容") & (cen.d >= A - pd.Timedelta(days=90))].sort_values("engagement", ascending=False).head(15)[["platform", "date", "title", "text", "engagement", "account_type", "url"]]
    D = dict(asof=asof, generated_at=dt.datetime.now().astimezone().isoformat(timespec="minutes"), week=[str(w0.date()), str(w1.date())], prev_week=[str(p0.date()), str(p1.date())],
        week_senti=senti_counts(wk), prev_senti=senti_counts(pw), cat_week=cat_wk, cat_prev=cat_pw, sub_week=sub_wk, weeks=weeks, months=months,
        hi_events=hi_ev.head(40).to_dict("records"), n_hi=dict(L1=int((hi_ev.risk_level == 1).sum()), L2=int((hi_ev.risk_level == 2).sum()),
            L1_week=int(((hi_ev.risk_level == 1) & (hi_ev.last_date >= str(w0.date()))).sum()), L2_week=int(((hi_ev.risk_level == 2) & (hi_ev.last_date >= str(w0.date()))).sum())),
        case_stat=case_stat, todo=todo.drop(columns=["snapshot"], errors="ignore").head(60).to_dict("records"), today_neg=len(today_neg),
        recent_neg=recent_neg.head(80).to_dict("records"), volume=vol.to_dict("records"), reputation=rep.to_dict("records"),
        comp_moves=comp_moves.to_dict("records"), comp_hot=comp_hot.to_dict("records"), pos_highlights=pos_hl, improve=improve, geo=geo.to_dict("records"),
        factcheck=fact.to_dict("records"), brand_events=brand_evt.to_dict("records"), llm=llm,
        brandpower_month=bp["月"][bp["月"].品牌.isin(["世纪", "美维", "黄金", "长江行"])].to_dict("records"), brandpower_quarter=bp["季"].to_dict("records"),
        campaigns=ce.to_dict("records"), coverage=coverage(it), freshness=freshness(it), collection=cstat, data_gaps=gaps,
        review_queue=cen[cen.get("needs_review", pd.Series(0, index=cen.index)).fillna(0).astype(int) == 1].sort_values("date", ascending=False)[[c for c in sel + ["risk_signal"] if c in cen]].head(40).to_dict("records"),
        watch_hits=watch_hits(), ota_business=ota_business(asof))
    json.dump(D, open(os.path.join(DATA, "dashboard.json"), "w"), ensure_ascii=False, default=lambda o: None if (isinstance(o, float) and o != o) else (o.item() if hasattr(o, "item") else str(o)))
    return D

COLLECT_DB = os.environ.get("CRUISE_COLLECT_DB", os.path.join(DATA, "collect.db"))   # collectors/ota 与 collectors/index 共用

def _cdb():
    return sqlite3.connect(COLLECT_DB) if os.path.exists(COLLECT_DB) else None

def primary_keywords():
    """{品牌: 主关键词}：collectors/index/config/keywords.yaml 中每个品牌标 primary: true 的词（没有标就取第一个）。"""
    p = os.path.join(ROOT, "collectors", "index", "config", "keywords.yaml")
    if not os.path.exists(p): return {}
    K = yaml.safe_load(open(p, encoding="utf-8")) or {}
    out = {}
    for k in K.get("keywords") or []:
        b = k.get("brand")
        if b and (k.get("primary") or b not in out): out[b] = k["keyword"]
    return out

def attach_search_index(df, per):
    """搜索指数：来自 collectors/index 写入 collect.db 的 index_daily。
    - 每个品牌只取一个代表词（keywords.yaml 中 primary: true，否则该品牌第一个词），按周期取日均值，并给出有效天数；
    - 百度、抖音、不同指标分列，绝不相加；同一官方指标的接口与网页两种来源按“接口优先”去重；TikHub 列标“第三方”；
    - 只用全国、设备合计（all）口径；没有数据的品牌/周期留空，不填 0。"""
    c = _cdb()
    if c is None: return df
    try:
        if not c.execute("select name from sqlite_master where name='index_daily'").fetchone(): return df
        idx = pd.read_sql("select date, provider, platform, metric, keyword, brand, region, device, value from index_daily"
                          " where status='ok' and value is not null and device in ('all','') and region in ('全国','')", c)
    finally: c.close()
    prim = primary_keywords()
    idx = idx[[prim.get(b) == k for b, k in zip(idx.brand, idx.keyword)]].copy()
    if not len(idx): return df
    idx["third"] = idx.provider.eq("tikhub")
    idx["prio"] = idx.provider.map({"baidu_api": 0, "baidu_web": 1}).fillna(2)
    idx = idx.sort_values("prio").drop_duplicates(["date", "platform", "metric", "keyword", "third"])
    idx["d"] = pd.to_datetime(idx.date, errors="coerce")
    idx["周期"] = idx.d.dt.year.astype(str) if per == "年" else idx.d.dt.to_period({"月": "M", "季": "Q"}[per]).astype(str)
    for (plat, metric, third), g in idx.groupby(["platform", "metric", "third"]):
        col = f"{plat}·{metric}日均" + ("（第三方）" if third else "")
        m = g.groupby(["brand", "周期"]).value.agg(["mean", "count"])
        df[col] = [round(m["mean"].get((b, p_)), 1) if (b, p_) in m.index else None for b, p_ in zip(df.品牌, df.周期)]
        df[col + "·有效天数"] = [int(m["count"].get((b, p_))) if (b, p_) in m.index else 0 for b, p_ in zip(df.品牌, df.周期)]
    bd = [c_ for c_ in df.columns if c_.startswith("百度·search_index日均") and not c_.endswith("有效天数")]
    df["搜索指数"] = df[bd[0]] if bd else None
    return df

def ota_business(asof):
    """OTA 经营快照（去哪儿商品价格/销量、同程船级评分与点评量）：取 asof 当天或之前最近一天的快照。
    同一商品同日同出发地只一行（多个搜索词命中不重复计）；15天/90天销量是平台滚动值，只比较快照，不逐日相加。"""
    c = _cdb()
    if c is None: return []
    try:
        if not c.execute("select name from sqlite_master where name='product_snapshots'").fetchone(): return []
        s = pd.read_sql("select * from product_snapshots where snapshot_date<=?", c, params=(str(asof)[:10],))
    finally: c.close()
    if not len(s): return []
    s = s[s.snapshot_date == s.groupby("platform").snapshot_date.transform("max")]
    s["brand"] = s.brand.replace("", "未识别")
    g = s.groupby(["platform", "snapshot_date", "dep_city", "brand"]).agg(商品数=("object_id", "nunique"), 最低价=("price", "min"), 价格中位数=("price", "median"),
        近15天销量合计=("sold_15d", "sum"), 近90天销量合计=("sold_90d", "sum"), 平均评分=("score", "mean"), 点评量合计=("review_count", "sum")).reset_index()
    g = g.rename(columns={"platform": "平台", "snapshot_date": "快照日", "dep_city": "出发地", "brand": "品牌"})
    return g.round(1).to_dict("records")

def collection_status(asof):
    """采集完整性：各渠道本期是否成功采集（读 collect.db 的采集台账）。报告据此区分“未采到”和“确无新增”。"""
    w0 = (pd.Timestamp(asof) - pd.Timedelta(days=6)).date().isoformat()
    c = _cdb(); out = []
    if c is None: return out
    try:
        if not c.execute("select name from sqlite_master where name='runs'").fetchone(): return out
        for (pf,) in c.execute("select distinct platform from runs").fetchall():
            last = c.execute("select run_id, status, started_at, error, expected_objects, done_objects from runs where platform=? and status!='running' order by started_at desc limit 1", (pf,)).fetchone()
            ok = c.execute("select max(finished_at) from runs where platform=? and status in ('ok_new','ok_no_new')", (pf,)).fetchone()[0]
            ok_wk = c.execute("select count(*) from runs where platform=? and status in ('ok_new','ok_no_new') and finished_at>=?", (pf, w0)).fetchone()[0]
            missed = c.execute("select count(*) from run_objects where run_id=? and status!='ok'", (last[0],)).fetchone()[0] if last else 0
            out.append(dict(渠道=pf, 来源="采集台账", 最近状态=(last[1] if last else ""), 最近运行=str(last[2] if last else "")[:16], 最近成功=str(ok or "")[:16],
                            本期已采=bool(ok_wk), 覆盖对象=f"{last[5]}/{last[4]}" if last else "", 未覆盖对象数=missed, 说明=str((last[3] if last else "") or "")[:80]))
    finally: c.close()
    return out

def data_gaps(it, asof, status):
    """本期缺数的渠道：台账显示本期未成功采集，或数据最新日期早于本周开始。"""
    A = pd.Timestamp(asof); w0 = A - pd.Timedelta(days=6)
    cn = {"auth_expired": "会话失效", "need_verify": "平台校验拦截，已停止", "parser_broken": "页面结构变化", "partial": "部分覆盖", "error": "采集异常",
          "locked": "任务冲突", "not_configured": "未配置", "running": "运行中"}
    gaps = [dict(渠道=s["渠道"], 原因=f"本期未成功采集（{cn.get(s.get('最近状态', ''), s.get('最近状态', ''))}）") for s in status if not s.get("本期已采")]
    known = {g["渠道"] for g in gaps} | {s["渠道"] for s in status if s.get("本期已采")}   # 本期采集成功但没有新评价 = 确无新增，不是缺口（2026-12-16，与晨报口径一致）
    for pf, d in it[it.d.notna()].groupby("platform").d.max().items():
        if pf not in known and d < w0 - pd.Timedelta(days=1) and pf in ("携程", "飞猪", "同程", "去哪儿", "美团", "大众点评", "途牛"):
            gaps.append(dict(渠道=pf, 原因=f"数据截至{d.date()}，本期无数据（未采到，不等于无新增）"))
    return gaps

def freshness(it):
    g = it[it.d.notna()].groupby("platform").d.max()
    return {k: str(v.date()) for k, v in g.items()}
def watch_hits():
    c = sqlite3.connect(E.DB)
    try:
        return pd.read_sql("select watch_id, platform, date, level, basis, owner, url from watch_hits order by date desc", c).head(30).to_dict("records") \
            if c.execute("select name from sqlite_master where name='watch_hits'").fetchone() else []
    finally: c.close()

def coverage(it):
    g = it.groupby(["platform", "source_type"]).size().reset_index(name="条数")
    return g.to_dict("records")

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--asof", default=dt.date.today().isoformat()); a = ap.parse_args()
    D = build(a.asof)
    print(json.dumps({k: D[k] for k in ("week", "week_senti", "prev_senti", "cat_week", "n_hi", "case_stat", "today_neg")}, ensure_ascii=False))
    print(pd.DataFrame(D["volume"])[["品牌", "内容量", "互动量", "内容占比%", "AI提及率", "AI首推率"]].to_string())
    print(pd.DataFrame(D["geo"]).to_string()[:1500])
