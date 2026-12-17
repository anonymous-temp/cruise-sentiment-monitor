"""评分变动归因：把“综合评分比上周变了多少”拆到维度，再拆到具体点评（2026-12-17 业主：要看清是哪些评论让分数下调）。

用的都是可以精确相加的分解，不用近似：
- 周均分：本周均分 − 上周均分 = Σ(每条本周点评的评分 − 上周均分) / 本周条数。
  每条点评的“贡献”就是它把本周均分相对上周拉高或拉低了多少；所有条目相加正好等于均分变化。
- 年内均分 / 年内低分占比：本周点评并入年内样本，年内均分变化 = Σ(评分 − 截至上周的年内均分) / (截至本周的年内条数)；
  低分占比同理（低分记 1，否则记 0）。
- 换算成综合评分的分数：周度变化每 0.10 分记 8 分、权重 15%（即均分每变 0.01，综合评分变 0.12 分）；
  口碑基础 = (星级映射 + 低分占比映射)/2，星级映射每 0.01 分记 0.4 分、低分占比每 1 个百分点记 −6 分，权重 40%。
各维度得分在公式里先四舍五入再映射，所以按条目相加的分数与表上的维度变化可能差 0.1 分左右，报告里写“约”。
"""
from __future__ import annotations

import pandas as pd

from data import LOW, SELF, WeekData

W_CHG, W_BASE = 0.15, 0.40
PTS_PER_STAR_CHG = 8 / 0.10          # 周度变化：均分每变 1 分对应的维度分
STAR_MAP, LOW_MAP = 40.0, 6.0        # 口碑基础：星级映射斜率、低分占比映射斜率


def _self_ctrip(D: WeekData) -> pd.DataFrame:
    c = D.ctrip[(D.ctrip.brand == SELF) & D.ctrip.r.notna()]
    return c


def week_mean(D: WeekData) -> dict:
    """本周每条携程点评对“周均分较上周变化”的贡献（精确相加）。"""
    c = _self_ctrip(D)
    nw = c[(c.d >= pd.Timestamp(D.W.start)) & (c.d <= pd.Timestamp(D.W.end))]
    pv = c[(c.d >= pd.Timestamp(D.P.start)) & (c.d <= pd.Timestamp(D.P.end))]
    if not len(nw) or not len(pv):
        return {}
    mp, n = float(pv.r.mean()), len(nw)
    rows = [dict(item_id=r.item_id, rating=float(r.r), star=(float(r.r) - mp) / n) for r in nw.itertuples()]
    for x in rows:
        x["pts"] = x["star"] * PTS_PER_STAR_CHG * W_CHG
    return dict(m_now=float(nw.r.mean()), m_prev=mp, n=n, rows=rows)


def ytd_shift(D: WeekData) -> dict:
    """本周点评并入年内样本后，对年内均分、低分占比和口碑基础的影响（精确相加）。跨年第一周不做（年内样本从零开始）。"""
    if D.P.end[:4] != D.W.end[:4]:
        return {}
    c = _self_ctrip(D)
    y0 = pd.Timestamp(f"{D.W.end[:4]}-01-01")
    old = c[(c.d >= y0) & (c.d <= pd.Timestamp(D.P.end))]
    new = c[(c.d >= pd.Timestamp(D.W.start)) & (c.d <= pd.Timestamp(D.W.end))]
    if not len(old) or not len(new):
        return {}
    N = len(old) + len(new)
    M0, L0 = float(old.r.mean()), float((old.r < LOW).mean())
    rows = []
    for r in new.itertuples():
        ds = (float(r.r) - M0) / N
        dl = ((1.0 if r.r < LOW else 0.0) - L0) / N * 100
        rows.append(dict(item_id=r.item_id, rating=float(r.r), star=ds, low=dl, pts=0.5 * (STAR_MAP * ds - LOW_MAP * dl) * W_BASE))
    return dict(star_old=M0, low_old=L0 * 100, n_old=len(old), n_new=len(new), rows=rows)


def by_review(wm: dict, ys: dict, deduct_ids: dict) -> dict:
    """合并到每条点评：周度变化、口碑基础两项的分数影响，以及所属计分事项（风险项按事项计，不拆到单条）。"""
    out = {}
    for x in wm.get("rows", []):
        out.setdefault(x["item_id"], dict(item_id=x["item_id"], rating=x["rating"], chg=0.0, base=0.0))["chg"] += x["pts"]
    for x in ys.get("rows", []):
        out.setdefault(x["item_id"], dict(item_id=x["item_id"], rating=x["rating"], chg=0.0, base=0.0))["base"] += x["pts"]
    for v in out.values():
        v["issue"] = deduct_ids.get(v["item_id"], "")
        v["total"] = v["chg"] + v["base"]
    return out


def split(rows: dict, ids: set) -> tuple[float, float, int, int]:
    """把逐条影响分成两组（ids 内 / 其余），返回 (组内合计, 其余合计, 组内条数, 其余条数)。"""
    a = [v["total"] for k, v in rows.items() if k in ids]
    b = [v["total"] for k, v in rows.items() if k not in ids]
    return sum(a), sum(b), len(a), len(b)
