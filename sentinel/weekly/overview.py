"""周报开头三件事：报告摘要、综合评分变动归因、不满与待改进一览（2026-12-17 业主意见 + Gemini 讨论，见 research/weekly_reviews/round3）。

业主原话：分数比上周下调了多少、是哪些评论导致的；10 条中差评分别是什么、聚焦在哪些点上；先写一个像论文摘要的摘要，
下面一定要对应上解释，不然找这 10 条要翻很久。

做法：
- 不满与待改进按严重度分三层（低分差评 <3.5 / 中分不满 3.5–4.4 / 高分待改进 ≥4.5；社交媒体按负面与否），
  全文统一编号 R1…Rn（层级 → 评分升序 → 日期），摘要、归因表、一览表、第二章、3.1、附录 B 用同一编号，Word 里点编号可跳转。
- 评分变动只在维度层折算综合评分（权重×维度得分之差，四项相加等于精确总分变化）；评论层只解释“周均分”“年内均分/低分占比”的变化，
  用精确可加的分解（见 attrib.py），不把单条评论折算成综合评分的分数（周度变化与上周基数、0–100 上下限有关，折算会误导）。
- 摘要四段【核心结论】【变动归因】【问题聚焦】【亮点与对标】全部由程序按数据写，不交给模型，数字与编号不会对不上。
"""
from __future__ import annotations

import re
from collections import Counter

import attrib as AT
import data as DA
from style import link

TIER_OTA = {1: "低分差评", 2: "中分不满", 3: "高分待改进"}
TIER_SOC = {1: "社媒负面", 2: "社媒不满"}
HIGH = 4.5
DIMS = [("口碑基础", "base", 0.40), ("本周风险", "risk", 0.25), ("周度变化", "s_chg", 0.15), ("相对位置", "rel", 0.20)]
SHORT = lambda s: re.sub(r"^世纪|号$|观光船$", "", str(s or ""))


def sgn(v, n=1):
    return f"{v:+.{n}f}".replace("-", "−")


def anchor(sec: str) -> str:
    return "S" + sec.replace(".", "_")


def sec_link(sec: str) -> str:
    return link(anchor(sec), sec) if sec else ""


def ship_of(x) -> str:
    s = [SHORT(v) for v in str(x.get("ship") or "").split("|") if v]
    return "、".join(dict.fromkeys(s)) or "未指明船"


# ---------------------------------------------------------------- 分层与编号
def tier_of(x) -> int:
    r = x.get("rating")
    if x["platform"] in DA.OTA and r is not None:
        return 1 if r < DA.LOW else 2 if r < HIGH else 3
    return 1 if x.get("sentiment") == "负面" else 2


def tier_name(x) -> str:
    t = tier_of(x)
    return (TIER_OTA if x["platform"] in DA.OTA and x.get("rating") is not None else TIER_SOC).get(t, TIER_OTA[t])


def number(dissat: list, issues: list, max_cards: int = 6) -> tuple[list, list, list]:
    """给第二章排好小节号，给全部不满条目编 R 号并标出层级、话题、所在小节、是否计分。返回 (按编号排序的条目, 详写的事项, 其余事项)。"""
    cards = [i for i in issues if i["deduct"] or i.get("written")][:max_cards]
    rest = [i for i in issues if i not in cards]
    for n, e in enumerate(cards, 1):
        e["sec"] = f"2.{n}"
    for e in rest:
        e["sec"] = f"2.{len(cards) + 1}"
    owner = {x["id"]: e for e in issues for x in e["items"]}
    order = sorted(dissat, key=lambda x: (tier_of(x), x["rating"] if x.get("rating") is not None else 9, x["date"]))
    for k, x in enumerate(order, 1):
        e = owner.get(x["id"])
        x.update(rid=f"R{k}", tier=tier_of(x), 层级=tier_name(x), sec=e["sec"] if e else "", deduct=bool(e and e["deduct"]))
        x["话题"] = (e.get("theme") if e and e["kind"] == "事件" and e.get("theme") else "") or (x.get("子话题") or "其他")
        sub = x.get("子话题") or ""
        x["话题注"] = f"{x['话题']}（兼涉{sub}）" if sub and sub not in ("其他", x["话题"]) else x["话题"]     # 并入别的话题事件的条目，注明它自己的话题
    return order, cards, rest


