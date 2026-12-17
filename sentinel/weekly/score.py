"""综合评分（世纪），公式沿用 2026-10 定稿周报附录 E1，并保留 2026-12-15 的修订：
综合评分 = 40%×口碑基础 + 25%×本周风险 + 15%×周度变化 + 20%×相对位置，各项与总分限定在 0–100。
- 口碑基础 = (星级映射 + 低分占比映射)/2；星级映射 = 60 + 40×(年内携程平均评分 − 4)；低分占比映射 = 100 − 6×年内低分点评占比(%)。年内有效点评少于 30 条不出分。
- 本周风险 = 100 − 40×一级事件 − 20×二级事件 − 8×复核确认的三级风险事项。
- 周度变化 = 90 + (本周携程平均评分 − 上周)/0.10 × 8；本周或上周有效点评少于 5 条，或本周携程没采到，不出分。
- 相对位置：原为分析人员判定的档位；现按年内携程平均评分与低分点评占比在名单品牌（年内≥30 条）中的排位自动判定：
  两项都在前 2 名 = 第一阵营 95；两项都在前 4 名 = 第二阵营 85；其余 = 75。
任一项不出分，综合评分不出分，并写明原因。
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

import pandas as pd

from data import LOW, ORDER, SELF, WeekData, Week

MIN_N_WEEK, MIN_N_YTD, GRACE = 5, 30, 2
DEDUCT = {"L1": 40, "L2": 20, "L3": 8}
TIER = {1: ("第一阵营", 95.0), 2: ("第二阵营", 85.0), 3: ("第三阵营", 75.0)}


from data import hu  # noqa: E402,F401  （与各表同一舍入口径）


def clamp(v):
    return None if v is None else max(0.0, min(100.0, v))


def relative_position(D: WeekData, end: str) -> tuple[int, dict]:
    a, b = pd.Timestamp(f"{end[:4]}-01-01"), pd.Timestamp(end)
    y = D.ctrip[(D.ctrip.d >= a) & (D.ctrip.d <= b) & D.ctrip.r.notna()]
    g = y.groupby("brand").r.agg(n="size", avg="mean", low=lambda s: (s < LOW).mean() * 100)
    g = g[(g.n >= MIN_N_YTD) & g.index.isin(ORDER)]
    if SELF not in g.index:
        return 0, {}
    ra, rl = int(g.avg.rank(ascending=False, method="min")[SELF]), int(g.low.rank(ascending=True, method="min")[SELF])
    tier = 1 if ra <= 2 and rl <= 2 else 2 if ra <= 4 and rl <= 4 else 3
    return tier, dict(avg_rank=ra, low_rank=rl, brands=len(g))


def calc(D: WeekData, wk: Week, prev: Week, ev: dict) -> dict:
    c = D.ctrip[(D.ctrip.brand == SELF) & D.ctrip.r.notna()]
    end = pd.Timestamp(wk.end)
    y = c[(c.d >= pd.Timestamp(f"{wk.end[:4]}-01-01")) & (c.d <= end)]
    reasons = []
    if len(y) >= MIN_N_YTD:
        star, low = hu(y.r.mean(), 2), hu((y.r < LOW).mean() * 100, 1)
        s_star, s_low = clamp(60 + 40 * (star - 4)), clamp(100 - 6 * low)
        base = clamp((s_star + s_low) / 2)
    else:
        star = low = s_star = s_low = base = None
        reasons.append(f"年内携程有效点评 {len(y)} 条，少于 {MIN_N_YTD} 条，口碑基础不出分")
    risk = clamp(100 - DEDUCT["L1"] * ev.get("L1", 0) - DEDUCT["L2"] * ev.get("L2", 0) - DEDUCT["L3"] * ev.get("L3", 0))
    nw = c[(c.d >= pd.Timestamp(wk.start)) & (c.d <= end)]
    npv = c[(c.d >= pd.Timestamp(prev.start)) & (c.d <= pd.Timestamp(prev.end))]
    m_now = hu(nw.r.mean(), 2) if len(nw) else None
    m_prev = hu(npv.r.mean(), 2) if len(npv) else None
    cut = D.ctrip.d.max()
    import datetime as _dt
    if _dt.date.today().isoformat() <= wk.end and len(nw) < MIN_N_WEEK:
        chg = s_chg = None
        reasons.append(f"本周尚未结束，携程本周{'暂无世纪点评' if not len(nw) else f'仅{len(nw)}条'}" + (f"，数据截至{cut.month}月{cut.day}日" if not pd.isna(cut) else "") + "，周度变化暂不出分")
    elif pd.isna(cut) or cut < end - pd.Timedelta(days=GRACE):
        chg = s_chg = None
        reasons.append("本周携程点评未采到，周度变化不出分")
    elif len(nw) < MIN_N_WEEK or len(npv) < MIN_N_WEEK:
        chg = s_chg = None
        reasons.append(f"本周 {len(nw)} 条、上周 {len(npv)} 条携程点评，少于 {MIN_N_WEEK} 条，周度变化不出分")
    else:
        chg = hu(m_now - m_prev, 2)
        s_chg = clamp(90 + chg / 0.10 * 8)
    tier, why = relative_position(D, wk.end)
    rel = TIER[tier][1] if tier else None
    if rel is None:
        reasons.append("年内样本不足，相对位置不出分")
    parts = [base, risk, s_chg, rel]
    total = clamp(0.4 * base + 0.25 * risk + 0.15 * s_chg + 0.2 * rel) if all(v is not None for v in parts) else None
    return dict(star=star, low=low, s_star=s_star, s_low=s_low, base=base, ev=ev, risk=risk, m_now=m_now, m_prev=m_prev, chg=chg, s_chg=s_chg,
                rel=rel, tier=TIER[tier][0] if tier else "", tier_why=why, total=total, total_i=None if total is None else int(hu(total, 0)),
                n_ytd=len(y), n_now=len(nw), n_prev=len(npv), reasons=reasons)


def f(v, n=1, na="不出分"):
    return na if v is None else f"{v:.{n}f}"


def sign(v, n):
    return f"{v:+.{n}f}".replace("-", "−")


def table(a: dict, b: dict) -> list[list[str]]:
    ev, evb = a["ev"], b["ev"]
    chg_txt = (f"平均评分与上周持平＝90分，每上升或下降0.10分，加或减8分。本周{a['m_now']:.2f}（{a['n_now']}条），上周{a['m_prev']:.2f}（{a['n_prev']}条），"
               f"变动{sign(a['chg'], 2)}分，得90{sign(a['chg'] / 0.10 * 8, 1)}={f(a['s_chg'])}") if a["s_chg"] is not None else \
        "平均评分与上周持平＝90分，每上升或下降0.10分，加或减8分。" + "；".join(r for r in a["reasons"] if "周度变化" in r)
    base_txt = (f"年内携程平均评分与低分点评（低于{LOW}分）占比。本周：均分{a['star']:.2f}→星级映射{f(a['s_star'])}；低分占比{a['low']:.1f}%→{f(a['s_low'])}；"
                f"两者取平均{f(a['base'])}") if a["base"] is not None else "年内样本不足，不出分"
    rel_txt = (f"年内携程平均评分在{a['tier_why'].get('brands', 0)}个品牌中排第{a['tier_why'].get('avg_rank')}、低分占比排第{a['tier_why'].get('low_rank')}"
               f"（越低越好），属{a['tier']}，取{f(a['rel'])}分（两项都在前2名为第一阵营95分，都在前4名为第二阵营85分，其余75分）") if a["rel"] is not None else "不出分"
    return [
        ["口碑基础", "40%", f(a["base"]), f(b["base"]), base_txt],
        ["本周风险", "25%", f(a["risk"]), f(b["risk"]),
         f"从100分起算：一级事件扣{DEDUCT['L1']}分、二级事件扣{DEDUCT['L2']}分、复核确认的三级风险事项每项扣{DEDUCT['L3']}分。"
         f"本周一级{ev.get('L1', 0)}、二级{ev.get('L2', 0)}、三级{ev.get('L3', 0)}项；上周一级{evb.get('L1', 0)}、二级{evb.get('L2', 0)}、三级{evb.get('L3', 0)}项"],
        ["周度变化", "15%", f(a["s_chg"], na="不出分"), f(b["s_chg"], na="不出分"), chg_txt],
        ["相对位置", "20%", f(a["rel"]), f(b["rel"]), rel_txt],
        ["综合评分", "100%", f"{f(a['total'])}（计{a['total_i']}分）" if a["total"] is not None else "不出分",
         f"{f(b['total'])}（计{b['total_i']}分）" if b["total"] is not None else "不出分", "四项得分按权重相加，四舍五入取整；任一项不出分时综合评分不出分"],
    ]
