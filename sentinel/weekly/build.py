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
import score as SC  # noqa: E402
from style import BURG, NAVY, Doc  # noqa: E402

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
        order = sorted(ranked, key=lambda r: (r[key] is None, -(r[key] or 0) if rev else (r[key] or 0)))
        for i, r in enumerate(order, 1):
            r[lab] = i
    wk_ranked = sorted([r for r in brand_rows_ai if r["携程点评"] >= 5 and r["本周均分"] is not None], key=lambda r: -r["本周均分"])
    for i, r in enumerate(wk_ranked, 1):
        r["本周均分排名（点评≥5条的品牌中，1为最高）"] = i
    comps = [r for r in brands if r["key"] != DA.SELF]
    top_content = {r["key"] for r in sorted(comps, key=lambda r: -r["内容互动"])[:3] if r["内容互动"] > 0}
    active = [r["key"] for r in comps if r["携程点评"] >= 5 or r["key"] in top_content or r["低分点评"] > 0 or any(c["brand"] == names.get(r["key"]) for c in comp_l2_rows)]
    K = NA.competitors(brand_rows_ai, material, comp_flag, [names.get(b, b) for b in active], subs) if ai else {"对标结论": "", "竞品": {}}
    voices = DA.enrich(D, DA.competitor_voices(D))

    # ------------------------------------------------------------ 总结
    intents = Counter((x.get("意图") or "其他", x["type"]) for x in cand if x["platform"] in DA.CONTENT and x.get("意图"))
    rev_cats = Counter(x.get("大类") for x in dissat)
    questions = [dict(id=x["id"], platform=x["platform"], text=x["text"][:120], 概括=x.get("概括", "")) for x in cand if x.get("判定") == "咨询"][:20]
    official = DA.self_official(D)
    hot = DA.hot_comments(D)
    texts = [x["text"] for x in cand + positives + official + hot]
    tq, sq = DA.theme_quotes(D), DA.ship_quotes(D)
    texts += [q["text"] for v in list(tq.values()) + list(sq.values()) for q in v]
    payload = dict(数据说明=comp_flag, 综合评分=dict(本周=A, 上周=B), 分平台=plat, 官方与非官方=offsplit, 子话题=themes, 子话题原话=tq, 分船=ships, 分船年内=ship_y,
                   分船原话=sq, 系统五类=dict(本周=cats_w, 上周=cats_p), 复核五类=dict(rev_cats),
                   复核问题=[dict(大类=x.get("大类"), 问题=x.get("问题"), 平台=x["platform"], 船=x.get("ship"), 评分=x.get("rating")) for x in dissat],
                   内容意图={f"{a}|{b}": n for (a, b), n in intents.items()}, 核心发现={k: C[k] for k in ("风险TOP3", "机会TOP3", "判断")},
                   事项=[dict(标题=i["title"], 类型=i["kind"], 条数=len(i["items"])) for i in issues], 竞品对标=K["对标结论"], 品牌对标表=brand_rows_ai,
                   分项评分=subs, 世纪分船分项评分=ship_subs, 出游类型=tours, 评论区热门评论=hot, 商家回复=replies, 热榜=hotl, 抖音热度=idxw,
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
    md = render_md(D, A, B, C, K, M, ev_w, dissat, issues)
    os.makedirs(HIST, exist_ok=True)
    json.dump(dict(week=[W.start, W.end], total=A["total_i"], L3=evw["L3"], issues=[dict(title=i["title"], kind=i["kind"], deduct=i["deduct"]) for i in issues],
                   risks=[r["title"] for r in C["风险TOP3"]], review_cats=dict(rev_cats), ctrip_avg=A["m_now"]),
              open(os.path.join(HIST, f"{W.end}.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return dict(docx=path, md=md, score=A, prev_score=B, issues=issues, ai=bool(rv or C["事项"] or M["一句话结论"]))



# ---------------------------------------------------------------- 事项：同一子话题两条及以上为“事件”；其余逐条为“待改进反馈”
def assemble_issues(C, dissat, byid, hist):
    """模型合并出的事项＋未被覆盖的每条不满（逐条“待改进反馈”），保证第二章覆盖全部复核不满（评审：曾“漏一重一”）。
    计入“本周风险”扣分的：事件（同一子话题两条及以上），或评分低于3.5分、社交媒体负面的单条反馈；
    高分点评里顺带提出的待改进意见照常呈现，不扣分（评审：8条全正面的一周因一句温和意见被扣8分）。"""
    out, covered = [], set()
    for e in C["事项"]:
        its = sorted([byid[t["id"]] for t in e["timeline"] if t["id"] in byid], key=lambda x: x["date"])
        if not its:
            continue
        covered |= {x["id"] for x in its}
        out.append(dict(e, items=its, kind="事件" if len(its) >= 2 else "待改进反馈", written=True))
    for x in sorted(dissat, key=lambda x: x["date"]):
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
        rows.append([str(i), e["title"], e["kind"], "三级" + ("·计分" if e["deduct"] else ""), its[0]["date"][5:], "、".join(dict.fromkeys(x["platform"] for x in its)),
                     "、".join(dict.fromkeys(ship_txt(x) for x in its)), f"{len(its)}条", " / ".join(rating_txt(x) for x in its[:4])])
    for r in (ev_w.sort_values("risk_level").itertuples() if len(ev_w) else []):
        rows.append([str(len(rows) + 1), f"{r.category}—{r.subtype}", "系统事件", LVN.get(int(r.risk_level), ""), str(r.first_date)[5:], str(r.platforms).replace("|", "、"),
                     SHORT(r.ship) or "—", f"{int(r.n_items)}条", "—"])
    for c in comp_l2_rows:
        rows.append([str(len(rows) + 1), f"{c['brand']}·{c['subtype']}", "竞品事件", LVN.get(c["risk_level"], ""), str(c["first_date"])[5:], c["platforms"].replace("|", "、"),
                     SHORT(c["ship"]) or "—", f"{c['n_items']}条", "—"])
    return rows


# ---------------------------------------------------------------- Word 正文
BODY_DISSAT, BODY_POS, BODY_HOT = 10, 8, 6


def render(D, V, out_dir, tmp):
    W, P = D.W, D.P
    A, B, C, K, M = V["A"], V["B"], V["C"], V["K"], V["M"]
    names, plat, brands, ships, themes = D.names, V["plat"], V["brands"], V["ships"], V["themes"]
    dissat, byid, cand, positives = V["dissat"], V["byid"], V["cand"], V["positives"]
    off = V["offsplit"]
    doc = Doc("世纪游轮舆情与竞品监测周报", f"监测周期 {CN(W.start)}—{CN2(W.end)}")
    doc.title("冠达世纪游轮  ·  品牌部", "世纪游轮舆情与竞品监测周报")
    plats_seen = [p for p in DA.PLATFORMS if p != "去哪儿" and (any(r["平台"] == p for r in plat) or p in V["ok_ch"])]
    doc.meta([("监测周期", f"{CN(W.start)}—{CN2(W.end)}（自然周，周一至周日）", "对比上周", f"{CN(P.start)}—{CN2(P.end)}"),
              ("监测平台", "、".join(plats_seen) or "—", "出报日期", CN(dt.date.today())),
              ("主对标口径", "携程点评（口径见附录D）", "呈送", "品牌、市场、产品、船上服务、岸上运营、客服、销售")])

    # ======================= 一、本周概览
    doc.h1("一、本周概览")
    doc.note("一句话结论：", headline(A, B, V, M))
    l12 = V["evw"]["L1"] + V["evw"]["L2"]
    sw = sum(r["本周条目"] for r in plat)
    social = V["comp_flag"]["社交媒体本周已采集"]
    cards = [[f"{A['total_i']} 分" if A["total"] is not None else "不出分", fmt(A["m_now"]) if A["m_now"] is not None else "—",
              f"{A['n_now']} 条", f"{len(dissat)} 条", f"{off['非官方互动']:,}" if social else "未采集", "无" if not l12 else f"{l12} 项"],
             [f"上周{B['total_i']}分" if B["total"] is not None else "上周不出分", f"上周{fmt(A['m_prev'])}；年内{fmt(A['star'])}",
              f"上周{A['n_prev']}条", "复核确认", f"官方发布另计{off['官方互动']:,}" if social else "本周早于社媒监测", f"三级事项{V['evw']['L3']}项"]]
    doc.table(["综合评分", "携程平均评分", "携程点评", "不满与待改进", "社媒用户互动", "一级、二级事项"], cards, [2.85] * 6, highlight="", center_from=0, size=8.6)
    if A["n_now"] < 15:
        doc.para(f"注：本周世纪携程点评{A['n_now']}条，样本较少，单条点评对周均分影响较大；年内均分{fmt(A['star'])}分可作基线。", size=9.5, color="5C5854", first_line=0)
    doc.image(CH.score(tmp, A, B))
    doc.fcap("综合评分构成（评分方法见附录D）")
    doc.para(score_reading(A, B, V["issues"], V["evw"]), bold_lead="评分变化：")
    doc.h2("1.1  分平台声量与情感（世纪）")
    if plat:
        rows = []
        for r in plat:
            o = off["按平台"].get(r["平台"], {})
            it = f"{r['本周互动']:,}" + (f"（官方{o['官方互动']:,}）" if o.get("官方条数") else "")
            rows.append([r["平台"], r["本周条目"], r["内容评论"], r["正面"], r["中性"], r["负面"], it, r["上周条目"], r["上周负面"], f"{r['上周互动']:,}",
                         M["平台说明"].get(r["平台"], "") or (f"均分{fmt(r.get('均分'))}" if r["平台"] == "携程" and r.get("均分") else "—")])
        tot = ["合计", sw, "—", sum(r["正面"] for r in plat), sum(r["中性"] for r in plat), sum(r["负面"] for r in plat),
               f"{sum(r['本周互动'] for r in plat):,}", sum(r["上周条目"] for r in plat), sum(r["上周负面"] for r in plat), f"{sum(r['上周互动'] for r in plat):,}", "—"]
        doc.table(["平台", "本周条目", "内容/评论", "正面", "中性", "负面", "本周互动", "上周条目", "上周负面", "上周互动", "说明"], rows + [tot],
                  [1.3, 1.1, 1.2, 0.9, 0.9, 0.9, 2.0, 1.1, 1.1, 1.3, 5.2], highlight="合计", size=7.6)
        doc.tcap(f"世纪分平台声量与情感。内容平台本周官方发布{off['官方条数']}条、互动{off['官方互动']:,}，非官方（用户、达人、媒体）{off['非官方条数']}条、互动{off['非官方互动']:,}"
                    if social else "世纪分平台声量与情感（本周早于社交媒体监测，只含交易平台点评）")
        p = CH.platforms(tmp, plat)
        if p:
            doc.image(p)
            doc.fcap("世纪分平台条目数与互动量")
    if M["读数"]:
        doc.para(M["读数"], bold_lead="读数：")
    if V["since"] and V["since"] > W.end and not social:
        doc.para(f"注：社交媒体自{CN(V['since'])}起监测，本周社交媒体未采集；本报告只含携程、同程点评（全量）。", size=9.5, color="5C5854", first_line=0)
    elif V["since"] and V["since"] > P.start:
        doc.para(f"注：社交媒体自{CN(V['since'])}起连续监测，此前各周只含检索回溯到的部分内容，社交媒体周度对比仅供参考；携程点评为全量。", size=9.5, color="5C5854", first_line=0)
    if V["hotl"] or V["idxw"]:
        doc.h2("1.2  热榜与搜索热度")
        if V["hotl"]:
            doc.table(["平台", "最高排名", "词条", "关联", "日期"], [[h["平台"], h["最高排名"], h["词条"], h["关联"], h["日期"][5:]] for h in V["hotl"]],
                      [2.6, 1.6, 8.0, 2.4, 2.4], highlight="", size=7.8)
        if V["idxw"]:
            doc.table(["关键词", "指标", "本周日均", "本周峰值", "上周日均", "本周有数天数"],
                      [[x["关键词"], x["指标"], f"{x['本周日均']:,.0f}", f"{x['本周峰值']:,.0f}", f"{x['上周日均']:,.0f}" if x["上周日均"] is not None else "—", x["本周天数"]] for x in V["idxw"]],
                      [3.0, 2.6, 2.6, 2.6, 2.6, 3.6], highlight="", size=7.8)
            doc.tcap("抖音第三方热度（非抖音官方指数）")
        if M["热度说明"]:
            doc.para(M["热度说明"])
    doc.h2("1.3  本周核心发现")
    if C["风险TOP3"]:
        rows = []
        for i, r in enumerate(C["风险TOP3"], 1):
            its = [byid[x] for x in r["ids"]]
            pf, sh = item_platform_ship(its)
            rows.append([str(i), r["title"], pf, sh, count_text(its), "\n".join(f"「{q['text']}」（{byid[q['id']]['platform']}" + (f"，{byid[q['id']]['rating']:g}分" if byid[q['id']].get('rating') is not None else "") + "）" for q in r["quotes"])])
        doc.table(["#", "问题", "平台", "船", "数量", "代表原话"], rows, [0.6, 3.6, 1.9, 1.6, 2.4, 6.9], highlight="", size=7.6)
        doc.tcap(f"本周问题（{len(C['风险TOP3'])}项）")
    else:
        doc.para("本周复核未发现世纪负面或待改进反馈。")
    if C["机会TOP3"]:
        rows = []
        for i, r in enumerate(C["机会TOP3"], 1):
            its = [byid[x] for x in r["ids"]]
            pf, sh = item_platform_ship(its)
            rows.append([str(i), r["title"], pf, sh, f"{len(its)}条", "\n".join(f"「{q['text']}」（{byid[q['id']]['platform']}）" for q in r["quotes"])])
        doc.table(["#", "亮点", "平台", "船", "数量", "代表原话"], rows, [0.6, 3.6, 1.9, 1.6, 1.6, 7.7], highlight="", size=7.6)
        doc.tcap(f"本周亮点（{len(C['机会TOP3'])}项）")
    if C["判断"]:
        doc.para(C["判断"], bold_lead="判断：")

    # ======================= 二、重点舆情事件详情
    doc.h1("二、重点舆情事件详情")
    issues = V["issues"]
    ov = event_overview_rows(issues, V["ev_w"], V["comp_l2_rows"])
    if ov:
        doc.table(["#", "名称", "类型", "等级", "首发", "平台", "船", "规模", "评分"], ov, [0.6, 4.6, 1.6, 1.3, 1.0, 1.6, 2.0, 1.1, 3.2], highlight="", size=7.4)
        doc.tcap("本周重点舆情一览（同一子话题两条及以上为“事件”；“计分”为计入综合评分“本周风险”的事项；标准见附录D、E）")
    else:
        doc.para("本周世纪无一级、二级事件，复核也未发现负面或待改进反馈。")
    cards = [i for i in issues if i["deduct"] or i.get("written")][:6]
    rest = [i for i in issues if i not in cards]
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
        doc.h2(f"2.{n}  {e['kind']}：{e['title']}")
        cats = list(dict.fromkeys(x.get("大类") for x in its if x.get("大类")))
        tops = [th] if th else list(dict.fromkeys(x.get("子话题") for x in its if x.get("子话题") and x.get("子话题") != "其他"))[:1]
        last = its[-1]
        cat_line = f"{'、'.join(cats) or '—'}" + (f"—{'、'.join(tops)}" if tops else "") + f"；三级（{len(its)}条{'点评' if all(x['platform'] in DA.OTA for x in its) else '内容'}，" \
                   + ("计入本周风险扣分" if e["deduct"] else "高分点评中的待改进意见，不计入扣分") + "）"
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
        if len(its) >= 2:
            tl = [[nodes.get(x["id"], "—"), x["date"][5:], f"{x['platform']}·{ship_txt(x)}", rating_txt(x), f"「{DA.clip(x['text'], 160)}」", inter_txt(x)] for x in its]
            doc.table(["节点", "日期", "平台/船", "评分", "原文", "互动"], tl, [1.3, 1.2, 2.3, 1.1, 9.5, 1.6], highlight="", size=7.6, center_from=9)
            doc.tcap(f"传播时间线")
        else:
            doc.quote("原文：", f"「{DA.clip(first['text'], 300)}」（{first['platform']}·{ship_txt(first)}，{first['date']}，{rating_txt(first)}，{inter_txt(first)}）")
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
        doc.h2(f"2.{n}  其他待改进反馈")
        doc.table(["日期", "平台", "船", "评分", "问题", "原文", "商家回复"],
                  [[x["date"][5:], x["platform"], ship_txt(x), rating_txt(x), x.get("问题") or x.get("子话题") or "—", f"「{DA.focus_clip(x['text'], 120, DA.DISSAT)}」", reply_txt(x, 30)]
                   for i in rest for x in i["items"]], [1.0, 1.2, 1.3, 1.0, 2.6, 7.6, 2.3], highlight="", size=7.2, center_from=9)
        doc.tcap("其他单条待改进反馈（多为高分点评中顺带提出的意见，不计入扣分）")
    for r in (V["ev_w"].sort_values("risk_level").itertuples() if len(V["ev_w"]) else []):
        n += 1
        doc.h2(f"2.{n}  {LVN.get(int(r.risk_level), '')}事件：{r.category}—{r.subtype}" + (f"（{SHORT(r.ship)}）" if r.ship else ""))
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
        doc.h2(f"2.{n}  竞品事件：{who}{c['subtype']}（{LVN.get(c['risk_level'], '')}）")
        doc.table(["项目", "内容"], [["类别 / 等级", f"{c['category']}—{c['subtype']}；{LVN.get(c['risk_level'], '')}"],
                                    ["涉及平台与条数", f"{c['platforms'].replace('|', '、')}，{c['n_items']}条，合计互动{c['total_engagement']:,}"],
                                    ["首次/最近发布", f"{c['first_date']} / {c['last_date']}"], ["判定依据", DA.clip(c.get("reasons") or "—", 120)],
                                    ["代表内容", f"「{DA.focus_clip(c['rep_text'], 240)}」（{c['rep_platform']}，{c['rep_date']}）"]], [3.0, 14.0], highlight="", size=8, center_from=9)
        doc.quote("研判：", x["text"])

    # ======================= 三、重点评论
    doc.h1("三、重点评论")
    doc.h2("3.1  世纪负面与待改进评论")
    srt = sorted(dissat, key=lambda x: (DA.CATS.index(x.get("大类")) if x.get("大类") in DA.CATS else 9, x.get("rating") if x.get("rating") is not None else 9, x["date"]))
    if srt:
        rows = [[x.get("大类") or "—", x["date"][5:], f"{x['platform']}{'评论' if x['type'] == '评论区' else ''}", ship_txt(x), rating_txt(x), who_txt(x),
                 f"「{DA.clip(x['text'], 170)}」", reply_txt(x)] for x in srt[:BODY_DISSAT]]
        doc.table(["类别", "日期", "平台", "船", "评分", "客群/房型", "原文", "商家回复"], rows, [1.4, 0.9, 1.2, 1.2, 0.9, 2.0, 7.3, 2.1], highlight="", size=7.0, center_from=9)
        doc.tcap(f"世纪本周负面与待改进评论（复核确认共{len(srt)}条" + (f"，正文列前{BODY_DISSAT}条，其余见附录B" if len(srt) > BODY_DISSAT else "") + "）")
    else:
        doc.para("本周复核未发现世纪负面或待改进评论。")
    doc.h2("3.2  世纪好评亮点")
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
    doc.h2("3.3  社交媒体评论区")
    hot = V["hot"]
    if hot:
        doc.table(["日期", "平台", "点赞", "评论原文", "情感"], [[x["date"][5:], x["platform"], x["likes"], f"「{DA.clip(x['text'], 170)}」", x["sentiment"] or "—"] for x in hot[:BODY_HOT]],
                  [1.2, 1.4, 1.1, 11.8, 1.5], highlight="", size=7.4, center_from=9)
        doc.tcap(f"世纪相关帖子下点赞最高的评论（共采集{len(hot)}条" + ("，其余见附录B）" if len(hot) > BODY_HOT else "）"))
        if M["评论区说明"]:
            doc.para(M["评论区说明"])
    else:
        doc.para("本周世纪相关帖子下未采集到评论。" if social else "本周早于社交媒体监测，无评论区数据。", size=10, first_line=0)
    doc.h2("3.4  商家回复情况")
    rr = [[r["品牌"], r["携程点评"], f"{fmt(r['回复率'].get('本周'), 1)}%" if r["回复率"].get("本周") is not None else "—", r["回复率"].get("本周低分已回复", "—"),
           f"{fmt(r['回复率'].get('年内'), 1)}%" if r["回复率"].get("年内") is not None else "—"] for r in brands if r["年内点评"]]
    doc.table(["品牌", "本周携程点评", "本周回复率", "本周低分已回复/低分数", "年内回复率"], rr, [3.4, 2.8, 2.8, 4.2, 3.8], size=7.8)
    doc.tcap("携程点评商家回复情况")
    if M["商家回复说明"]:
        doc.para(M["商家回复说明"])
    voices = V["voices"]
    if voices:
        doc.h2("3.5  竞品代表原声")
        doc.table(["品牌", "类型", "日期", "船", "评分", "原文"], [[names.get(x["brand"], x["brand"]), x["类型"], x["date"][5:], ship_txt(x), rating_txt(x), f"「{DA.clip(x['text'], 170)}」"]
                                                         for x in voices[:16]], [1.8, 1.0, 1.0, 1.8, 1.0, 10.4], highlight="", size=7.2, center_from=9)
        doc.tcap("竞品本周代表点评（痛点：低于4分；亮点：4.5分及以上且内容最具体的一条）")

    # ======================= 四、分船与消费者洞察
    doc.h1("四、分船与消费者洞察")
    doc.h2("4.1  分船口碑")
    sy = V["ship_y"]
    rows = [[r["船"], r["携程点评"], fmt(r["本周均分"]), r["低分"], fmt(r["上周均分"]), sy.get(r["船"], {}).get("年内点评", 0), fmt(sy.get(r["船"], {}).get("年内均分")),
             f"{fmt(sy.get(r['船'], {}).get('年内低分率'), 1)}%" if sy.get(r["船"], {}).get("年内低分率") is not None else "—", r["全平台提及"], M["分船要点"].get(r["船"], "") or "—"]
            for r in ships if r["携程点评"] or r["全平台提及"] or r["上周点评"] or sy.get(r["船"], {}).get("年内点评")]
    doc.table(["船", "本周点评", "本周均分", "低分", "上周均分", "年内点评", "年内均分", "年内低分率", "全平台提及", "口碑要点"], rows,
              [2.2, 1.1, 1.1, 0.8, 1.1, 1.1, 1.1, 1.3, 1.2, 6.0], highlight="", size=7.4)
    doc.tcap("世纪分船口碑（携程；本周与年内）")
    if V["ship_subs"]:
        doc.table(["船", "点评"] + [k.replace("邮轮", "") for k in DA.SUBDIMS], [[r["船"], r["点评"]] + [fmt(r[k]) for k in DA.SUBDIMS] for r in V["ship_subs"]],
                  [2.4, 1.2] + [2.23] * 6, highlight="", size=7.8)
        doc.tcap("世纪分船携程分项评分（本周）")
    p = CH.ships(tmp, ships)
    if p:
        doc.image(p)
        doc.fcap("世纪各船携程平均评分：本周与上周")
    if M["分船说明"]:
        doc.para(M["分船说明"])
    doc.h2("4.2  体验维度与五类不满")
    subs = [r for r in V["subs"] if r["点评"] >= 3]
    if subs:
        doc.table(["品牌", "点评"] + [k.replace("邮轮", "") for k in DA.SUBDIMS], [[r["品牌"], r["点评"]] + [fmt(r[k]) for k in DA.SUBDIMS] for r in subs],
                  [2.4, 1.2] + [2.23] * 6, size=7.8)
        doc.tcap("本周携程分项评分（5分制；点评不足3条的品牌不列）")
        if M["分项评分说明"]:
            doc.para(M["分项评分说明"])
    rc, prc = Counter(x.get("大类") for x in dissat), V["prev_hist"].get("review_cats", {})
    expl = {c: "；".join(dict.fromkeys(x.get("问题") for x in dissat if x.get("大类") == c and x.get("问题")))[:60] for c in DA.CATS}
    rows = [[c, V["cats_w"].get(c, 0), rc.get(c, 0), V["cats_p"].get(c, 0), prc.get(c, 0) if prc else "—", expl.get(c) or "—"] for c in DA.CATS]
    rows.append(["合计", sum(V["cats_w"].values()), sum(rc.values()), sum(V["cats_p"].values()), sum(prc.values()) if prc else "—", "—"])
    doc.table(["类别", "本周系统归类", "本周复核", "上周系统归类", "上周复核", "本周问题"], rows, [1.8, 1.7, 1.5, 1.7, 1.5, 8.8], highlight="合计", size=8)
    doc.tcap("世纪五类负面分布（每条按一个主类计；分类标准见附录E）")
    if M["五类说明"]:
        doc.para(M["五类说明"])
    if V["tours"]:
        doc.h2("4.3  出游类型")
        doc.table(["出游类型", "点评", "占比", "均分", "低分"], [[t["出游类型"], t["点评"], f"{t['占比%']:.1f}%", fmt(t["均分"]), t["低分"]] for t in V["tours"]],
                  [4.0, 2.5, 2.5, 2.5, 2.5], highlight="", size=8)
        doc.tcap("世纪本周携程点评的出游类型")
        if M["出游类型说明"]:
            doc.para(M["出游类型说明"])
    doc.h2("4.4  消费者关注话题")
    p = CH.themes(tmp, [dict(r, 上周含不满=0) for r in themes])
    if p:
        doc.image(p)
        doc.fcap("世纪本周子话题提及数与复核确认的不满数（不含官方账号发布）")
    rows = [[r["子话题"], r["本周提及"], r["含不满"], r["上周提及"], r["行业内容平台提及"] if social else "未采集", M["子话题要点"].get(r["子话题"], "") or "—"] for r in themes if r["本周提及"] or r["上周提及"]]
    doc.table(["子话题", "本周提及", "复核不满", "上周提及", "行业内容平台提及", "要点"], rows, [2.8, 1.3, 1.3, 1.3, 1.9, 8.4], highlight="", size=7.8)
    doc.tcap("子话题明细（一条可归入多个话题；只统计消费者、达人与媒体内容）")
    if M["子话题说明"]:
        doc.para(M["子话题说明"])
    it = Counter((x.get("意图"), x["type"]) for x in cand if x["platform"] in DA.CONTENT and x.get("意图"))
    if it:
        doc.h2("4.5  内容平台关注点")
        rows = []
        for intent in ("攻略/选购", "种草/体验分享", "咨询提问", "吐槽/不满", "其他", "官方发布"):
            a, b = it.get((intent, "内容"), 0), it.get((intent, "评论区"), 0)
            if a or b:
                ex = sorted([x for x in cand if x.get("意图") == intent and x["platform"] in DA.CONTENT], key=lambda x: -x["engagement"])[:2]
                rows.append([intent, a, b, "；".join(f"「{DA.clip(x['text'], 40)}」（{x['platform']}）" for x in ex)])
        doc.table(["类型", "内容条数", "评论条数", "代表内容"], rows, [2.4, 1.5, 1.5, 11.6], highlight="", size=7.8)
        doc.tcap("世纪内容平台本周内容与评论的意图分布（官方发布单列）")
        if M["意图说明"]:
            doc.para(M["意图说明"])

    # ======================= 五、竞品
    doc.h1("五、竞品动态与品牌对标")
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
        doc.h2("5.1  重点竞品观察")
        for r in act:
            k = K["竞品"].get(r["key"], {})
            doc.h3(f"{r['品牌']}（携程{r['携程点评']}条" + (f"，平均{fmt(r['本周均分'])}分，低分点评{r['低分点评']}条" if r["携程点评"] else "") + (f"；内容互动{r['内容互动']:,}）" if social else "）"))
            if not any(k.get(x) for x in ("高频吐槽", "亮点与营销动作", "与世纪对比")):
                doc.para("本周材料较少，未见可归纳的吐槽或营销动作。", size=10, first_line=0)
                continue
            for lab, show in (("高频吐槽", "主要吐槽"), ("亮点与营销动作", "亮点与营销动作"), ("与世纪对比", "与世纪的事实对照")):
                if k.get(lab):
                    doc.quote(f"{show}  ", k[lab])
    rest = [r for r in brands if r["key"] != DA.SELF and r["key"] not in V["active"]]
    if rest:
        doc.h2("5.2  其余竞品速览")
        doc.table(["品牌", "本周点评", "本周均分", "年内点评", "年内均分", "年内低分占比", "内容条目"],
                  [[r["品牌"], r["携程点评"], fmt(r["本周均分"]), r["年内点评"], fmt(r["年内均分"]), f"{fmt(r['年内低分占比'], 1)}%" if r["年内低分占比"] is not None else "—", r["内容条目"] if social else "未采集"] for r in rest],
                  [3.0, 2.0, 2.0, 2.0, 2.0, 3.0, 3.0], highlight="", size=7.8)
        doc.tcap("本周点评不足5条且无低分、内容互动不在前3的竞品")
    if M["世纪营销动作"] and social:
        doc.h2("5.3  世纪本周官方内容与营销动作")
        doc.para(M["世纪营销动作"])

    # ======================= 附录
    appendix(doc, D, V)
    end = doc.d.add_paragraph()
    end.alignment = 1
    from style import text as _t
    _t(end, "—  报告结束  —", size=9, color="5C5854")
    path = os.path.join(out_dir, f"世纪游轮舆情与竞品监测周报_{W.start.replace('-', '')}_{W.end.replace('-', '')}.docx")
    return doc.save(path)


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
    srt = sorted(V["dissat"], key=lambda x: x["date"])
    more = srt[BODY_DISSAT:] if len(srt) > BODY_DISSAT else []
    if more:
        doc.table(["日期", "平台", "船", "评分", "类别", "原文", "商家回复"], [[x["date"][5:], x["platform"], ship_txt(x), rating_txt(x), x.get("大类") or "—", f"「{DA.clip(x['text'], 200)}」", reply_txt(x)]
                                                         for x in more], [1.0, 1.3, 1.3, 0.9, 1.6, 8.8, 2.1], highlight="", size=7.0, center_from=9)
        doc.caption("表B1  正文未列出的世纪负面与待改进评论")
    pos = [x for x in V["positives"] if x["platform"] in DA.OTA or not DA.is_official(x)][BODY_POS:]
    if pos:
        doc.table(["日期", "平台", "船", "评分", "原文"], [[x["date"][5:], x["platform"], ship_txt(x), rating_txt(x), f"「{DA.clip(x['text'], 200)}」"] for x in pos],
                  [1.0, 1.3, 1.3, 0.9, 12.5], highlight="", size=7.0, center_from=9)
        doc.caption("表B2  正文未列出的世纪好评亮点")
    if len(V["hot"]) > BODY_HOT:
        doc.table(["日期", "平台", "点赞", "评论原文"], [[x["date"][5:], x["platform"], x["likes"], f"「{DA.clip(x['text'], 200)}」"] for x in V["hot"][BODY_HOT:]],
                  [1.0, 1.3, 1.0, 13.7], highlight="", size=7.0, center_from=9)
        doc.caption("表B3  正文未列出的评论区评论")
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
    # D 口径
    doc.h2("D. 数据口径与评分方法")
    doc.h3("D1  数据来源与覆盖")
    ok = V["ok_ch"]
    doc.para("携程：44条长江游轮船舶页公开点评（世纪8条船与10家竞品），含分项评分、出游类型、房型、照片数与商家回复，年内全量；同程：公开点评；"
             "社交媒体：抖音、小红书、快手、微博、B站、知乎、视频号、微信公众号的关键词检索结果，以及命中品牌或风险的帖子下的一级评论；平台热榜与抖音第三方热度。"
             + "本周覆盖：携程全量；" + ("社交媒体未采集（早于监测起始日）" if not V["comp_flag"]["社交媒体本周已采集"] else
                                         ("社交媒体为检索回溯到的部分内容" if not V["comp_flag"]["社交媒体本周完整"] else "社交媒体连续监测"))
             + (f"，社交媒体监测自{CN(V['since'])}起。" if V["since"] else "。")
             + "去哪儿只采集产品与价格，不含点评；飞猪、美团、大众点评待账号开通后接入。表格中“0”表示确认无记录，“—”表示无样本或不适用，“未采集”表示该周没有这类数据。", size=10, first_line=0)
    doc.h3("D2  指标口径")
    doc.table(["指标", "怎么算"], [
        ["条目", "内容与评论的条数；携程等交易平台为点评条数"],
        ["携程点评、平均评分", "同一品牌、同一船、正文前60字相同的点评只计1条，再对评分取平均（5分制，保留两位小数，四舍五入）"],
        ["低分点评", "评分低于3.5分的点评（全报告统一）"],
        ["年内平均评分 / 低分占比", "当年1月1日至本周最后一天的全部携程点评：平均评分；低分点评占比"],
        ["互动量", "内容平台＝点赞＋评论＋转发/分享＋收藏；交易平台＝点评被点「有用」的次数；两者不相加比较"],
        ["官方与非官方", "按发布账号类型区分：官方账号发布单列；用户、达人、媒体为非官方"],
        ["正面/中性/负面", "交易平台点评按评分与文字判断（低于3分为负面；3分看文字；4分及以上默认正面，文字明显不满时降为中性或负面）；内容平台按文字判断，纯提问判中性"],
        ["复核", "对世纪本周负面、低分、命中问题类别或含不满词的点评，以及全部内容平台条目，逐条判断确有不满、咨询、误判、正面或中性"],
        ["事件 / 待改进反馈", "复核后按同一子话题合并：两条及以上为“事件”，只有一条为“待改进反馈”；事件和低分（低于3.5分）、社交媒体负面的单条反馈计入“本周风险”扣分"],
        ["时间线节点", "首发＝本事项最早一条；同日新增／后续新增＝其后的独立点评；扩散＝社交媒体上的转述或跟帖"],
        ["年内同类反馈", "当年世纪携程点评中提到同一子话题的条数及其中低分条数；近4周同口径"],
        ["复核不满（子话题）", "复核确认有不满的条目中提到该话题的条数；子话题提及只统计非官方内容，一条可归入多个话题"],
        ["分项评分", "携程六项分项评分（邮轮服务、邮轮餐饮、邮轮住宿、邮轮玩乐、岸上活动、岸上导游）按品牌或船取平均；不足3条不列"],
        ["商家回复率", "携程点评中有商家回复的比例"],
        ["员工点名", "消费者在点评或评论中点名表扬的员工；姓名与原文逐字核对"]], [4.0, 13.0], highlight="", size=7.6, center_from=9)
    doc.caption("表D1  指标口径")
    doc.h3("D3  综合评分方法")
    doc.table(["维度", "权重", "本周得分", "上周得分", "怎么算"], SC.table(A, B), [1.7, 1.1, 1.8, 1.8, 10.6], highlight="", size=7.6)
    doc.caption("表D2  综合评分计算（本周与上周）")
    for t in ("综合评分是跟踪世纪口碑是否稳定、本周有无新问题的内部管理分，满分100，四项得分按权重相加后四舍五入取整。",
              "口碑基础＝(星级映射＋低分占比映射)/2；星级映射＝60＋40×(年内携程平均评分−4)；低分占比映射＝100−6×年内低分点评占比(%)；年内有效点评少于30条不出分。",
              "本周风险＝100−40×一级事件数−20×二级事件数−8×计分的三级风险事项数，最低0分。计分的三级事项＝同一子话题两条及以上的“事件”，或评分低于3.5分、社交媒体负面的单条反馈；高分点评中顺带提出的待改进意见照常列出，不计分。",
              "周度变化＝90＋(本周携程平均评分−上周)÷0.10×8，限定0—100；本周或上周有效点评少于5条、或本周携程未采到时不出分。",
              "相对位置：年内携程平均评分与低分点评占比在名单品牌（年内点评不少于30条）中的排位；两项都在前2名为第一阵营95分，都在前4名为第二阵营85分，其余75分。",
              "任一项不出分时综合评分不出分，并在正文说明原因。"):
        doc.bullet(t)
    # E 分类与分级
    R = yaml.safe_load(open(os.path.join(S, "config", "risk_rules.yaml"), encoding="utf-8"))
    X = yaml.safe_load(open(os.path.join(S, "config", "taxonomy.yaml"), encoding="utf-8"))
    doc.h2("E. 分类与分级标准")
    doc.h3("E1  五类负面")
    rows = [[c, "、".join((X["categories"].get(c) or {}).get("subtypes", {}).keys())] for c in ("重大风险", "交易纠纷", "行程履约", "服务投诉", "产品体验")]
    doc.table(["大类", "包含的问题类型"], rows, [2.6, 14.4], highlight="", size=7.8, center_from=9)
    doc.caption("表E1  五类负面（一条内容命中多类时，主类别按表中自上而下的优先级取）")
    doc.h3("E2  风险等级")
    lv = [["一级", "重大", "关联本品牌的游轮安全事故、食品安全、群体性投诉（命中即一级）；媒体曝光或维权曝光；单条负面传播量达一级阈值；评论区单条负面点赞≥2,000；点评有用≥100；同一问题7天内≥10条；72小时内≥3个平台出现同一事件；单日新增≥20条且达前7日日均10倍以上",
           "发现后15分钟内推送企业微信"],
          ["二级", "较高", "维权曝光、品牌声誉突发事件、实际体验与宣传不符、安全隐患与人身伤害等敏感类型；单条负面传播量达二级阈值；评论区单条负面点赞≥200；点评有用≥10；同一问题7天内≥3条；单日新增≥5条且达前7日日均3倍以上",
           "发现后2小时内推送"],
          ["三级", "一般", "其余负面内容，以及评分不低但文字写出不满的混合评价", "不单独推送，汇入日报与周报"]]
    doc.table(["等级", "程度", "判定条件", "推送"], lv, [1.2, 1.2, 11.6, 3.0], highlight="", size=7.6, center_from=9)
    doc.caption("表E2  风险等级判定。同一事件取各条内容中的最高等级；媒体发布的负面内容上调一级；新闻通稿、会议报道类内容降为三级")
    th = {k: v for k, v in (R.get("platform_thresholds") or {}).items() if k != "mafengwo"}
    lab = {"l2_engagement": "互动量", "l2_views": "播放/阅读", "l2_comments": "评论", "l2_shares": "转发", "l2_useful": "点评「有用」"}
    rows = [[v.get("name", k), "；".join(f"{lab[x]}≥{int(v[x]):,}" for x in lab if x in v),
             "；".join(f"{lab[x]}≥{int(v[x.replace('l2', 'l1')]):,}" for x in lab if x.replace("l2", "l1") in v)] for k, v in th.items()]
    doc.table(["平台", "达到二级（任一项）", "达到一级（任一项）"], rows, [3.0, 7.0, 7.0], highlight="", size=7.6, center_from=9)
    doc.caption("表E3  各平台单条负面内容的分级阈值")


def score_reading(A, B, issues, evw):
    """评分变化：按权重拆分本周与上周的分差来自哪几项（由评分数字计算，不交给模型写）。"""
    if A["total"] is None:
        return "本周综合评分不出分：" + "；".join(A["reasons"]) + "。"
    s = f"本周{A['total_i']}分"
    if B["total"] is None:
        return s + "；上周不出分（" + "；".join(B["reasons"]) + "），本周不做比较。"
    d = A["total"] - B["total"]
    s += f"，比上周{B['total_i']}分{'低' if d < 0 else '高' if d > 0 else '持平'}" + (f"{abs(A['total_i'] - B['total_i'])}分" if d and A["total_i"] != B["total_i"] else "")
    parts = []
    for name, k, w in (("口碑基础", "base", 0.4), ("本周风险", "risk", 0.25), ("周度变化", "s_chg", 0.15), ("相对位置", "rel", 0.2)):
        if A[k] is None or B[k] is None:
            continue
        x = (A[k] - B[k]) * w
        if abs(x) < 0.05:
            continue
        ded = [i["title"] for i in issues if i["deduct"]]
        why = {"本周风险": f"本周一级{evw['L1']}、二级{evw['L2']}项，计分的三级风险事项{evw['L3']}项" + (f"（{'、'.join(ded)}）" if ded else ""),
               "周度变化": f"携程本周平均评分{A['m_now']:.2f}，上周{A['m_prev']:.2f}" if A["m_now"] is not None and A["m_prev"] is not None else "",
               "口碑基础": f"年内携程平均评分{A['star']:.2f}、低分占比{A['low']:.1f}%" if A["star"] is not None else "",
               "相对位置": f"本周属{A['tier']}"}[name]
        parts.append(f"「{name}」{'减少' if x < 0 else '增加'}{abs(x):.1f}分——{why}")
    return s + ("：" + "；".join(parts) + "。" if parts else "，各项变化都很小。")


def headline(A, B, V, M):
    """数字部分由程序写（评审：模型曾把年内均分写成综合评分）；口碑判断与主要问题由模型写，下降时不许用“平稳”。"""
    parts = []
    if A["total"] is not None:
        d = A["total_i"] - B["total_i"] if B["total"] is not None else None
        parts.append(f"本周综合评分{A['total_i']}分" + ("" if d is None else f"（上周{B['total_i']}分，" + ("持平" if d == 0 else f"{'上升' if d > 0 else '下降'}{abs(d)}分") + "）"))
    if A["m_now"] is not None:
        parts.append(f"携程点评{A['n_now']}条、均分{A['m_now']:.2f}" + (f"（上周{A['m_prev']:.2f}）" if A["m_prev"] is not None else ""))
    issues = V["issues"]
    parts.append(f"复核确认负面与待改进反馈{len(V['dissat'])}条" + (f"，其中计分事项{sum(i['deduct'] for i in issues)}项" if issues else ""))
    judge = M.get("一句话结论") or ""
    down = (A["total"] is not None and B["total"] is not None and A["total_i"] - B["total_i"] <= -5) or \
           (A["m_now"] is not None and A["m_prev"] is not None and A["m_now"] - A["m_prev"] <= -0.1)
    if down and re.search(r"平稳|稳定|微降|总体正面", judge):
        judge = ""
    if not judge and issues:
        judge = "主要问题：" + "；".join(i["title"] for i in issues[:3])
    return "；".join(parts) + "。" + (judge.rstrip("。") + "。" if judge else "")


def fallback_headline(A, B, V):
    s = f"世纪本周携程点评{A['n_now']}条" + (f"、平均{A['m_now']:.2f}分（上周{A['m_prev']:.2f}分）" if A["m_now"] is not None and A["m_prev"] is not None else "")
    s += f"；复核确认的三级风险事项{V['evw']['L3']}项，一级、二级事项{V['evw']['L1'] + V['evw']['L2']}项"
    if A["total"] is not None:
        s += f"；综合评分{A['total_i']}分" + (f"（上周{B['total_i']}分）" if B["total"] is not None else "")
    return s + "。"


# ---------------------------------------------------------------- 企业微信摘要
def render_md(D, A, B, C, K, M, ev_w, dissat, issues):
    W = D.W
    l12 = int(len(ev_w))
    cap = []
    if A["total"] is not None:
        cap.append(f"综合评分 **{A['total_i']}** 分" + (f"（上周 {B['total_i']}）" if B["total"] is not None else ""))
    if A["m_now"] is not None:
        cap.append(f"携程本周均分 {A['m_now']:.2f}" + (f"（上周 {A['m_prev']:.2f}）" if A["m_prev"] is not None else ""))
    cap.append(f"复核确认的不满 {len(dissat)} 条")
    cap.append("一级、二级事项 " + (f'<font color="warning">{l12}</font>' if l12 else "0") + " 项")
    L = [f"## 世纪游轮舆情与竞品监测周报｜{CN2(W.start)}—{CN2(W.end)}", "> " + "｜".join(cap)]
    if M["一句话结论"]:
        L += ["", f"**一句话结论**：{M['一句话结论']}"]
    if issues:
        L += ["", "**重点舆情**"] + [f"{i}. {e['kind']}：{e['title']}（{len(e['items'])}条，{'、'.join(dict.fromkeys(x['platform'] for x in e['items']))}）"
                                    for i, e in enumerate(issues[:5], 1)]
    elif C["风险TOP3"]:
        L += ["", "**本周问题**"] + [f"{i}. {r['title']}" for i, r in enumerate(C["风险TOP3"], 1)]
    if C["机会TOP3"]:
        L += ["", "**亮点**"] + [f"{i}. {r['title']}" for i, r in enumerate(C["机会TOP3"], 1)]
    if K["对标结论"]:
        L += ["", f"**竞品对标**：{K['对标结论']}"]
    L += ["", "完整周报（重点舆情详情、重点评论与商家回复、分船与消费者洞察、竞品对标）见下方 Word 附件。"]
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
    print(r["docx"])
    if a.md:
        print(r["md"])


if __name__ == "__main__":
    main()