def rlinks(items: list) -> str:
    """R 编号列表，连续的写成区间（R1–R3、R5），每个编号都可点击。"""
    ns = sorted({int(x["rid"][1:]) for x in items if x.get("rid")})
    out, i = [], 0
    while i < len(ns):
        j = i
        while j + 1 < len(ns) and ns[j + 1] == ns[j] + 1:
            j += 1
        a, b = f"R{ns[i]}", f"R{ns[j]}"
        out.append(link(a, a) if i == j else (link(a, a) + ("、" if j == i + 1 else "–") + link(b, b)))
        i = j + 1
    return "、".join(out)


def brief(x, n=22) -> str:
    """摘要里用的短要点：超过 n 字时在 n 字以内最后一个逗号处断开，不截断词语。"""
    g = point(x, 40)
    if len(g) <= n:
        return g
    cut = max(g.rfind("，", 0, n + 1), g.rfind("、", 0, n + 1), g.rfind("；", 0, n + 1))
    return g[:cut] if cut >= 6 else g[:n]


def point(x, n=30) -> str:
    """一句话要点：复核给出的问题概括（核对过数字），没有时截取原文里不满的那一句。"""
    g = re.sub(r"\s+", "", str(x.get("概括") or ""))
    if g and all(num in x["text"] for num in re.findall(r"\d+(?:\.\d+)?", g)):
        return g[:n]
    return DA.focus_clip(x["text"], n, DA.DISSAT)


# ---------------------------------------------------------------- 评分变动归因
def dim_deltas(A, B) -> list[tuple[str, str, float, float | None]]:
    out = []
    for name, k, w in DIMS:
        d = w * (A[k] - B[k]) if A.get(k) is not None and B.get(k) is not None else None
        out.append((name, k, w, d))
    return out


