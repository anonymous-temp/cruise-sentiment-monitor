#!/usr/bin/env python3
"""世纪游轮舆情与竞品监测周报（Word ＋ 企业微信摘要），结构对齐 2026-10 定稿周报。

  python3 sentinel/weekly/build.py --asof 2026-12-13 [--no-ai] [--out DIR] [--md]

asof 为周日（监测周期＝该周周一至周日，对比上一自然周）。默认输出到 sentinel/reports/，
同时把本周事项、复核统计、评分写入 sentinel/data/weekly/<周日>.json，供下周对比“上周复核”和事项延续。
图表只在生成期间写到临时目录，结束即删。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import sys
import tempfile
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(1, os.path.dirname(HERE))

import pandas as pd  # noqa: E402
import yaml  # noqa: E402

import charts as CH  # noqa: E402
import data as DA  # noqa: E402
import narrative as NA  # noqa: E402
import overview as OV  # noqa: E402
import score as SC  # noqa: E402
from style import BURG, NAVY, Doc, link, plain  # noqa: E402

S = os.path.dirname(HERE)
OUT = os.path.join(S, "reports")
HIST = os.path.join(S, "data", "weekly")
SHORT = lambda s: re.sub(r"^世纪|号$|观光船$", "", str(s or ""))
CN = lambda d: f"{pd.Timestamp(d).year}年{pd.Timestamp(d).month}月{pd.Timestamp(d).day}日"
CN2 = lambda d: f"{pd.Timestamp(d).month}月{pd.Timestamp(d).day}日"
LVN = {1: "一级", 2: "二级", 3: "三级"}


def fmt(v, n=2, na="—"):
    return na if v is None or (isinstance(v, float) and pd.isna(v)) else (f"{v:,.{n}f}" if isinstance(v, float) else f"{v:,}")


def history(end: str) -> dict:
    p = os.path.join(HIST, f"{end}.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}


def subscore_compare(subs):
    """世纪各分项评分高于、低于哪些品牌（程序算好交给模型；模型两次把高低写反）。"""
    me = next((r for r in subs if r.get("品牌", "").startswith("世纪")), None)
    if not me:
        return {}
    out = {}
    for k in DA.SUBDIMS:
        v = me.get(k)
        if v is None:
            continue
        others = [(r["品牌"], r.get(k)) for r in subs if r is not me and r.get(k) is not None]
        out[k.replace("邮轮", "")] = dict(世纪=v, 高于世纪=[f"{b}{x:.2f}" for b, x in others if x > v], 低于世纪=[f"{b}{x:.2f}" for b, x in others if x < v],
                                         与世纪持平=[b for b, x in others if x == v])
    return out


def abstract_facts(A, B, at, order, issues, hist, V2, vm, staff, C, brands, comp_l2_rows, K, prev_hist, ev_w, V_intents=None, V_xhsidx=None) -> dict:
    """交给模型写摘要的事实（全部由程序算好；模型只做归纳与判断）。"""
    wk = sorted([r for r in brands if r["携程点评"] >= 5 and r["本周均分"] is not None], key=lambda r: -r["本周均分"])
    me = next((i for i, r in enumerate(wk, 1) if r["key"] == DA.SELF), None)
    tw = A.get("tier_why") or {}
    return dict(
        综合评分=dict(本周=A["total_i"], 上周=B["total_i"], 本周不出分原因=A["reasons"] if A["total"] is None else [],
                    变化原因=[plain(v) for v in at["short"].values()], 情景对照=plain(at["scenario"])),
        携程=dict(本周点评=A["n_now"], 本周均分=A["m_now"], 上周均分=A["m_prev"], 年内均分=A["star"]),
        不满条目=[dict(编号=x["rid"], 层级=x["层级"], 平台=x["platform"], 船=OV.ship_of(x), 评分=x.get("rating"), 话题=x["话题注"], 要点=OV.point(x),
                     计分=x["deduct"], 商家已回复=bool(x.get("reply")), 小节=x["sec"]) for x in order],
        事件=[dict(小节=e["sec"], 标题=e["title"], 类型=e["kind"], 编号=[x["rid"] for x in e["items"] if x.get("rid")], 计分=e["deduct"],
                 近4周同类=(hist.get(e.get("theme")) or {}).get("近4周提及"), 近4周同类低分=(hist.get(e.get("theme")) or {}).get("近4周低分")) for e in issues],
        系统一级二级事件=len(ev_w),
        舆情议题=[dict(名称=t["名称"], 倾向=t.get("倾向"), 条数=len(t["ids"]), 概述=t["概述"], 研判=t.get("研判", "")) for t in V2.get("议题") or []],
        舆情整体判断=V2.get("总评", ""), 消费者提问=[q["问题"] for q in V2.get("提问") or []],
        内容量=dict(社交媒体帖子=vm.get("n_posts", 0), 其中分销推广约=vm.get("n_seller", 0), 评论区评论=vm.get("n_comments", 0), 交易平台点评=vm.get("n_ota", 0), 官方发布=vm.get("n_official", 0)),
        员工点名=[dict(姓名=s_["姓名"], 岗位=s_.get("岗位"), 次数=len(s_["ids"])) for s_ in (staff or [])[:5]],
        亮点=[r["title"] for r in (C.get("机会TOP3") or [])],
        竞品=dict(对标结论=K.get("对标结论", ""), 世纪本周均分排名=(f"{me}/{len(wk)}" if me else "本周点评不足5条，不参与排名"),
                年内均分排名=tw.get("avg_rank"), 年内低分占比排名=tw.get("low_rank"), 品牌数=tw.get("brands"),
                竞品一级二级事件=[dict(品牌=c["brand"], 船=c["ship"], 问题=c["subtype"], 等级=c["risk_level"], 小节=c.get("sec", "")) for c in comp_l2_rows],
                竞品本周低分点评={r["品牌"]: r["低分点评"] for r in brands if r["key"] != DA.SELF and r["低分点评"]}),
        上周=dict(综合评分=prev_hist.get("total"), 事项=[i.get("title") for i in prev_hist.get("issues") or []], 议题=prev_hist.get("topics") or []),
        消费者搜索联想词={k: [w["词"] for w in v] for k, v in (V_intents or {}).items()},
        小红书搜索热度=V_xhsidx or [])


def coverage_note(D, V) -> str:
    """各渠道本周的采集事实：接口故障、未采到世纪相关内容、交易平台暂无新增点评（Gemini 复审：缺口要交代清楚）。"""
    r = D.runs
    parts = []
    names = {"小红书": "小红书", "抖音": "抖音", "快手": "快手", "微博": "微博", "B站": "B站", "知乎": "知乎", "视频号": "视频号", "微信公众号": "微信公众号"}
    down = list(V.get("bad_ch") or [])
    if len(r):                                     # 本周前几天采到、后来接口故障的渠道（如小红书 12-16 起）也要交代
        rr = r[(r.started_at.fillna("") >= D.W.start) & (r.started_at.fillna("") <= D.W.end + "T23:59:59") & r.platform.str.startswith("TikHub·")]
        for ch, g in rr.groupby(rr.platform.str.replace("TikHub·", "", regex=False)):
            g = g.sort_values("started_at")
            if ch in names and len(g) >= 2 and g.status.iloc[-1] in ("partial", "error") and int(g.rows.fillna(0).iloc[-1]) == 0 and ch not in down:
                down.append(ch)
    for ch in down:
        allr = r[r.platform.str.replace("TikHub·", "", regex=False) == ch].sort_values("started_at") if len(r) else r
        ok = allr[allr.status.isin(["ok_new", "ok_no_new"]) & (allr.rows.fillna(0) > 0)] if len(allr) else allr
        after = allr[allr.started_at > ok.started_at.max()] if len(ok) else allr
        since = str(after.started_at.min())[:10] if len(after) else ""
        parts.append(f"{ch}接口故障" + (f"，{int(since[5:7])}月{int(since[8:10])}日起未采到新内容" if since else "，本周未采到"))
    w = D.win(D.W)
    me = w[w.brand == DA.SELF]
    if V["comp_flag"]["社交媒体本周已采集"]:
        zero = [p for p in DA.CONTENT if p in names and p not in down and not len(me[me.platform == p])]
        if zero:
            parts.append("、".join(zero) + "采集正常，本周未检索到世纪相关内容")
    ota0 = [p for p in ("携程", "同程") if p in (V.get("ok_ch") or []) and not len(me[me.platform == p])]
    if ota0:
        parts.append("、".join(ota0) + "采集正常，本周暂无世纪新增点评")
    return "；".join(parts) + "。" if parts else ""


def ship_point(ship, V) -> str:
    """分船要点兜底（模型那句被校验丢弃时）：本船的不满编号与要点、被点名表扬的员工。"""
    core = SHORT(ship)
    bad = [x for x in V["order"] if core and core in OV.ship_of(x)]
    st = [s_ for s_ in (V.get("staff") or []) if any(core in OV.ship_of(V["byid"][i]) for i in s_["ids"] if i in V["byid"])]
    parts = []
    if st:
        parts.append("点名表扬" + "、".join(f"{s_.get('岗位') or ''}{s_['姓名']}" for s_ in st[:3]))
    if bad:
        parts.append("不满：" + "；".join(f"{x['rid']} {OV.brief(x, 16)}" for x in bad[:3]) + (f"等{len(bad)}条" if len(bad) > 3 else ""))
    return "；".join(parts) or "—"


def item_platform_ship(items):
    pf = list(dict.fromkeys(x["platform"] for x in items))
    sh = list(dict.fromkeys(SHORT(s) for x in items for s in str(x.get("ship") or "").split("|") if s))
    return "、".join(pf), "、".join(sh) or "未指明船"


def count_text(items):
    r = [f"{x['rating']:g}" for x in items if x.get("rating") is not None and x["platform"] in DA.OTA]
    return f"{len(items)}条" + (f"（{'、'.join(r[:5])}分）" if r else "")


def build(asof: str, ai: bool = True, out_dir: str = OUT) -> dict:
    D = DA.load(asof)
    W, P, P2 = D.W, D.P, D.P2
    prev_hist = history(P.end)
    names = D.names

    # ------------------------------------------------------------ 数据表
    plat = DA.platform_table(D)
    brands = DA.brand_table(D)
    ships = DA.ship_table(D)
    subs, ship_subs, tours, replies = DA.subscore_table(D), DA.ship_subscores(D), DA.tour_types(D), DA.reply_rates(D)
    ship_y, offsplit, hotl, idxw = DA.ship_ytd(D), DA.official_split(D), DA.hotlist_week(D), DA.index_week(D)
    comp_words = [names.get(b, b) for b in DA.COMP]
    search_int = DA.search_intents(D)
    xhsidx = DA.xhs_index_week(D, ["世纪游轮", "三峡游轮", "长江游轮"] + comp_words)
    wbtop = DA.weibo_topics_week(D)
    for r in brands:
        r["回复率"] = replies.get(r["key"], {})
    cats_w, cats_p = DA.system_categories(D, W), DA.system_categories(D, P)
    ev_w = DA.events_in(D, W, DA.SELF, 2)
    ev_p = DA.events_in(D, P, DA.SELF, 2)
    comp_l2 = DA.events_in(D, W, None, 2)
    comp_l2 = comp_l2[comp_l2.brand != DA.SELF] if len(comp_l2) else comp_l2
    ok_ch, bad_ch = DA.coverage(D)
    since = DA.first_collect_date(D)
    comp_flag = DA.completeness(D)

    # ------------------------------------------------------------ 复核
    cand = DA.enrich(D, DA.self_candidates(D))
    rv = NA.review(cand) if ai else {}
    for x in cand:
        x.update(rv.get(x["id"], {}))
        if x["platform"] in DA.CONTENT and x["type"] == "内容":
            x["comments"] = DA.comments_under(D, [x["item_id"]])
    dissat = [dict(x, 问题=x.get("概括", "")) for x in cand if x.get("判定") == "不满"]
    if not rv:      # 没有复核结果：用系统判定（负面或命中问题类别）
        dissat = [dict(x, 判定="不满", 大类=x.get("category") or "产品体验", 问题=x.get("subtype", "")) for x in cand if x["sentiment"] == "负面" or x["category"]]
    dkeys = {DA.norm(x["text"])[:40] for x in dissat}
    positives = [x for x in DA.enrich(D, DA.positive_candidates(D, k=30)) if DA.norm(x["text"])[:40] not in dkeys]   # 已列为不满的不再当亮点
    themes = DA.theme_table_reviewed(D, dissat)
    hist = {}
    for x in dissat:
        for th, pat in DA.THEMES.items():
            if re.search(pat, x["text"]) and th not in hist:
                hist[th] = DA.theme_history(D, th)
    staff = NA.staff([x for x in positives if x["platform"] in DA.OTA or not DA.is_official(x)]) if ai else []
    staff = merge_staff(staff, {x["id"]: x for x in positives})

    # ------------------------------------------------------------ 核心发现与事件
    tables = dict(本周=[W.start, W.end], 上周=[P.start, P.end], 数据说明=comp_flag, 分平台=plat, 官方与非官方=offsplit, 子话题=themes, 分船=ships, 系统五类本周=cats_w)
    comp_l2_rows = [dict(event_id=r.event_id, brand=names.get(r.brand, r.brand), category=r.category, subtype=r.subtype, ship=r.ship, platforms=r.platforms,
                         n_items=int(r.n_items), first_date=r.first_date, last_date=r.last_date, total_engagement=int(r.total_engagement or 0),
                         risk_level=int(r.risk_level), rep_platform=r.rep_platform, rep_date=r.rep_date, rep_text=str(r.rep_text)[:300], reasons=str(r.risk_reasons)[:120])
                    for r in comp_l2.itertuples()] if len(comp_l2) else []
    C = NA.core(dissat, positives, tables, prev_hist.get("issues", []), comp_l2_rows, hist) if ai else \
        {"风险TOP3": [], "机会TOP3": [], "判断": "", "事项": [], "行业外溢": []}
    byid = {x["id"]: x for x in dissat + positives}
    issues = assemble_issues(C, dissat, byid, hist)
    for e in issues:
        e["theme"] = event_theme(dict(e, timeline=[{"id": x["id"]} for x in e["items"]]), byid)
    order, cards, rest = OV.number(dissat, issues)          # 全文统一编号 R1…Rn、第二章小节号
    for t in {x["话题"] for x in order}:
        if t in DA.THEMES and t not in hist:
            hist[t] = DA.theme_history(D, t)
    themes = DA.theme_table_reviewed(D, dissat)              # 子话题表的“复核不满”与一览表同一话题口径

    # ------------------------------------------------------------ 评分
    l3 = sum(1 for i in issues if i["deduct"])
    evw = {"L1": int((pd.to_numeric(ev_w.risk_level) == 1).sum()) if len(ev_w) else 0, "L2": int((pd.to_numeric(ev_w.risk_level) == 2).sum()) if len(ev_w) else 0, "L3": l3}
    l3p = prev_hist.get("L3")
    evp = {"L1": int((pd.to_numeric(ev_p.risk_level) == 1).sum()) if len(ev_p) else 0, "L2": int((pd.to_numeric(ev_p.risk_level) == 2).sum()) if len(ev_p) else 0,
           "L3": int(l3p) if l3p is not None else 0}
    A, B = SC.calc(D, W, P, evw), SC.calc(D, P, P2, evp)
    if l3p is None:
        B["reasons"].append("上周没有复核记录，三级事项按0计")

    # ------------------------------------------------------------ 竞品
    material = DA.competitor_material(D)
    brand_rows_ai = [{k: v for k, v in r.items() if k != "key"} for r in brands]
    ranked = [r for r in brand_rows_ai if r["年内点评"] >= 30]   # 排名由程序算（模型曾把“低分占比第二低”写成“最低”）
    for key, lab, rev in (("年内均分", "年内均分排名（1为最高）", True), ("年内低分占比", "年内低分占比排名（1为最低，越低越好）", False)):
        rank_order = sorted(ranked, key=lambda r: (r[key] is None, -(r[key] or 0) if rev else (r[key] or 0)))
        for i, r in enumerate(rank_order, 1):
            r[lab] = i
    wk_ranked = sorted([r for r in brand_rows_ai if r["携程点评"] >= 5 and r["本周均分"] is not None], key=lambda r: -r["本周均分"])
    for i, r in enumerate(wk_ranked, 1):
        r["本周均分排名（点评≥5条的品牌中，1为最高）"] = i
    comps = [r for r in brands if r["key"] != DA.SELF]
    top_content = {r["key"] for r in sorted(comps, key=lambda r: -r["内容互动"])[:3] if r["内容互动"] > 0}
    active = [r["key"] for r in comps if r["携程点评"] >= 5 or r["key"] in top_content or r["低分点评"] > 0 or any(c["brand"] == names.get(r["key"]) for c in comp_l2_rows)]
    sub_cmp = subscore_compare(subs)
    K = NA.competitors(brand_rows_ai, material, dict(comp_flag, 分项对比=sub_cmp), [names.get(b, b) for b in active], subs) if ai else {"对标结论": "", "竞品": {}}
    voices = DA.enrich(D, DA.competitor_voices(D))
    k_sec = len(cards) + (1 if rest else 0) + len(ev_w)
    for x in C["行业外溢"]:
        c = next((c for c in comp_l2_rows if c["event_id"] == x["event_id"]), None)
        if c:
            k_sec += 1
            c["sec"] = f"{OV.EVT}.{k_sec}"
    at = OV.attribution(D, A, B, order, issues, evp)
    vm = DA.voice_material(D)
    vm["prev_topics"] = prev_hist.get("topics") or []
    V2 = NA.voices(vm) if ai else {"议题": [], "内容结构": "", "评论区": "", "提问": [], "官方反响": "", "总评": ""}
    at["cause"] = re.sub(r"（详见.*?）。$", "。", plain(OV.p_cause(A, B, at)))
    fb = dict(OV.abstract(A, B, order, issues, ev_w, at, hist, staff, C, brands, comp_l2_rows, names, byid, vm, V2))
    fallback = {"总体判断": fb["【核心结论】"] + (fb["【变动归因】"] if A["total"] is not None and B["total"] is not None else ""),
                "舆情焦点": fb["【舆情内容】"], "问题与风险": fb["【问题聚焦】"],
                "亮点": fb["【亮点与对标】"].split("。对标：")[0] + "。", "竞品": ("对标：" + fb["【亮点与对标】"].split("。对标：")[1]) if "。对标：" in fb["【亮点与对标】"] else ""}
    secs = {e["sec"] for e in issues if e.get("sec")} | {c["sec"] for c in comp_l2_rows if c.get("sec")} | {"2.1", "2.2", "4.1", "4.2", "4.3"}
    AB = NA.abstract(abstract_facts(A, B, at, order, issues, hist, V2, vm, staff, C, brands, comp_l2_rows, K, prev_hist, ev_w, search_int, xhsidx), 
                     [x["text"] for x in dissat + positives] + [x["text"] for x in vm["voices"]], len(order)) if ai else {}
    abstract = [(k, OV.linkify(AB[k], order, secs) if AB.get(k) else fallback[k]) for k in NA.ABS_KEYS if AB.get(k) or fallback[k]]

    # ------------------------------------------------------------ 总结
    intents = Counter((x.get("意图") or "其他", x["type"]) for x in cand if x["platform"] in DA.CONTENT and x.get("意图"))
    rev_cats = Counter(x.get("大类") for x in dissat)
    questions = [dict(id=x["id"], platform=x["platform"], text=x["text"][:120], 概括=x.get("概括", "")) for x in cand if x.get("判定") == "咨询"][:20]
    official = DA.self_official(D)
    hot = DA.hot_comments(D, k=300)          # 全部本周评论（表注写总数；正文列前几条，附录列一部分）
    texts = [x["text"] for x in cand + positives + official + hot]
    tq, sq = DA.theme_quotes(D), DA.ship_quotes(D)
    texts += [q["text"] for v in list(tq.values()) + list(sq.values()) for q in v]
    payload = dict(数据说明=comp_flag, 综合评分=dict(本周=A, 上周=B), 分平台=plat, 官方与非官方=offsplit, 子话题=themes, 子话题原话=tq, 分船=ships, 分船年内=ship_y,
                   分船原话=sq, 系统五类=dict(本周=cats_w, 上周=cats_p), 复核五类=dict(rev_cats),
                   复核问题=[dict(大类=x.get("大类"), 问题=x.get("问题"), 平台=x["platform"], 船=x.get("ship"), 评分=x.get("rating")) for x in dissat],
                   内容意图={f"{a}|{b}": n for (a, b), n in intents.items()}, 核心发现={k: C[k] for k in ("风险TOP3", "机会TOP3", "判断")},
                   事项=[dict(标题=i["title"], 类型=i["kind"], 条数=len(i["items"])) for i in issues], 竞品对标=K["对标结论"], 品牌对标表=brand_rows_ai,
                   分项评分=subs, 分项对比=sub_cmp, 世纪分船分项评分=ship_subs, 出游类型=tours, 评论区热门评论=hot, 商家回复=replies, 热榜=hotl, 抖音热度=idxw, 小红书搜索热度=xhsidx, 微博话题=wbtop,
                   员工点名=[dict(姓名=s["姓名"], 岗位=s["岗位"], 次数=len(s["ids"])) for s in staff],
                   世纪官方与高互动内容=official, 消费者提问=questions, 上周事项=prev_hist.get("issues", []))
    M = NA.summary(payload, texts) if ai else NA.empty_summary()

    # ------------------------------------------------------------ Word
    os.makedirs(out_dir, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="weekly_charts_")
    try:
        path = render(D, locals(), out_dir, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    md = render_md(D, A, B, order, abstract, ev_w)
    os.makedirs(HIST, exist_ok=True)
    byv = {x["id"]: x for x in vm["voices"]}
    srcf = lambda x: f"{x['platform']}·{'消费者' if x['platform'] in DA.OTA else (x.get('who') or '用户')}，{x['date'][5:]}"
    json.dump(dict(week=[W.start, W.end], generated_at=dt.datetime.now().astimezone().isoformat(timespec="seconds"), docx=path,
                   total=A["total_i"], L3=evw["L3"], ctrip_avg=A["m_now"], review_cats=dict(rev_cats), risks=[r["title"] for r in C["风险TOP3"]],
                   issues=[dict(title=i["title"], kind=i["kind"], deduct=i["deduct"]) for i in issues],
                   topics=[t["名称"] for t in V2.get("议题") or []],
                   abstract=[dict(label=k, text=plain(v)) for k, v in abstract],
                   score=dict(total=A["total_i"], prev=B["total_i"], rows=[[plain(c) for c in r] for r in at["rows"]], scenario=plain(at["scenario"])),
                   complaints=[dict(rid=x["rid"], tier=x["层级"], date=x["date"], platform=x["platform"], ship=OV.ship_of(x), rating=x.get("rating"), topic=x["话题注"],
                                    point=OV.point(x), text=x["text"], reply=x.get("reply", ""), section=x["sec"], deduct=x["deduct"]) for x in order],
                   topics_detail=[dict(name=t["名称"], tendency=t.get("倾向"), count=len(t["ids"]), platforms=dict(Counter(byv[i]["platform"] for i in t["ids"] if i in byv)),
                                       summary=t["概述"], judgement=t.get("研判", ""), quotes=[dict(text=q["text"], source=srcf(byv[q["id"]])) for q in t["原话"]])
                                  for t in V2.get("议题") or []],
                   questions=[dict(label=q["问题"], text=byv[q["id"]]["text"], source=srcf(byv[q["id"]])) for q in V2.get("提问") or []],
                   events=[dict(section=e.get("sec", ""), title=e["title"], kind=e["kind"], rids=[x["rid"] for x in e["items"] if x.get("rid")], deduct=e["deduct"],
                                summary=plain(e.get("summary", "")), judge=plain(e.get("judge", ""))) for e in issues]),
              open(os.path.join(HIST, f"{W.end}.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return dict(docx=path, md=md, score=A, prev_score=B, issues=issues, gaps=coverage_note(D, locals()), ai=bool(rv or C["事项"] or M["一句话结论"]))



# ---------------------------------------------------------------- 事项：同一子话题两条及以上为“事件”；其余逐条为“待改进反馈”
def assemble_issues(C, dissat, byid, hist):
    """模型合并出的事项＋未被覆盖的每条不满（逐条“待改进反馈”），保证第二章覆盖全部复核不满（评审：曾“漏一重一”）。
    计入“本周风险”扣分的：事件（同一子话题两条及以上），或评分低于3.5分、社交媒体负面的单条反馈；
    高分点评里顺带提出的待改进意见照常呈现，不扣分（评审：8条全正面的一周因一句温和意见被扣8分）。"""
    out, covered = [], set()
    # 一条评论只归一个事项（2026-12-17 实跑：3.3分点评同时进了“餐饮事件”和“岸上反馈”，被扣了两次分）：
    # 优先归到主话题与它的复核子话题相同的事项，否则归到最先出现的事项
    mains = []
    for e in C["事项"]:
        ids = [t["id"] for t in e["timeline"] if t["id"] in byid]
        subs = Counter(byid[i].get("子话题") for i in ids if byid[i].get("子话题"))
        mains.append((e, ids, subs.most_common(1)[0][0] if subs else ""))
    home = {}
    for k, (e, ids, main) in enumerate(mains):
        for i in ids:
            if i not in home or (main and byid[i].get("子话题") == main and mains[home[i]][2] != byid[i].get("子话题")):
                home[i] = k
    for k, (e, ids, main) in enumerate(mains):
        its = sorted([byid[i] for i in dict.fromkeys(ids) if home.get(i) == k], key=lambda x: x["date"])
        if not its:
            continue
        covered |= {x["id"] for x in its}
        out.append(dict(e, items=its, kind="事件" if len(its) >= 2 else "待改进反馈", written=True))
    # 同一子话题两条及以上为“事件”（附录E1）。模型没并进去的同话题反馈：已有该话题事件的并入（2026-12-17 Gemini 复审：
    # 餐饮4条里有1条单列，与“餐饮事件3条”对不上）；没有事件但同话题有两条及以上的，合成一个事件
    ev_main = {}
    for i in out:
        subs = Counter(x.get("子话题") for x in i["items"] if x.get("子话题"))
        m = subs.most_common(1)[0][0] if subs else ""
        if m and m != "其他" and i["kind"] == "事件":
            ev_main.setdefault(m, i)
    left = []
    for x in sorted(dissat, key=lambda x: x["date"]):
        if x["id"] in covered:
            continue
        t = x.get("子话题") or ""
        if t in ev_main:
            e = ev_main[t]
            e["items"] = sorted(e["items"] + [x], key=lambda y: y["date"])
            e.setdefault("merged", []).append(x)
            e["timeline"] = list(e.get("timeline") or []) + [{"node": "后续新增", "id": x["id"]}]
            covered.add(x["id"])
        else:
            left.append(x)
    by_t = {}
    for x in left:
        if x.get("子话题") and x["子话题"] != "其他":
            by_t.setdefault(x["子话题"], []).append(x)
    for t, xs in by_t.items():
        if len(xs) < 2:
            continue
        h = hist.get(t) or {}
        ships = "、".join(dict.fromkeys(ship_txt(x) for x in xs if ship_txt(x) != "—"))
        summary = "；".join(f"{int(x['date'][5:7])}月{int(x['date'][8:10])}日{x['platform']}" + (f"·{ship_txt(x)}" if ship_txt(x) != "—" else "")
                           + (f"{x['rating']:.1f}分" if x.get("rating") is not None else "") + f"：「{DA.focus_clip(x['text'], 60, DA.DISSAT)}」" for x in xs) + "。"
        judge = ((f"历史对照：「{t}」话题年内携程提及{h.get('年内提及', 0)}条，其中低分{h.get('年内低分', 0)}条；近4周提及{h.get('近4周提及', 0)}条、低分{h.get('近4周低分', 0)}条。" if h else "")
                 + f"本周同一话题{len(xs)}条，按规则合并为事件。")
        out.append(dict(title=f"{ships}{t}反馈"[:28], items=xs, kind="事件", written=False, summary=summary, judge=judge, root="", comments_view="",
                        timeline=[{"node": "首发" if k == 0 else "后续新增", "id": x["id"]} for k, x in enumerate(xs)]))
        covered |= {x["id"] for x in xs}
    for x in left:
        if x["id"] in covered:
            continue
        th = x.get("子话题") if x.get("子话题") in DA.THEMES else ""
        h = hist.get(th) or {}
        title = f"{ship_txt(x) if ship_txt(x) != '—' else x['platform']}{x.get('问题') or th or '待改进'}反馈"
        summary = f"{int(x['date'][5:7])}月{int(x['date'][8:10])}日{x['platform']}" + (f"·{ship_txt(x)}" if ship_txt(x) != "—" else "") \
                  + (f"{x['rating']:.1f}分点评" if x.get("rating") is not None else "内容") + f"：「{DA.clip(x['text'], 90)}」"
        judge = ((f"历史对照：「{th}」话题年内携程提及{h.get('年内提及', 0)}条，其中低分{h.get('年内低分', 0)}条；近4周提及{h.get('近4周提及', 0)}条。" if h else "")
                 + "本周样本中单条反馈，" + ("采集范围内未见社交媒体转述。" if x["platform"] in DA.OTA else "见于社交媒体。"))
        out.append(dict(title=title[:28], items=[x], kind="待改进反馈", written=False, summary=summary, judge=judge, root="", comments_view="",
                        timeline=[{"node": "首发", "id": x["id"]}]))
    for i in out:
        i["kind"] = "事件" if len(i["items"]) >= 2 else "待改进反馈"
        low = any((x.get("rating") is not None and x["rating"] < DA.LOW) or (x["platform"] in DA.CONTENT and x.get("sentiment") == "负面") for x in i["items"])
        i["deduct"] = i["kind"] == "事件" or low
    return sorted(out, key=lambda i: (not i["deduct"], i["kind"] != "事件", i["items"][0]["date"]))


def node_label(x, first, its):
    """时间线节点按事实标注：交易平台的独立点评是“同日新增/后续新增”，只有社交媒体转述才叫“扩散”。"""
    if x is first:
        return "首发"
    if x["platform"] in DA.CONTENT:
        return "扩散"
    return "同日新增" if x["date"] == first["date"] else "后续新增"


def merge_staff(staff, byid):
    """同船、同长度、首尾字相同的姓名视为同一员工的不同写法（如陈先婷/陈仙婷）。"""
    out = []
    for s_ in staff:
        ships = {ship_txt(byid[i]) for i in s_["ids"] if i in byid}
        m = next((o for o in out if len(o["姓名"]) == len(s_["姓名"]) >= 2 and o["姓名"][0] == s_["姓名"][0] and o["姓名"][-1] == s_["姓名"][-1]
                  and o["ships"] & ships), None)
        if m:
            m["ids"] += [i for i in s_["ids"] if i not in m["ids"]]
            m["别名"].append(s_["姓名"])
        else:
            out.append(dict(s_, ids=list(s_["ids"]), ships=ships, 别名=[]))
    return sorted(out, key=lambda o: -len(o["ids"]))


# ---------------------------------------------------------------- 正文辅助
def rating_txt(x):
    return f"{x['rating']:.1f}分" if x.get("rating") is not None else "—"


def inter_txt(x):
    return f"有用{x['useful']}" if x.get("useful") is not None else f"互动{x['engagement']:,}"


def reply_txt(x, n=50):
    r = str(x.get("reply") or "").strip()
    if x.get("platform") != "携程":
        return "不适用"
    return f"已回复：{DA.clip(r, n)}" if r else "未回复"


def ship_txt(x):
    names = list(dict.fromkeys(s for s in str(x.get("ship") or "").split("|") if s))
    return "、".join(SHORT(s) if s.startswith("世纪") else s for s in names) or "—"


def who_txt(x):
    """客群/房型/照片：携程点评的附加信息。"""
    parts = [x.get("tour_type") or "", DA.clip(x.get("room") or "", 14)]
    if x.get("photos"):
        parts.append(f"带图{x['photos']}张")
    return "，".join(p for p in parts if p) or "—"


def event_theme(e, byid):
    """事项的子话题：优先用复核给出的子话题（多数），否则按关键词。"""
    subs = Counter(byid[t["id"]].get("子话题") for t in e["timeline"] if byid[t["id"]].get("子话题") in DA.THEMES)
    if subs:
        return subs.most_common(1)[0][0]
    t = " ".join(byid[t["id"]]["text"] for t in e["timeline"])
    hits = [th for th, pat in DA.THEMES.items() if re.search(pat, t)]
    return hits[0] if hits else ""


def event_kind(e):
    return "事件" if len(e["timeline"]) >= 2 else "待改进反馈"


def event_overview_rows(issues, ev_w, comp_l2_rows):
    rows = []
    for i, e in enumerate(issues, 1):
        its = e["items"]
        rows.append([OV.sec_link(e.get("sec", "")) or str(i), e["title"], OV.rlinks(its) or "—", "三级" + ("·计分" if e["deduct"] else ""), its[0]["date"][5:],
                     "、".join(dict.fromkeys(x["platform"] for x in its)), "、".join(dict.fromkeys(ship_txt(x) for x in its)),
                     " / ".join(rating_txt(x) for x in sorted(its, key=lambda x: int(x["rid"][1:]) if x.get("rid") else 999)[:4])])
    for r in (ev_w.sort_values("risk_level").itertuples() if len(ev_w) else []):
        rows.append(["—", f"{r.category}—{r.subtype}（系统事件，{int(r.n_items)}条）", "—", LVN.get(int(r.risk_level), ""), str(r.first_date)[5:], str(r.platforms).replace("|", "、"),
                     SHORT(r.ship) or "—", "—"])
    for c in comp_l2_rows:
        rows.append([OV.sec_link(c.get("sec", "")) or "—", f"{c['brand']}·{c['subtype']}（竞品事件，{c['n_items']}条）", "—", LVN.get(c["risk_level"], ""), str(c["first_date"])[5:], c["platforms"].replace("|", "、"),
                     SHORT(c["ship"]) or "—", "—"])
    return rows


# ---------------------------------------------------------------- Word 正文
BODY_DISSAT, BODY_POS, BODY_HOT = 15, 8, 6


def render(D, V, out_dir, tmp):
    W, P = D.W, D.P
    A, B, C, K, M = V["A"], V["B"], V["C"], V["K"], V["M"]
    names, plat, brands, ships, themes = D.names, V["plat"], V["brands"], V["ships"], V["themes"]
    dissat, byid, cand, positives = V["dissat"], V["byid"], V["cand"], V["positives"]
    off = V["offsplit"]
    doc = Doc("世纪游轮舆情与竞品监测周报", f"监测周期 {CN(W.start)}—{CN2(W.end)}")
    doc.title("冠达世纪游轮  ·  品牌部", "世纪游轮舆情与竞品监测周报")
    plats_seen = [p for p in DA.PLATFORMS if p != "去哪儿" and (any(r["平台"] == p for r in plat) or p in V["ok_ch"])]
    upto = str(D.it.d.max().date()) if len(D.it) else W.end
    partial = dt.date.today().isoformat() <= W.end and upto < W.end
    doc.meta([("监测周期", f"{CN(W.start)}—{CN2(W.end)}" + (f"（截至{CN2(upto)}，本周未结束）" if partial else "（自然周，周一至周日）"), "对比上周", f"{CN(P.start)}—{CN2(P.end)}"),
              ("监测平台", "、".join(plats_seen) or "—", "出报日期", CN(dt.date.today())),
              ("主对标口径", "携程点评", "呈送", "品牌、市场、产品、船上服务、岸上运营、客服、销售")])

    # ======================= 报告摘要（2026-12-17 业主：摘要是完整内容的汇总，看完就知道大概情况；要分析和归因，不堆数字）
    order, at = V["order"], V["at"]
    social = V["comp_flag"]["社交媒体本周已采集"]
    doc.h1("报告摘要")
    for lab, txt in V["abstract"]:
        doc.para(txt, bold_lead=f"【{lab}】", size=10.5)

    # ======================= 一、舆情内容分析（核心：消费者在说什么）
    render_voices(doc, V, tmp)

    # ======================= 二、口碑评分与问题全景
    doc.h1("二、口碑评分与问题全景", anchor="S2")
    doc.h2("2.1  综合评分与变化原因", anchor="S2_1")
    if at.get("cause"):
        doc.para(at["cause"], size=10.5)
    p = CH.waterfall(tmp, A, B, at["deltas"])
    if p:
        doc.image(p)
        doc.fcap("综合评分变动（上周→四个维度的增减→本周）")
    doc.table(["维度", "权重", "本周得分", "上周得分", "对总分影响", "变动原因与涉及评论"], at["rows"], [1.6, 1.0, 1.9, 1.9, 1.7, 8.9], highlight="综合", size=7.6, left={5})
    doc.tcap("综合评分变动归因（对总分影响＝权重×（本周得分−上周得分）；评论层只解释均分变化，不折算总分）")
    if at["scenario"]:
        doc.para(at["scenario"] + "。", size=9.5, color="5C5854", first_line=0, bold_lead="情景对照：")
    doc.h2("2.2  不满与待改进全景", anchor="S2_2")
    if order:
        p = CH.topics(tmp, OV.topic_series(order))
        if p:
            doc.image(p)
            doc.fcap("不满与待改进按话题与层级分布")
        doc.table(["编号", "层级", "日期", "平台/船", "评分", "话题", "要点", "计分／回复", "详见"], OV.overview_rows(order),
                  [1.0, 1.7, 1.0, 2.1, 0.9, 2.3, 5.1, 2.0, 0.9], highlight="", size=7.4, center_from=9)
        doc.tcap(OV.overview_note(order))
    else:
        doc.para("本周复核未发现世纪负面或待改进反馈。")

    # ======================= 三、重点舆情事件详情
    doc.h1("三、重点舆情事件详情")
    issues = V["issues"]
    ov = event_overview_rows(issues, V["ev_w"], V["comp_l2_rows"])
    if ov:
        doc.table(["小节", "名称", "涉及编号", "等级", "首发", "平台", "船", "评分"], ov, [1.0, 5.0, 2.0, 1.4, 1.0, 1.6, 1.8, 3.2], highlight="", size=7.4)
        doc.tcap("本周重点舆情一览（同一子话题两条及以上为“事件”；“计分”为计入综合评分“本周风险”的事项；分类与分级见附录E）")
    else:
        doc.para("本周世纪无一级、二级事件，复核也未发现负面或待改进反馈。")
    cards, rest = V["cards"], V["rest"]
    n = 0
    for e in cards:
        n += 1
        its = e["items"]
        first = its[0]
        nodes = {x["id"]: node_label(x, first, its) for x in its}
        ota = [x for x in its if x["platform"] in DA.OTA]
        replied = [x for x in ota if x.get("reply")]
        th = event_theme(dict(e, timeline=[{"id": x["id"]} for x in its]), byid)
        h = V["hist"].get(th, {})
        doc.h2(f"3.{n}  {e['kind']}：{e['title']}（{'、'.join(sorted((x['rid'] for x in its if x.get('rid')), key=lambda r: int(r[1:])))}）", anchor=f"S3_{n}")
        cats = list(dict.fromkeys(x.get("大类") for x in its if x.get("大类")))
        tops = [th] if th else list(dict.fromkeys(x.get("子话题") for x in its if x.get("子话题") and x.get("子话题") != "其他"))[:1]
        last = its[-1]
        cat_line = f"{'、'.join(cats) or '—'}" + (f"—{'、'.join(tops)}" if tops else "") + f"；三级（{len(its)}条{'点评' if all(x['platform'] in DA.OTA for x in its) else '内容'}，" \
                   + ("计入本周风险扣分" if e["deduct"] else {2: "中分点评中的单条待改进反馈，不计入扣分", 3: "高分点评中的待改进意见，不计入扣分"}.get(
                       OV.tier_of(first), "社交媒体单条不满，不计入扣分") if first["platform"] in DA.OTA else "社交媒体单条不满，不计入扣分") + "）"
        state_line = f"本周{len(its)}条，首条{first['date'][5:]}、最近一条{last['date'][5:]}" + (f"；「{th}」近4周同类{h.get('近4周提及', 0)}条" if h else "") \
                     + (f"；商家已回复{len(replied)}条" if replied else ("；商家均未回复" if ota else ""))
        info = [["类别 / 等级", cat_line],
                ["首发", f"{first['date']}｜{first['platform']}·{ship_txt(first)}｜" + (f"{rating_txt(first)}｜{who_txt(first)}" if first["platform"] in DA.OTA else (first.get("account") or "用户"))],
                ["涉及范围", f"{len(its)}条；" + "、".join(f"{k}{v}条" for k, v in Counter(x['platform'] for x in its).items()) + "；船：" + "、".join(dict.fromkeys(ship_txt(x) for x in its))],
                ["传播与互动", "；".join(x for x in (
                    ("评分：" + "、".join(rating_txt(x) for x in its if x.get("rating") is not None)) if any(x.get("rating") is not None for x in its) else "",
                    f"点评有用数合计{sum(x.get('useful') or 0 for x in ota)}" if ota else "",
                    f"内容平台互动{sum(x['engagement'] for x in its if x['platform'] in DA.CONTENT):,}" if any(x['platform'] in DA.CONTENT for x in its) else "",
                    "采集范围内未见社交媒体转述" if not any(x['platform'] in DA.CONTENT for x in its) else "") if x)],
                ["年内同类反馈", (f"「{th}」话题年内携程提及{h.get('年内提及', 0)}条，其中低分{h.get('年内低分', 0)}条；近4周提及{h.get('近4周提及', 0)}条、低分{h.get('近4周低分', 0)}条") if h else "—"],
                ["商家/官方回应", (f"携程点评{len(ota)}条，商家已回复{len(replied)}条" if ota else "社交媒体内容，未见官方账号回复记录")
                                + (f"；回复摘要：「{DA.clip(replied[0]['reply'], 90)}」" if replied else "")],
                ["当前状态", state_line]]
        doc.table(["项目", "内容"], info, [3.0, 14.0], highlight="", size=8, center_from=9)
        doc.spacer(2)
        doc.quote("概述：", e["summary"])
        if e.get("merged"):
            doc.quote("同话题并入：", "；".join(f"{link(x['rid'], x['rid'])}（{x['date'][5:]} {x['platform']}·{ship_txt(x)} {rating_txt(x)}）{OV.point(x)}" for x in e["merged"])
                      + "（复核为同一话题，按规则并入本事件）")
        if len(its) >= 2:
            tl = [[link(x["rid"], x["rid"]) if x.get("rid") else "—", nodes.get(x["id"], "—"), x["date"][5:], f"{x['platform']}·{ship_txt(x)}", rating_txt(x),
                   f"「{DA.clip(x['text'], 160)}」", inter_txt(x)] for x in its]
            doc.table(["编号", "节点", "日期", "平台/船", "评分", "原文", "互动"], tl, [1.0, 1.3, 1.1, 2.2, 1.0, 8.8, 1.6], highlight="", size=7.6, center_from=9)
            doc.tcap(f"传播时间线")
        else:
            doc.quote("原文：", f"「{DA.clip(first['text'], 300)}」（{link(first['rid'], first['rid']) + '，' if first.get('rid') else ''}{first['platform']}·{ship_txt(first)}，{first['date']}，{rating_txt(first)}，{inter_txt(first)}）")
            if first.get("subs"):
                doc.quote("分项评分：", "，".join(f"{k.replace('邮轮', '')}{v:g}" for k, v in first["subs"].items()))
        cm = [c for x in its for c in x.get("comments", [])]
        if cm:
            if e.get("comments_view"):
                doc.quote("评论区观点：", e["comments_view"])
            doc.table(["日期", "平台", "点赞", "评论原文"], [[c["date"][5:], c["platform"], c["likes"], f"「{DA.clip(c['text'], 120)}」"] for c in sorted(cm, key=lambda c: -c["likes"])[:8]],
                      [1.4, 1.6, 1.2, 12.8], highlight="", size=7.6, center_from=9)
        if e.get("root"):
            doc.quote("不满指向：", e["root"])
        doc.quote("研判：", e["judge"])
    if rest:
        n += 1
        doc.h2(f"3.{n}  其他待改进反馈", anchor=f"S3_{n}")
        its_r = sorted([x for i in rest for x in i["items"]], key=lambda x: int(x["rid"][1:]) if x.get("rid") else 999)
        doc.table(["编号", "日期", "平台/船", "评分", "话题", "原文", "商家回复"],
                  [[link(x["rid"], x["rid"]) if x.get("rid") else "—", x["date"][5:], f"{x['platform']}·{ship_txt(x)}", rating_txt(x), x.get("话题") or "—",
                    f"「{DA.focus_clip(x['text'], 120, DA.DISSAT)}」", reply_txt(x, 30)] for x in its_r], [1.0, 1.0, 2.0, 0.9, 1.6, 8.1, 2.4], highlight="", size=7.2, center_from=9)
        doc.tcap("其他单条待改进反馈（多为高分点评中顺带提出的意见，不计入扣分）")
    for r in (V["ev_w"].sort_values("risk_level").itertuples() if len(V["ev_w"]) else []):
        n += 1
        doc.h2(f"3.{n}  {LVN.get(int(r.risk_level), '')}事件：{r.category}—{r.subtype}" + (f"（{SHORT(r.ship)}）" if r.ship else ""), anchor=f"S3_{n}")
        doc.table(["项目", "内容"], [["类别 / 等级", f"{r.category}—{r.subtype}；{LVN.get(int(r.risk_level), '')}"],
                                    ["涉及平台与条数", f"{str(r.platforms).replace('|', '、')}，{int(r.n_items)}条，合计互动{int(r.total_engagement or 0):,}"],
                                    ["首次/最近发布", f"{r.first_date} / {r.last_date}"], ["判定依据", DA.clip(str(r.risk_reasons), 160)],
                                    ["代表内容", f"「{DA.clip(str(r.rep_text), 200)}」（{r.rep_platform}，{r.rep_date}）"]], [3.0, 14.0], highlight="", size=8, center_from=9)
    for x in C["行业外溢"]:
        c = next((c for c in V["comp_l2_rows"] if c["event_id"] == x["event_id"]), None)
        if not c:
            continue
        n += 1
        who = c["ship"] if c["ship"] and c["ship"].startswith(c["brand"][:2]) else (f"{c['brand']}·{c['ship']}" if c["ship"] else c["brand"])
        doc.h2(f"3.{n}  竞品事件：{who}{c['subtype']}（{LVN.get(c['risk_level'], '')}）", anchor=f"S3_{n}")
        doc.table(["项目", "内容"], [["类别 / 等级", f"{c['category']}—{c['subtype']}；{LVN.get(c['risk_level'], '')}"],
                                    ["涉及平台与条数", f"{c['platforms'].replace('|', '、')}，{c['n_items']}条，合计互动{c['total_engagement']:,}"],
                                    ["首次/最近发布", f"{c['first_date']} / {c['last_date']}"], ["判定依据", DA.clip(c.get("reasons") or "—", 120)],
                                    ["代表内容", f"「{DA.focus_clip(c['rep_text'], 240)}」（{c['rep_platform']}，{c['rep_date']}）"]], [3.0, 14.0], highlight="", size=8, center_from=9)
        doc.quote("研判：", x["text"])

    # ======================= 三、重点评论
    doc.h1("四、重点评论")
    doc.h2("4.1  世纪负面与待改进评论", anchor="S4_1")
    if order:
        body = order[:BODY_DISSAT]
        rows = [[x["rid"], x["层级"], x["date"][5:], f"{x['platform']}{'评论' if x['type'] == '评论区' else ''}·{ship_txt(x)}", rating_txt(x), who_txt(x),
                 f"「{DA.clip(x['text'], 400)}」", reply_txt(x, 160)] for x in body]
        doc.table(["编号", "层级", "日期", "平台/船", "评分", "客群/房型", "原文", "商家回复"], rows, [0.9, 1.6, 0.9, 1.7, 0.9, 1.6, 7.0, 2.4], highlight="", size=7.0,
                  center_from=9, anchors=[x["rid"] for x in body])
        doc.tcap(f"世纪本周负面与待改进评论全文（复核确认共{len(order)}条，编号与1.2一致" + (f"；正文列R1—R{BODY_DISSAT}，其余见附录B" if len(order) > BODY_DISSAT else "") + "）")
    else:
        doc.para("本周复核未发现世纪负面或待改进评论。")
    doc.h2("4.2  世纪好评亮点", anchor="S4_2")
    pos = [x for x in positives if (x["platform"] in DA.OTA or not DA.is_official(x)) and len(DA.norm(x["text"])) >= 15]   # 过滤空泛短评
    if pos:
        doc.table(["日期", "平台", "船", "评分", "客群/房型", "原文"], [[x["date"][5:], x["platform"], ship_txt(x), rating_txt(x), who_txt(x), f"「{DA.clip(x['text'], 180)}」"]
                                                              for x in pos[:BODY_POS]], [1.0, 1.3, 1.3, 1.0, 2.2, 10.2], highlight="", size=7.2, center_from=9)
        doc.tcap(f"世纪本周好评亮点（员工点名、细节丰富与高“有用”数优先；不含官方账号发布；共{len(pos)}条候选" + ("，其余见附录B）" if len(pos) > BODY_POS else "）"))
    if V["staff"]:
        rows = []
        for s_ in V["staff"][:10]:
            its = [byid[i] for i in s_["ids"] if i in byid]
            if not its:
                continue
            q = next((x for x in its if s_["姓名"] in DA.norm(x["text"])), its[0])
            name = s_["姓名"] + (f"（原评亦作{'、'.join(s_['别名'])}）" if s_.get("别名") else "")
            rows.append([name, s_["岗位"] or "—", "、".join(dict.fromkeys(ship_txt(x) for x in its)), len(its), f"「{DA.name_clip(q['text'], s_['姓名'], 90)}」"])
        if rows:
            doc.table(["员工", "岗位", "船", "被点名次数", "代表原话"], rows, [1.6, 1.4, 2.0, 1.6, 10.4], highlight="", size=7.4, center_from=9)
            doc.tcap("本周被消费者点名表扬的员工（姓名与原文逐字核对）")
    doc.h2("4.3  社交媒体评论区", anchor="S4_3")
    hot = V["hot"]
    if hot:
        doc.table(["日期", "平台", "点赞", "评论原文"], [[x["date"][5:], x["platform"], x["likes"], f"「{DA.clip(x['text'], 170)}」"] for x in hot[:BODY_HOT]],
                  [1.2, 1.4, 1.1, 13.3], highlight="", size=7.4, center_from=9)
        doc.tcap(f"世纪相关帖子下点赞最高的评论（本周共{len(hot)}条" + (f"，正文列前{BODY_HOT}条，其余见附录B）" if len(hot) > BODY_HOT else "）"))
        if M["评论区说明"]:
            doc.para(M["评论区说明"])
    else:
        doc.para("本周世纪相关帖子下未采集到评论。" if social else "本周早于社交媒体监测，无评论区数据。", size=10, first_line=0)
    doc.h2("4.4  商家回复情况")
    rr = [[r["品牌"], r["携程点评"], f"{fmt(r['回复率'].get('本周'), 1)}%" if r["回复率"].get("本周") is not None else "—", r["回复率"].get("本周低分已回复", "—"),
           f"{fmt(r['回复率'].get('年内'), 1)}%" if r["回复率"].get("年内") is not None else "—"] for r in brands if r["年内点评"]]
    doc.table(["品牌", "本周携程点评", "本周回复率", "本周低分已回复/低分数", "年内回复率"], rr, [3.4, 2.8, 2.8, 4.2, 3.8], size=7.8)
    doc.tcap("携程点评商家回复情况")
    if M["商家回复说明"]:
        doc.para(M["商家回复说明"])
    voices = V["voices"]
    if voices:
        doc.h2("4.5  竞品代表原声")
        doc.table(["品牌", "类型", "日期", "船", "评分", "原文"], [[names.get(x["brand"], x["brand"]), x["类型"], x["date"][5:], ship_txt(x), rating_txt(x), f"「{DA.clip(x['text'], 170)}」"]
                                                         for x in voices[:16]], [1.8, 1.0, 1.0, 1.8, 1.0, 10.4], highlight="", size=7.2, center_from=9)
        doc.tcap("竞品本周代表点评（痛点：写出明确不满或评分低于3分的点评，按评分从低到高；亮点：5分、无不满且内容最具体的一条）")

    # ======================= 五、分船口碑与携程点评结构
    doc.h1("五、分船口碑与携程点评结构")
    doc.h2("5.1  分船口碑")
    sy = V["ship_y"]
    rows = [[r["船"], r["携程点评"], fmt(r["本周均分"]), r["低分"], fmt(r["上周均分"]), sy.get(r["船"], {}).get("年内点评", 0), fmt(sy.get(r["船"], {}).get("年内均分")),
             f"{fmt(sy.get(r['船'], {}).get('年内低分率'), 1)}%" if sy.get(r["船"], {}).get("年内低分率") is not None else "—", r["全平台提及"], M["分船要点"].get(r["船"], "") or ship_point(r["船"], V)]
            for r in ships if r["携程点评"] or r["全平台提及"] or r["上周点评"] or sy.get(r["船"], {}).get("年内点评")]
    doc.table(["船", "本周点评", "本周均分", "低分", "上周均分", "年内点评", "年内均分", "年内低分率", "全平台提及", "口碑要点"], rows,
              [2.2, 1.1, 1.1, 0.8, 1.1, 1.1, 1.1, 1.3, 1.2, 6.0], highlight="", size=7.4)
    doc.tcap("世纪分船口碑（携程；本周与年内）")
    if V["ship_subs"]:
        doc.table(["船", "点评"] + [k.replace("邮轮", "") for k in DA.SUBDIMS], [[r["船"], r["点评"]] + [fmt(r[k]) for k in DA.SUBDIMS] for r in V["ship_subs"]],
                  [2.4, 1.2] + [2.23] * 6, highlight="", size=7.8)
        doc.tcap("世纪分船携程分项评分（本周）")
    p = CH.ships(tmp, ships) if any(r["携程点评"] for r in ships) else None     # 本周各船都没有携程点评时不画（Gemini 复审：只剩上周灰柱）
    if p:
        doc.image(p)
        doc.fcap("世纪各船携程平均评分：本周与上周")
    if M["分船说明"]:
        doc.para(M["分船说明"])
    doc.h2("5.2  携程分项评分与五类不满")
    subs = [r for r in V["subs"] if r["点评"] >= 3]
    if subs:
        doc.table(["品牌", "点评"] + [k.replace("邮轮", "") for k in DA.SUBDIMS], [[r["品牌"], r["点评"]] + [fmt(r[k]) for k in DA.SUBDIMS] for r in subs],
                  [2.4, 1.2] + [2.23] * 6, size=7.8)
        doc.tcap("本周携程分项评分（5分制；点评不足3条的品牌不列）")
        if M["分项评分说明"]:
            doc.para(M["分项评分说明"])
    rc, prc = Counter(x.get("大类") for x in dissat), V["prev_hist"].get("review_cats", {})
    def _expl(c):
        its = [x for x in V["order"] if x.get("大类") == c]
        txt = "；".join(f"{x['rid']} {OV.brief(x, 14)}" for x in its[:3])
        return txt + (f"等{len(its)}条" if len(its) > 3 else "")
    expl = {c: _expl(c) for c in DA.CATS}
    rows = [[c, V["cats_w"].get(c, 0), rc.get(c, 0), V["cats_p"].get(c, 0), prc.get(c, 0) if prc else "—", expl.get(c) or "—"] for c in DA.CATS]
    rows.append(["合计", sum(V["cats_w"].values()), sum(rc.values()), sum(V["cats_p"].values()), sum(prc.values()) if prc else "—", "—"])
    doc.table(["类别", "本周系统归类", "本周复核", "上周系统归类", "上周复核", "本周问题"], rows, [1.8, 1.7, 1.5, 1.7, 1.5, 8.8], highlight="合计", size=8)
    doc.tcap("世纪五类负面分布（每条按一个主类计；分类标准见附录E）")
    if M["五类说明"]:
        doc.para(M["五类说明"])
    if V["tours"]:
        doc.h2("5.3  出游类型（携程）")
        doc.table(["出游类型", "点评", "占比", "均分", "低分"], [[t["出游类型"], t["点评"], f"{t['占比%']:.1f}%", fmt(t["均分"]), t["低分"]] for t in V["tours"]],
                  [4.0, 2.5, 2.5, 2.5, 2.5], highlight="", size=8)
        doc.tcap("世纪本周携程点评的出游类型")
        if M["出游类型说明"]:
            doc.para(M["出游类型说明"])

    # ======================= 六、竞品
    doc.h1("六、竞品动态与品牌对标", anchor="S6")
    rows = []
    for r in brands:
        rr = r["回复率"]
        star = "*" if r["key"] != DA.SELF and r["携程点评"] < 5 else ""
        rows.append([r["品牌"], f"{r['携程点评']}{star}", fmt(r["本周均分"]), r["低分点评"], fmt(r["上周均分"]),
                     f"{fmt(r['年内均分'])}/{fmt(r['年内低分占比'], 1)}%" if r["年内点评"] else "—", r["年内点评"],
                     f"{fmt(rr.get('年内'), 1)}%" if rr.get("年内") is not None else "—", f"{r['内容互动']:,}" if social else "未采集", K["竞品"].get(r["key"], {}).get("本周要点") or "—"])
    doc.table(["品牌", "本周点评", "本周均分", "低分点评", "上周均分", "年内均分/低分占比", "年内点评", "年内回复率", "内容互动", "本周要点"], rows,
              [1.9, 1.1, 1.1, 1.0, 1.1, 2.0, 1.1, 1.2, 1.3, 5.2], size=7.4)
    doc.tcap("世纪与10家竞品对标（携程为主口径；*本周点评少于5条，不参与周排名）")
    p = CH.brands(tmp, brands)
    if p:
        doc.image(p)
        doc.fcap("携程平均评分（年内与本周）与年内低分点评占比")
    if K["对标结论"]:
        doc.para(K["对标结论"], bold_lead="对标结论：")
    act = [r for r in brands if r["key"] in V["active"]]
    if act:
        doc.h2("6.1  重点竞品观察")
        for r in act:
            k = K["竞品"].get(r["key"], {})
            doc.h3(f"{r['品牌']}（携程{r['携程点评']}条" + (f"，平均{fmt(r['本周均分'])}分，低分点评{r['低分点评']}条" if r["携程点评"] else "") + (f"；内容互动{r['内容互动']:,}）" if social else "）"))
            pains = [x for x in V["voices"] if x.get("brand") == r["key"] and x["类型"] == "痛点"]
            if not k.get("高频吐槽") and pains:          # 模型那句被校验丢弃时，用本周痛点原文兜底
                k = dict(k, 高频吐槽="；".join(f"{x['date'][5:]} {OV.ship_of(x)} {rating_txt(x)}「{DA.focus_clip(x['text'], 60, DA.DISSAT)}」" for x in pains[:2]))
            if not any(k.get(x) for x in ("高频吐槽", "亮点与营销动作", "与世纪对比")):
                doc.para("本周材料较少，未见可归纳的吐槽或营销动作。", size=10, first_line=0)
                continue
            for lab, show in (("高频吐槽", "主要吐槽"), ("亮点与营销动作", "亮点与营销动作"), ("与世纪对比", "与世纪的事实对照")):
                if k.get(lab):
                    doc.quote(f"{show}  ", k[lab])
    rest = [r for r in brands if r["key"] != DA.SELF and r["key"] not in V["active"]]
    if rest:
        doc.h2("6.2  其余竞品速览")
        doc.table(["品牌", "本周点评", "本周均分", "年内点评", "年内均分", "年内低分占比", "内容条目"],
                  [[r["品牌"], r["携程点评"], fmt(r["本周均分"]), r["年内点评"], fmt(r["年内均分"]), f"{fmt(r['年内低分占比'], 1)}%" if r["年内低分占比"] is not None else "—", r["内容条目"] if social else "未采集"] for r in rest],
                  [3.0, 2.0, 2.0, 2.0, 2.0, 3.0, 3.0], highlight="", size=7.8)
        doc.tcap("本周点评不足5条且无低分、内容互动不在前3的竞品")
    if M["世纪营销动作"] and social:
        doc.h2("6.3  世纪本周官方内容与营销动作")
        doc.para(M["世纪营销动作"])

    # ======================= 附录
    appendix(doc, D, V)
    end = doc.d.add_paragraph()
    end.alignment = 1
    from style import text as _t
    _t(end, "—  报告结束  —", size=9, color="5C5854")
    path = os.path.join(out_dir, f"世纪游轮舆情与竞品监测周报_{W.start.replace('-', '')}_{W.end.replace('-', '')}.docx")
    return doc.save(path)



def render_voices(doc, V, tmp):
    """一、舆情内容分析：消费者、达人与媒体在各平台实际说了什么（议题＋研判＋原话），社交媒体内容与高互动帖子，评论区，消费者提问，官方内容的反响，最后是声量来源与热度。"""
    D, vm, V2, M = V["D"], V["vm"], V["V2"], V["M"]
    W, P = D.W, D.P
    social = V["comp_flag"]["社交媒体本周已采集"]
    byv = {x["id"]: x for x in vm["voices"]}
    rid_of = {x["item_id"]: x["rid"] for x in V["order"] if x.get("item_id")}
    doc.h1("一、舆情内容分析", anchor="S1")
    doc.para(OV.p_voice(vm, V2).replace("（详见" + link("S1", "第一章") + "）", ""), size=10.5)
    if V2.get("总评"):
        doc.para(V2["总评"], size=10.5, bold_lead="整体判断：")

    def src(x):
        who = "消费者" if x["platform"] in DA.OTA else (x.get("who") or "用户")
        s_ = f"{x['platform']}·{who}，{x['date'][5:]}"
        if x.get("rating") is not None:
            s_ += f"，{x['rating']:.1f}分"
        elif x.get("type") == "评论区":
            s_ += f"，点赞{x.get('likes', 0)}"
        elif x.get("engagement"):
            s_ += f"，互动{x['engagement']:,}"
        r = rid_of.get(x.get("item_id"))
        return s_ + (f"，{link(r, r)}" if r else "")

    k = 1
    doc.h2(f"1.{k}  本周主要议题", anchor="S1_1")
    ts = V2.get("议题") or []
    if ts:
        rows = []
        for i, t in enumerate(ts, 1):
            its = [byv[j] for j in t["ids"] if j in byv]
            rows.append([link(f"S1_1_{i}", t["名称"]), t.get("倾向") or "—", len(its), "、".join(f"{a}{b}" for a, b in Counter(x["platform"] for x in its).most_common()),
                         f"「{t['原话'][0]['text']}」" if t["原话"] else "—"])
        doc.table(["议题", "倾向", "条数", "平台", "代表原话"], rows, [3.0, 1.6, 1.0, 3.4, 8.0], highlight="", size=7.6, center_from=9, left={0, 3, 4})
        doc.tcap("本周世纪相关内容的主要议题（一条内容可涉及多个议题；不含官方账号发布）")
        for i, t in enumerate(ts, 1):
            its = [byv[j] for j in t["ids"] if j in byv]
            doc.h3(f"1.1.{i}  {t['名称']}（{len(its)}条）", anchor=f"S1_1_{i}")
            if t["概述"]:
                doc.para(t["概述"], size=10.5)
            for q in t["原话"]:
                doc.bullet(f"「{q['text']}」（{src(byv[q['id']])}）")
            if t.get("研判"):
                doc.quote("研判：", t["研判"])
    else:
        doc.para("本周可归纳的消费者内容较少，原文见第四章。" if vm["voices"] else "本周没有世纪相关的消费者内容。", size=10.5)

    posts = [x for x in vm["voices"] if x["platform"] in DA.CONTENT and x.get("type") == "内容"]
    if posts or V2.get("内容结构"):
        k += 1
        doc.h2(f"1.{k}  社交媒体内容与高互动帖子")
        if V2.get("内容结构"):
            doc.para(V2["内容结构"], size=10.5)
        top = sorted(posts, key=lambda x: -x["engagement"])[:10]
        if top:
            doc.table(["日期", "平台", "发布者", "内容", "互动"], [[x["date"][5:], x["platform"], x.get("who") or "用户", DA.clip(x["text"], 90), f"{x['engagement']:,}"] for x in top],
                      [1.1, 1.5, 1.8, 10.8, 1.8], highlight="", size=7.4, center_from=9, left={3})
            doc.tcap("世纪相关的非官方社交媒体内容（按互动排序）")
    if V2.get("评论区"):
        k += 1
        doc.h2(f"1.{k}  评论区在说什么")
        doc.para(V2["评论区"] + "（高赞评论原文见" + link("S4_3", "4.3") + "）", size=10.5)
    if V2.get("提问"):
        k += 1
        doc.h2(f"1.{k}  消费者在问什么")
        for q in V2["提问"]:
            x = byv[q["id"]]
            doc.bullet(f"「{DA.clip(x['text'], 70)}」（{src(x)}）", lead=f"【{q['问题']}】")
    its_ = V.get("search_int") or {}
    if its_:
        k += 1
        doc.h2(f"1.{k}  消费者在搜什么")
        for kw, ws in its_.items():
            doc.bullet("、".join(w["词"].replace(kw, "…" if w["词"] != kw else kw) + ("（新）" if w["新出现"] else "") for w in ws), lead=f"小红书搜“{kw}”时的联想词：")
        doc.para("联想词反映消费者在这个平台上的高频搜索组合（如路线、船名、价格、招聘），“（新）”为较上周新出现。", size=9.5, color="5C5854", first_line=0)
    if vm["official"]:
        k += 1
        doc.h2(f"1.{k}  官方内容与用户反应")
        if V2.get("官方反响"):
            doc.para(V2["官方反响"], size=10.5)
        doc.table(["日期", "平台", "官方内容", "互动", "用户评论"],
                  [[x["date"][5:], x["platform"], DA.clip(x["text"], 60), f"{x['engagement']:,}", "；".join(f"「{DA.clip(c['text'], 40)}」" for c in x["comments"][:2]) or "—"] for x in vm["official"][:8]],
                  [1.1, 1.5, 7.0, 1.4, 6.0], highlight="", size=7.4, center_from=9, left={2, 4})
        doc.tcap(f"世纪官方账号本周发布（共{vm['n_official']}条，按互动列前{min(8, len(vm['official']))}条）")

    # 声量来源与热度（辅助数据，放在内容分析之后）
    plat, off = V["plat"], V["offsplit"]
    k += 1
    doc.h2(f"1.{k}  声量来源与热度")
    if M["读数"]:
        doc.para(M["读数"], size=10.5)
    if plat:
        rows = []
        for r in plat:
            o = off["按平台"].get(r["平台"], {})
            it = f"{r['本周互动']:,}" + (f"（官方{o['官方互动']:,}）" if o.get("官方条数") else "")
            rows.append([r["平台"], r["本周条目"], r["内容评论"], r["正面"], r["中性"], r["负面"], it, r["上周条目"], r["上周互动"] if isinstance(r["上周互动"], str) else f"{r['上周互动']:,}"])
        sw = sum(r["本周条目"] for r in plat)
        tot = ["合计", sw, "—", sum(r["正面"] for r in plat), sum(r["中性"] for r in plat), sum(r["负面"] for r in plat),
               f"{sum(r['本周互动'] for r in plat):,}", sum(r["上周条目"] for r in plat), f"{sum(r['上周互动'] for r in plat):,}"]
        doc.table(["平台", "本周条目", "内容/评论", "正面", "中性", "负面", "本周互动", "上周条目", "上周互动"], rows + [tot],
                  [1.6, 1.3, 1.4, 1.1, 1.1, 1.1, 2.6, 1.3, 1.6], highlight="合计", size=7.6)
        doc.tcap("世纪分平台声量（情感为按文字的自动判断，确认的不满以2.2为准；互动括号内为官方账号部分）")
    if V["hotl"]:
        doc.table(["平台", "最高排名", "词条", "关联", "日期"], [[h["平台"], h["最高排名"], h["词条"], h["关联"], h["日期"][5:]] for h in V["hotl"]],
                  [2.6, 1.6, 8.0, 2.4, 2.4], highlight="", size=7.8)
        doc.tcap("本周命中的平台热榜")
    if V["idxw"]:
        doc.table(["关键词", "指标", "本周日均", "本周峰值", "上周日均"],
                  [[x["关键词"], x["指标"], f"{x['本周日均']:,.0f}", f"{x['本周峰值']:,.0f}", f"{x['上周日均']:,.0f}" if x["上周日均"] is not None else "—"] for x in V["idxw"]],
                  [3.4, 3.2, 3.2, 3.2, 3.2], highlight="", size=7.8)
        doc.tcap("抖音第三方热度（非抖音官方指数）")
    if V.get("xhsidx"):
        doc.table(["关键词", "小红书搜索指数·本周日均", "上周日均", "小红书新增笔记·本周日均", "上周日均"],
                  [[r["关键词"], fmt(r["搜索本周日均"]), fmt(r["搜索上周日均"]), fmt(r["笔记本周日均"]), fmt(r["笔记上周日均"])] for r in V["xhsidx"][:12]],
                  [3.2, 3.6, 2.4, 3.6, 2.4], highlight="世纪", size=7.6)
        doc.tcap("小红书关键词搜索热度（蒲公英口径；世纪与行业词、竞品品牌词对照）")
    if V.get("wbtop"):
        doc.table(["微博话题", "累计阅读", "累计讨论", "本周新增阅读"],
                  [[r["话题"], f"{r['阅读']:,}", f"{r['讨论']:,}", f"{r['本周新增阅读']:,}" if r["本周新增阅读"] is not None else "—"] for r in V["wbtop"]],
                  [7.0, 3.2, 3.2, 3.6], highlight="", size=7.6)
        doc.tcap("微博上与世纪游轮相关的话题（累计数，自话题创建起）")
    if M["热度说明"] and (V["hotl"] or V["idxw"] or V.get("xhsidx")):
        doc.para(M["热度说明"], size=10.5)


def appendix(doc, D, V):
    W = D.W
    A, B, brands, byid, C = V["A"], V["B"], V["brands"], V["byid"], V["C"]
    names = D.names
    doc.h1("附录")
    doc.h2("A. 各品牌本周与上周数据")
    rows = []
    for r in brands:
        other, other_p = r["条目"] - r["携程点评"] - r["内容条目"], r["上周条目"] - r["上周携程点评"] - r["上周内容条目"]
        rows.append([r["品牌"], f"{r['携程点评']}/{r['上周携程点评']}", f"{max(other, 0)}/{max(other_p, 0)}", f"{r['内容条目']}/{r['上周内容条目']}", f"{r['条目']}/{r['上周条目']}",
                     f"{r['负面']}/{r['上周负面']}", f"{r['互动']:,}/{r['上周互动']:,}", f"{fmt(r['本周均分'])}/{fmt(r['上周均分'])}", r["年内点评"]])
    doc.table(["品牌", "携程点评", "其他交易平台", "内容平台条目", "合计条目", "负面", "互动", "携程均分", "年内携程点评"], rows, [2.2, 1.6, 1.6, 1.9, 1.7, 1.4, 2.4, 2.2, 2.0], size=7.4)
    doc.caption(f"表A1  各品牌数据（本周/上周）。年内为{W.end[:4]}年1月1日至{CN2(W.end)}；合计＝携程＋其他交易平台＋内容平台")
    doc.h2("B. 评论底表")
    more = V["order"][BODY_DISSAT:]
    if more:
        doc.table(["编号", "层级", "日期", "平台/船", "评分", "原文", "商家回复"], [[x["rid"], x["层级"], x["date"][5:], f"{x['platform']}·{ship_txt(x)}", rating_txt(x),
                                                                     f"「{DA.clip(x['text'], 400)}」", reply_txt(x, 160)] for x in more],
                  [0.9, 1.4, 0.9, 1.8, 0.9, 8.6, 2.5], highlight="", size=7.0, center_from=9, anchors=[x["rid"] for x in more])
        doc.caption("表B1  正文未列出的世纪负面与待改进评论（编号接4.1）")
    pos = [x for x in V["positives"] if (x["platform"] in DA.OTA or not DA.is_official(x)) and len(DA.norm(x["text"])) >= 15][BODY_POS:]   # 与3.2同一筛选
    if pos:
        doc.table(["日期", "平台", "船", "评分", "原文"], [[x["date"][5:], x["platform"], ship_txt(x), rating_txt(x), f"「{DA.clip(x['text'], 200)}」"] for x in pos],
                  [1.0, 1.3, 1.3, 0.9, 12.5], highlight="", size=7.0, center_from=9)
        doc.caption("表B2  正文未列出的世纪好评亮点")
    if len(V["hot"]) > BODY_HOT:
        doc.table(["日期", "平台", "点赞", "评论原文"], [[x["date"][5:], x["platform"], x["likes"], f"「{DA.clip(x['text'], 200)}」"] for x in V["hot"][BODY_HOT:BODY_HOT + 40]],
                  [1.0, 1.3, 1.0, 13.7], highlight="", size=7.0, center_from=9)
        doc.caption("表B3  正文未列出的评论区评论" + (f"（按点赞列前40条，共{len(V['hot']) - BODY_HOT}条）" if len(V["hot"]) - BODY_HOT > 40 else ""))
    if not (more or pos or len(V["hot"]) > BODY_HOT):
        doc.para("本周正文已列出全部重点评论。", size=10, first_line=0)
    doc.h2("C. 本周事件明细")
    ev_all = DA.events_in(D, W, None, 3)
    rows = [["世纪", e["title"], e["kind"], "、".join(dict.fromkeys(x["platform"] for x in e["items"])), "、".join(dict.fromkeys(x.get("大类") or "—" for x in e["items"])),
             "三级" + ("·计分" if e["deduct"] else "")] for e in V["issues"]]
    if len(ev_all):
        for r in ev_all.sort_values(["risk_level", "last_date"]).itertuples():
            if r.brand == DA.SELF and int(r.risk_level) == 3:
                continue
            rows.append([names.get(r.brand, r.brand), f"{SHORT(r.ship) + '·' if r.ship else ''}{r.subtype}（{int(r.n_items)}条，{r.first_date[5:]}～{r.last_date[5:]}）", "系统事件",
                         str(r.platforms).replace("|", "、"), r.category, LVN.get(int(r.risk_level), "")])
            if len(rows) >= 40:
                break
    if rows:
        doc.table(["品牌", "名称", "类型", "平台", "类别", "等级"], rows, [1.8, 6.6, 1.6, 2.2, 2.6, 1.2], size=7.2)
        doc.caption("表C1  本周事件明细（世纪为复核合并后的事项；竞品为系统按“同品牌同问题”归并的事件）")
    # D 数据来源（2026-12-17 业主：附录只放数据来源与分类分级，不放评分公式、指标口径、归因方法）
    doc.h2("D. 数据来源与覆盖")
    doc.para("交易平台：携程44条长江游轮船舶页的公开点评（世纪8条船与10家竞品，含分项评分、出游类型、房型与商家回复）、同程公开点评；"
             "社交媒体：抖音、小红书、快手、微博、B站、知乎、视频号、微信公众号的关键词检索结果（品牌词、船名、行业词与风险词），以及相关帖子下的评论；平台热榜与抖音第三方热度。"
             + "本周覆盖：携程全量；" + ("社交媒体早于监测起始日" if not V["comp_flag"]["社交媒体本周已采集"] else
                                         ("社交媒体为检索回溯到的内容" if not V["comp_flag"]["社交媒体本周完整"] else "社交媒体连续监测"))
             + (f"，社交媒体监测自{CN(V['since'])}起" if V["since"] else "")
             + "。表格中“0”表示确认无记录，“—”表示无样本或不适用，“未采集”表示该周没有这类数据。",
             size=10, first_line=0)
    # E 分类与分级
    R = yaml.safe_load(open(os.path.join(S, "config", "risk_rules.yaml"), encoding="utf-8"))
    X = yaml.safe_load(open(os.path.join(S, "config", "taxonomy.yaml"), encoding="utf-8"))
    doc.h2("E. 分类与分级标准")
    doc.h3("E1  不满与待改进的分层、编号与话题")
    doc.table(["项目", "标准"], [
        ["低分差评", "携程等交易平台评分低于3.5分且复核确认有不满；社交媒体为负面内容（记“社媒负面”）"],
        ["中分不满", "评分3.5—4.4分且复核确认有不满；社交媒体非负面但写出不满的记“社媒不满”"],
        ["高分待改进", "评分4.5分及以上，整体满意，但写出了待改进之处"],
        ["编号 R1…Rn", "按层级、评分从低到高、日期先后统一编号；摘要、1.2、第三章、4.1、附录B同一编号"],
        ["话题", "每条只计一个主话题：属于事件的按事件话题，其余按复核给出的子话题；兼涉其他话题的注明“兼涉”"],
        ["事件 / 待改进反馈", "同一子话题两条及以上为“事件”，只有一条为“待改进反馈”；事件、低分差评与社媒负面计入“本周风险”，单条中分不满与高分待改进不计"],
        ["时间线节点", "首发＝本事项最早一条；同日新增／后续新增＝其后的独立点评；扩散＝社交媒体上的转述或跟帖"]],
        [3.2, 13.8], highlight="", size=7.8, center_from=9)
    doc.caption("表E1  不满与待改进的分层与编号")
    doc.h3("E2  五类负面")
    rows = [[c, "、".join((X["categories"].get(c) or {}).get("subtypes", {}).keys())] for c in ("重大风险", "交易纠纷", "行程履约", "服务投诉", "产品体验")]
    doc.table(["大类", "包含的问题类型"], rows, [2.6, 14.4], highlight="", size=7.8, center_from=9)
    doc.caption("表E2  五类负面（一条内容命中多类时，主类别按表中自上而下的优先级取）")
    doc.h3("E3  风险等级")
    lv = [["一级", "重大", "关联本品牌的游轮安全事故、食品安全、群体性投诉（命中即一级）；媒体曝光或维权曝光；单条负面传播量达一级阈值；评论区单条负面点赞≥2,000；点评有用≥100；同一问题7天内≥10条；72小时内≥3个平台出现同一事件；单日新增≥20条且达前7日日均10倍以上",
           "发现后15分钟内推送企业微信"],
          ["二级", "较高", "维权曝光、品牌声誉突发事件、实际体验与宣传不符、安全隐患与人身伤害等敏感类型；单条负面传播量达二级阈值；评论区单条负面点赞≥200；点评有用≥10；同一问题7天内≥3条；单日新增≥5条且达前7日日均3倍以上",
           "发现后2小时内推送"],
          ["三级", "一般", "其余负面内容，以及评分不低但文字写出不满的混合评价", "不单独推送，汇入日报与周报"]]
    doc.table(["等级", "程度", "判定条件", "推送"], lv, [1.2, 1.2, 11.6, 3.0], highlight="", size=7.6, center_from=9)
    doc.caption("表E3  风险等级判定。同一事件取各条内容中的最高等级；媒体发布的负面内容上调一级；新闻通稿、会议报道类内容降为三级")
    th = {k: v for k, v in (R.get("platform_thresholds") or {}).items() if k != "mafengwo"}
    lab = {"l2_engagement": "互动量", "l2_views": "播放/阅读", "l2_comments": "评论", "l2_shares": "转发", "l2_useful": "点评「有用」"}
    rows = [[v.get("name", k), "；".join(f"{lab[x]}≥{int(v[x]):,}" for x in lab if x in v),
             "；".join(f"{lab[x]}≥{int(v[x.replace('l2', 'l1')]):,}" for x in lab if x.replace("l2", "l1") in v)] for k, v in th.items()]
    doc.table(["平台", "达到二级（任一项）", "达到一级（任一项）"], rows, [3.0, 7.0, 7.0], highlight="", size=7.6, center_from=9)
    doc.caption("表E4  各平台单条负面内容的分级阈值")


# ---------------------------------------------------------------- 企业微信摘要
def render_md(D, A, B, order, abstract, ev_w):
    """手机上直接看到：结构化摘要四段，下面逐条列出全部不满与待改进（编号与 Word 一致）。"""
    W = D.W
    cap = []
    if A["total"] is not None:
        cap.append(f"综合评分 **{A['total_i']}** 分" + (f"（上周 {B['total_i']}）" if B["total"] is not None else ""))
    if A["m_now"] is not None:
        cap.append(f"携程 {A['n_now']} 条、均分 {A['m_now']:.2f}" + (f"（上周 {A['m_prev']:.2f}）" if A["m_prev"] is not None else ""))
    cap.append(f"不满与待改进 {len(order)} 条")
    if len(ev_w):
        cap.append(f'<font color="warning">一级、二级事件 {len(ev_w)} 项</font>')
    L = [f"## 世纪游轮舆情与竞品监测周报｜{CN2(W.start)}—{CN2(W.end)}", "> " + "｜".join(cap)]
    for lab, txt in abstract:
        L += ["", f"**【{lab}】**{plain(txt).replace('（逐条见2.2）', '（逐条见下）')}"]
    if order:
        L += ["", "**不满与待改进逐条**"]
        for t in dict.fromkeys(x["层级"] for x in order):
            its = [x for x in order if x["层级"] == t]
            L += [f"*{t}（{len(its)}条）*"]
            for x in its[:12]:
                reply = ("，已回复" if x.get("reply") else "，未回复") if x["platform"] in DA.OTA else ""
                L.append(f"- {x['rid']}｜{x['date'][5:]} {x['platform']}·{OV.ship_of(x)}" + (f" {x['rating']:.1f}分" if x.get("rating") is not None else "")
                         + f"｜{x['话题注']}：{OV.point(x)}" + ("（计分" + reply + "）" if x["deduct"] else (f"（{reply[1:]}）" if reply else "")))
            if len(its) > 12:
                L.append(f"- 另{len(its) - 12}条见 Word 附件")
    L += ["", "完整周报（评分归因、舆情内容分析、事件详情、评论全文与商家回复、分船与竞品对标）见下方 Word 附件；文中“见3.1”“见4.2”等为 Word 里的小节号，编号与本消息一致。"]
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--asof", default="", help="周日；默认最近一个已结束的周日")
    ap.add_argument("--no-ai", action="store_true")
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--md", action="store_true", help="同时打印企业微信摘要")
    a = ap.parse_args(argv)
    t = dt.date.today()
    asof = a.asof or (t - dt.timedelta(days=(t.weekday() + 1) % 7 or 7)).isoformat()
    r = build(asof, not a.no_ai, a.out)
    import brief_writer as BW
    e = BW.ENGINE
    print(f"[分析引擎] dsh 完成 {e['dsh']} 次，退回直连 {e['direct']} 次，失败 {e['failed']} 次 {e['last_error']}", file=sys.stderr)
    if r.get("gaps"):
        print("[数据缺口，只发运维群] " + r["gaps"], file=sys.stderr)
    print(r["docx"])
    if a.md:
        print(r["md"])


if __name__ == "__main__":
    main()