def attribution(D, A, B, order, issues, evp) -> dict:
    """归因表的行、摘要用的短句、情景对照与瀑布图数据。"""
    wm, ys = AT.week_mean(D), AT.ytd_shift(D)
    by_item = {x["item_id"]: x for x in order if x["platform"] == "携程"}
    groups = Counter()
    per = {}
    for r in wm.get("rows", []):
        x = by_item.get(r["item_id"])
        groups[x["tier"] if x else 0] += r["star"]
        if x:
            per[x["rid"]] = r["star"]
    low_items = [x for x in order if x["platform"] == "携程" and x["tier"] == 1]
    ded = [e for e in issues if e["deduct"]]
    rows, short = [], {}
    deltas = dim_deltas(A, B)
    for name, k, w, d in deltas:
        if k == "base":
            if A["base"] is None:
                why = "年内携程点评不足30条，不出分"
            else:
                sp = w * 0.5 * (A["s_star"] - B["s_star"]) if B.get("s_star") is not None else None
                lp = w * 0.5 * (A["s_low"] - B["s_low"]) if B.get("s_low") is not None else None
                why = (f"年内均分{B['star']:.2f}→{A['star']:.2f}" + (f"（{sgn(sp, 2)}）" if sp is not None else "") if B.get("star") is not None else f"年内均分{A['star']:.2f}") \
                    + "；" + (f"年内低分占比{B['low']:.1f}%→{A['low']:.1f}%" + (f"（{sgn(lp, 2)}）" if lp is not None else "") if B.get("low") is not None else f"年内低分占比{A['low']:.1f}%")
                k_low = len(low_items)
                why += (f"；本周低分{k_low}条（{rlinks(low_items)}），占本周{A['n_now']}条的{k_low / A['n_now'] * 100:.1f}%" if k_low and A["n_now"] else "；本周无低分点评")
                if d is not None and abs(d) >= 0.05:
                    short[name] = f"「口碑基础」{sgn(d)}分：年内低分占比{B['low']:.1f}%→{A['low']:.1f}%、年内均分{B['star']:.2f}→{A['star']:.2f}" \
                                  + (f"，本周新增低分{rlinks(low_items)}" if low_items else "")
        elif k == "risk":
            ev = A["ev"]
            parts = [f"{e['title']}（{rlinks(e['items'])}，见{sec_link(e['sec'])}）折合综合评分{sgn(-8 * w)}" for e in ded]
            why = (f"一级{ev.get('L1', 0)}、二级{ev.get('L2', 0)}项；计分事项{len(ded)}项" + ("：" + "；".join(parts) if parts else "")
                   + f"。上周一级{B['ev'].get('L1', 0)}、二级{B['ev'].get('L2', 0)}、计分事项{B['ev'].get('L3', 0)}项")
            if d is not None and abs(d) >= 0.05:
                short[name] = f"「本周风险」{sgn(d)}分：" + ("计分事项" + "；".join(f"{e['title']}（{rlinks(e['items'])}，见{sec_link(e['sec'])}）" for e in ded)
                                                        + f"，每项折合综合评分{sgn(-8 * w)}分" if ded else "本周无计分事项")
        elif k == "s_chg":
            if A["s_chg"] is None:
                why = "；".join(r for r in A["reasons"] if "周度变化" in r) or "不出分"
            else:
                raw = 90 + A["chg"] / 0.10 * 8
                why = (f"携程周均分{A['m_prev']:.2f}→{A['m_now']:.2f}（{sgn(A['chg'], 2)}），本项得{A['s_chg']:.1f}"
                       + (f"（按公式为{raw:.1f}，超出上限按100计）" if raw > 100 else f"（按公式为{raw:.1f}，低于下限按0计）" if raw < 0 else "")
                       + (f"；上周本项{B['s_chg']:.1f}（上周均分较前一周{sgn(B['chg'], 2)}）" if B.get("s_chg") is not None else ""))
                if wm:
                    g = [f"{TIER_OTA[t]}{sgn(groups[t], 2)}" for t in (1, 2, 3) if any(x['tier'] == t and x['platform'] == '携程' for x in order)]
                    g.append(f"其余点评{sgn(groups[0], 2)}")
                    why += "。相对上周均分，各组拉动：" + "，".join(g)
                    if low_items:
                        why += "（" + "、".join(f"{link(x['rid'], x['rid'])} {sgn(per.get(x['rid'], 0), 2)}" for x in low_items if x["rid"] in per) + "）"
                if d is not None and abs(d) >= 0.05:
                    s = f"「周度变化」{sgn(d)}分：携程周均分{A['m_prev']:.2f}→{A['m_now']:.2f}"
                    if A["chg"] < 0 and low_items:
                        s += f"，低分差评{rlinks(low_items)}合计拉低{abs(groups[1]):.2f}"
                    elif A["chg"] > 0:
                        s += f"，本周{A['n_now']}条中{sum(1 for r in wm.get('rows', []) if r['star'] > 0)}条高于上周均分"
                    if B.get("s_chg") is not None and abs(B["s_chg"] - 90) >= 1:
                        s += f"（上周本项{B['s_chg']:.1f}，非持平基准90）"
                    short[name] = s
        else:
            tw = A.get("tier_why") or {}
            why = (f"年内均分在{tw.get('brands', 0)}个品牌中排第{tw.get('avg_rank')}、低分占比排第{tw.get('low_rank')}，属{A['tier']}"
                   + ("，与上周相同" if B.get("tier") == A.get("tier") else f"（上周{B.get('tier') or '不出分'}）")) if A["rel"] is not None else "不出分"
            if d is not None and abs(d) >= 0.05:
                short[name] = f"「相对位置」{sgn(d)}分：由{B.get('tier')}变为{A['tier']}"
        rows.append([name, f"{int(w * 100)}%", f"{A[k]:.1f}" if A.get(k) is not None else "不出分", f"{B[k]:.1f}" if B.get(k) is not None else "不出分",
                     sgn(d) if d is not None else "—", why])
    tot = A["total"] - B["total"] if A["total"] is not None and B["total"] is not None else None
    rows.append(["综合评分", "100%", f"{A['total']:.1f}（计{A['total_i']}分）" if A["total"] is not None else "不出分",
                 f"{B['total']:.1f}（计{B['total_i']}分）" if B["total"] is not None else "不出分",
                 (sgn(tot) + (f"（取整{sgn(A['total_i'] - B['total_i'], 0)}）" if A["total_i"] - B["total_i"] != round(tot, 1) else "")) if tot is not None else "—",
                 "四项影响相加等于综合评分精确值的变化；综合评分四舍五入取整，取整后的差与精确差可能相差1分以内" if tot is not None else
                 "本周或上周不出分，不做比较：" + "；".join(A["reasons"] + B["reasons"])])
    # 情景对照：不计低分差评时的周均分；复核未见不满但评分低于4分的点评
    scen = ""
    if wm and low_items:
        rs = [r["rating"] for r in wm["rows"] if r["item_id"] not in {x["item_id"] for x in low_items}]
        if rs:
            scen = f"不计{rlinks(low_items)}这{len(low_items)}条低分差评，本周其余{len(rs)}条携程点评均分为{DA.hu(sum(rs) / len(rs), 2):.2f}（上周{A['m_prev']:.2f}）"
    quiet = [r for r in wm.get("rows", []) if r["item_id"] not in by_item and r["rating"] < 4.0]
    if quiet:
        rts = "、".join(format(r["rating"], "g") for r in quiet[:5])
        scen += ("；" if scen else "") + f"另有{len(quiet)}条评分低于4分、复核未见具体不满的点评（评分{rts}），同样拉低周均分"
    return dict(rows=rows, short=short, deltas=deltas, total=tot, scenario=scen, groups=dict(groups), wm=wm, ys=ys)


# ---------------------------------------------------------------- 摘要
def p_core(A, B, order, issues, ev_w) -> str:
    if A["total"] is not None:
        s = f"本周综合评分{A['total_i']}分（精确{A['total']:.1f}）"
        if B["total"] is not None:
            d, di = A["total"] - B["total"], A["total_i"] - B["total_i"]
            s += f"，上周{B['total_i']}分（精确{B['total']:.1f}），" + ("持平" if abs(d) < 0.05 else f"{'上升' if d > 0 else '下降'}{abs(d):.1f}分")
            if di and abs(abs(di) - abs(d)) >= 0.05:
                s += f"，取整后{'上升' if di > 0 else '下降'}{abs(di)}分"
        else:
            s += "，上周不出分"
    else:
        s = "本周综合评分不出分（" + "；".join(A["reasons"]) + "）"
    if A["m_now"] is not None:
        s += f"。携程点评{A['n_now']}条（上周{A['n_prev']}条），周均分" + (f"{A['m_prev']:.2f}→{A['m_now']:.2f}" if A["m_prev"] is not None else f"{A['m_now']:.2f}")
        if A["n_now"] < 15:
            s += f"；本周样本较少，单条点评对周均分影响较大，年内均分{A['star']:.2f}可作基线" if A.get("star") is not None else "；本周样本较少"
    if order:
        tiers = Counter(x["层级"] for x in order)
        s += f"。复核确认不满与待改进{len(order)}条：" + "、".join(f"{t}{n}条（{rlinks([x for x in order if x['层级'] == t])}）" for t, n in tiers.items())
        s += f"；计入本周风险的事项{sum(1 for e in issues if e['deduct'])}项"
    else:
        s += "。本周复核未发现世纪负面或待改进反馈"
    l12 = len(ev_w)
    if l12:
        s += f"；系统一级、二级事件{l12}项"
    return s + "。"


def p_cause(A, B, at) -> str:
    if A["total"] is None:
        return "本周综合评分不出分，不做变动归因（原因见附录D）。"
    if B["total"] is None:
        return "上周综合评分不出分，本周不做变动归因；本周各项得分见" + link("S1_1", "1.1") + "。"
    ds = sorted([x for x in at["deltas"] if x[3] is not None], key=lambda x: -abs(x[3]))
    big = [at["short"][n] for n, k, w, d in ds if abs(d) >= 0.05 and n in at["short"]]
    flat = [n for n, k, w, d in ds if abs(d) < 0.05]
    if not big:
        return "四项得分与上周基本持平（各项变化都不足0.1分）。"
    s = "；".join(big)
    if flat:
        s += "；" + "、".join(f"「{n}」" for n in flat) + "与上周持平"
    return s + "（详见" + link("S1_1", "1.1") + "）。"


def p_focus(order, hist) -> str:
    if not order:
        return "本周没有需要聚焦的不满反馈。"
    tc = Counter(x["话题"] for x in order)
    topics = sorted(tc, key=lambda t: (-tc[t], min(int(x["rid"][1:]) for x in order if x["话题"] == t)))
    parts = []
    for t in topics[:5]:
        its = [x for x in order if x["话题"] == t]
        pts = list(dict.fromkeys((f"{x['rid']}兼涉{x['子话题']}：" if x["话题注"] != x["话题"] else "") + brief(x) for x in its if brief(x)))[:3]
        h = hist.get(t) or {}
        rec = f"；近4周携程点评提到{t}{h.get('近4周提及', 0)}条、其中低分{h.get('近4周低分', 0)}条" if h and len(its) >= 2 else ""
        parts.append(f"{t}{len(its)}条（{rlinks(its)}" + (f"：{'；'.join(pts)}" if pts else "") + f"{rec}）")
    s = f"{len(order)}条不满与待改进按话题：" + "，".join(parts)
    if len(topics) > 5:
        more = [x for x in order if x["话题"] in topics[5:]]
        s += f"，其余{len(more)}条分散在{'、'.join(topics[5:])}"
    ships = Counter(s_ for x in order for s_ in ship_of(x).split("、"))
    s += "。分船：" + "、".join(f"{k}{v}条" for k, v in ships.most_common())
    ota = [x for x in order if x["platform"] in DA.OTA]
    if ota:
        low = [x for x in ota if x["tier"] == 1]
        s += f"；交易平台点评商家已回复{sum(1 for x in ota if x.get('reply'))}/{len(ota)}条" + (f"（低分差评已回复{sum(1 for x in low if x.get('reply'))}/{len(low)}条）" if low else "")
    return s + "（逐条见" + link("S1_2", "1.2") + "）。"


def p_bright(A, staff, C, brands, comp_l2_rows, names, byid) -> str:
    parts = []
    st = [s for s in (staff or []) if s.get("ids")][:3]
    if st:
        parts.append("、".join(f"{'、'.join(dict.fromkeys(ship_of(byid[i]) for i in s['ids'] if i in byid))}{s.get('岗位') or ''}{s['姓名']}被点名表扬{len(s['ids'])}次" for s in st))
    names_ = [x["姓名"] for x in st] + [a_ for x in st for a_ in (x.get("别名") or [])]
    tops = [r["title"] for r in (C.get("机会TOP3") or []) if not any(nm in r["title"] for nm in names_)][:2]   # 已列出的员工不再重复
    if tops:
        parts.append("亮点还有：" + "；".join(tops))
    s = "，".join(parts[:1]) + ("；" + parts[1] if len(parts) > 1 else "") if parts else "本周无突出亮点"
    s += "（见" + link("S3_2", "3.2") + "）"
    wk = sorted([r for r in brands if r["携程点评"] >= 5 and r["本周均分"] is not None], key=lambda r: -r["本周均分"])
    me = next((i for i, r in enumerate(wk, 1) if r["key"] == DA.SELF), None)
    comp = []
    if me:
        comp.append(f"世纪本周携程均分{A['m_now']:.2f}，在本周点评不少于5条的{len(wk)}个品牌中排第{me}")
    tw = A.get("tier_why") or {}
    if tw:
        comp.append(f"年内均分排第{tw.get('avg_rank')}、低分占比排第{tw.get('low_rank')}（共{tw.get('brands')}个品牌）")
    lows = [f"{r['品牌']}{r['低分点评']}条" for r in brands if r["key"] != DA.SELF and r["低分点评"]]
    if lows:
        comp.append("竞品本周低分点评：" + "、".join(lows))
    if comp_l2_rows:
        who = lambda c: (c["ship"] if c["ship"] and str(c["ship"]).startswith(c["brand"][:2]) else (f"{c['brand']}·{c['ship']}" if c["ship"] else c["brand"]))
        comp.append("竞品" + "、".join(f"{who(c)}{c['subtype']}（{ {1: '一级', 2: '二级'}.get(c['risk_level'], '') }）" for c in comp_l2_rows[:3]))
    if comp:
        s += "。对标：" + "；".join(comp) + "（见" + link("S5", "第五章") + "）"
    return s + "。"


def abstract(A, B, order, issues, ev_w, at, hist, staff, C, brands, comp_l2_rows, names, byid) -> list[tuple[str, str]]:
    return [("【核心结论】", p_core(A, B, order, issues, ev_w)),
            ("【变动归因】", p_cause(A, B, at)),
            ("【问题聚焦】", p_focus(order, hist)),
            ("【亮点与对标】", p_bright(A, staff, C, brands, comp_l2_rows, names, byid))]


# ---------------------------------------------------------------- 一览表
def overview_rows(order, cap=15):
    rows, anchors = [], []
    for x in order[:cap]:
        reply = ("已回复" if x.get("reply") else "未回复") if x["platform"] in DA.OTA else "—"
        rows.append([link(x["rid"], x["rid"]), x["层级"], x["date"][5:], f"{x['platform']}·{ship_of(x)}", f"{x['rating']:.1f}" if x.get("rating") is not None else "—",
                     x["话题注"], point(x), ("计分" if x["deduct"] else "不计分") + "／" + reply, sec_link(x["sec"]) or "—"])
    if len(order) > cap:
        rows.append(["…", f"另{len(order) - cap}条", "", "", "", "", "见" + link("S3_1", "3.1") + "与附录B", "", ""])
    return rows


def overview_note(order) -> str:
    ships = Counter(s_ for x in order for s_ in ship_of(x).split("、"))
    ota = [x for x in order if x["platform"] in DA.OTA]
    low = [x for x in ota if x["tier"] == 1]
    s = f"本周复核确认不满与待改进一览（共{len(order)}条，按层级、评分从低到高编号；点编号看完整原文与商家回复，点“详见”看事件详情）。分船：" \
        + "、".join(f"{k}{v}条" for k, v in ships.most_common())
    if ota:
        s += f"；商家已回复{sum(1 for x in ota if x.get('reply'))}/{len(ota)}条" + (f"，低分差评已回复{sum(1 for x in low if x.get('reply'))}/{len(low)}条" if low else "")
    return s


def topic_series(order) -> list[dict]:
    tc = Counter(x["话题"] for x in order)
    out = []
    for t in sorted(tc, key=lambda t: -tc[t]):
        its = [x for x in order if x["话题"] == t]
        out.append(dict(topic=t, n=[sum(1 for x in its if x["tier"] == k) for k in (1, 2, 3)],
                        label=f"{'、'.join(x['rid'] for x in its[:6])}{'…' if len(its) > 6 else ''}｜" + "、".join(f"{k}{v}" for k, v in Counter(s_ for x in its for s_ in ship_of(x).split('、')).most_common(3))))
    return out
