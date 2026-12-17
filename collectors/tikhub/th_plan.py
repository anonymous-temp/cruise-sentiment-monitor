"""查询计划：由 sentinel/config/entities.yaml 生成 collectors/tikhub/config/queries.yaml（`run_tikhub.py plan --write`）。

分层：
- tier1：本品牌别名 + 风险词（entities.risk_queries），每 2 小时（慢平台 6 小时）；本品牌船名也在 tier1，但每 12 小时；
- tier2：竞品品牌（每品牌 ≤2 个词）每天；竞品船名按 72 小时轮转；
- tier3：行业词（三峡游轮、长江游轮、长江三峡游轮）每天。
有歧义的短名（凯悦=凯悦酒店、极光、揽月、雅典娜、水晶、领航、黄金2号…）一律加品牌前缀或“游轮”。
"""
from __future__ import annotations

import datetime as dt
import os
import re
from typing import Any, Optional

import yaml

import th_common as C

QUERIES = os.path.join(C.CFG_DIR, "queries.yaml")
_NUM = {"壹": "一", "贰": "二", "叁": "三", "参": "三"}


def qualify(name: str, st: dict) -> str:
    """船名 → 可直接搜索的无歧义查询词。"""
    n = str(name).replace("·", "").strip()
    n = re.sub(r"\(.*?\)|（.*?）", "", n).strip()
    if re.search(r"游轮|邮轮|河轮", n):
        return n
    prefixes = tuple(st.get("distinct_prefixes") or [])
    amb = set(st.get("ambiguous_terms") or [])
    if n.startswith(prefixes) and n not in amb and len(n) > 3:
        return n
    return n + "游轮"


def is_qualified(q: str, st: dict) -> bool:
    """查询词无歧义：不是歧义词本身、不是裸“黄金2号/华夏3号/总统6号”，且含游轮语境或消歧前缀。"""
    w = q.replace(" ", "")
    amb = set(st.get("ambiguous_terms") or [])
    if w in amb or re.fullmatch(r"(?:黄金|华夏|总统)[0-9一二三四五六七八九十]+号", w):
        return False
    if re.search(r"游轮|邮轮|河轮|三峡", w):
        return True
    return w.startswith(tuple(st.get("distinct_prefixes") or [])) and len(w) > 3


def _brand_queries(b: str, bd: dict, st: dict, n: int) -> list[str]:
    out = [q for q in (bd.get("ext_queries") or [])]
    for a in bd.get("aliases") or []:
        if not re.search(r"[一-鿿]", a):
            continue
        q = a if re.search(r"游轮|邮轮", a) else qualify(a, st)
        out.append(q)
    seen, res = set(), []
    for q in out:
        k = q.replace(" ", "")
        if k not in seen and is_qualified(q, st):
            seen.add(k)
            res.append(q)
    # 优先用“品牌名+游轮”形式（比船名查询覆盖更广）
    res.sort(key=lambda q: (0 if re.search(r"游轮|邮轮", q) and not re.search(r"[号]", q) else 1))
    return res[:n]


def build_plan(ent: Optional[dict] = None, st: Optional[dict] = None) -> dict:
    ent = ent if ent is not None else C.entities()
    st = st if st is not None else C.settings()
    P = st.get("plan") or {}
    T = st.get("tiers") or {}
    self_b = ent.get("self_brand", "世纪")
    qs: list[dict] = []

    def add(q, tier, kind, brand="", ship="", every=None):
        k = q.replace(" ", "")
        if any(x["q"].replace(" ", "") == k for x in qs):
            return
        d = dict(q=q, tier=tier, kind=kind, brand=brand)
        if ship:
            d["ship"] = ship
        if every:
            d["every_hours"] = every
        qs.append(d)

    brands = ent.get("brands") or {}
    sb = brands.get(self_b) or {}
    t1, t2 = (T.get(1) or T.get("1") or {}), (T.get(2) or T.get("2") or {})
    sec1 = t1.get("secondary_every_hours") or {"fast": 6, "slow": 12}
    for i, q in enumerate(P.get("self_alias_queries") or [a for a in sb.get("aliases") or [] if re.search(r"游轮|邮轮", a)]):
        add(q, 1, "brand", self_b, every=None if i == 0 else sec1)          # 第一个别名是主查询，其余为次查询
    for q in ent.get("risk_queries") or []:
        own = q.startswith(tuple(sb.get("aliases") or [self_b]))
        add(q, 1, "risk", self_b if own else "行业", every=None if own else sec1)   # 本品牌风险词每 2 小时；行业风险词按次查询频率
    ship_every1 = t1.get("ship_every_hours", 24)
    for ship, al in (sb.get("ships") or {}).items():
        names = [x for x in [ship] + list(al or []) if re.search(r"[一-鿿]", x)]
        if not names:
            continue
        add(qualify(ship, st), 1, "ship", self_b, ship, ship_every1)
    ship_every2 = t2.get("ship_every_hours", 72)
    sec2 = t2.get("secondary_every_hours") or {"fast": 72, "slow": 72}
    for b, bd in brands.items():
        if b == self_b:
            continue
        for i, q in enumerate(_brand_queries(b, bd, st, int(P.get("brand_queries_per_brand", 2)))):
            add(q, 2, "brand", b, every=None if i == 0 else sec2)
    for b, bd in brands.items():
        if b == self_b:
            continue
        for ship in (bd.get("ships") or {}):
            add(qualify(ship, st), 2, "ship", b, ship, ship_every2)
    for q in P.get("industry_terms") or []:
        add(q, 3, "industry", "行业")
    curated = set(P.get("self_alias_queries") or [])          # 人工确认过的本品牌别名（如“冠达世纪”）不做歧义检查
    bad = [x["q"] for x in qs if x["kind"] in ("ship", "brand") and x["q"] not in curated and not is_qualified(x["q"], st)]
    if bad:
        raise ValueError(f"查询词有歧义：{bad}")
    return dict(generated_at=C.now_iso(), source="sentinel/config/entities.yaml", note="由 run_tikhub.py plan --write 生成；可手工调整 every_hours/platforms，重新生成会覆盖",
                queries=qs)


def write_plan(plan: dict, path: str = QUERIES) -> str:
    hdr = ("# TikHub 社媒查询计划（由 collectors/tikhub/run_tikhub.py plan --write 依据 sentinel/config/entities.yaml 生成）\n"
           "# 字段：q 查询词；tier 1/2/3；kind brand/ship/risk/industry；brand 品牌键；every_hours 覆盖默认频率；platforms 可选（只在这些平台采）\n")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(hdr)
        yaml.safe_dump(plan, f, allow_unicode=True, sort_keys=False, width=200)
    os.replace(tmp, path)
    return path


def load_plan(path: Optional[str] = None) -> dict:
    p = path or os.environ.get("CRUISE_TIKHUB_QUERIES") or QUERIES
    if not os.path.exists(p):
        return build_plan()
    return C.load_yaml(p)


def _tier_cfg(st: dict, tier: Any) -> dict:
    T = st.get("tiers") or {}
    return T.get(int(tier)) or T.get(str(tier)) or {}


def interval_hours(q: dict, pf: str, st: dict) -> float:
    """查询在该平台的最小间隔（小时）：查询自带 every_hours（数字，或 {fast, slow}）优先，否则用所在层的 every_hours。"""
    grp = "fast" if pf in (st.get("fast_platforms") or []) else "slow"
    eh = q.get("every_hours") or _tier_cfg(st, q["tier"]).get("every_hours") or {}
    if isinstance(eh, dict):
        return float(eh.get(grp, 24))
    return float(eh)


def is_due(last_ok_iso: str, hours: float, now: Optional[dt.datetime] = None, slack_minutes: int = 10) -> bool:
    if not last_ok_iso:
        return True
    last = C.iso_to_dt(last_ok_iso)
    if last is None:
        return True
    return (now or C.now()) - last >= dt.timedelta(hours=hours) - dt.timedelta(minutes=slack_minutes)


def select(plan: dict, tier: str, platforms: list[str], st: dict, last_ok=None, force: bool = False,
           limit_per_platform: int = 0, now: Optional[dt.datetime] = None) -> dict[str, list[dict]]:
    """返回 {平台: [到期的查询]}。tier 为 '1'/'2'/'3'/'all'。last_ok(platform, q) → 上次成功时间。"""
    tiers = {"all": {1, 2, 3}}.get(tier, {int(tier)})
    out = {}
    for pf in platforms:
        sel = []
        for q in plan.get("queries") or []:
            if int(q["tier"]) not in tiers:
                continue
            if q.get("platforms") and pf not in q["platforms"]:
                continue
            lo = last_ok(pf, q["q"]) if last_ok is not None else ""
            if not force and last_ok is not None and not is_due(lo, interval_hours(q, pf, st), now):
                continue
            sel.append((q, lo))
        # 轮转查询（间隔 ≥12 小时，如船名）每次运行限量，最久没采的优先；主查询不受限
        rot_cap = {t: int(_tier_cfg(st, t).get("rotate_per_run") or 0) for t in (1, 2, 3)}
        main = [q for q, _ in sel if interval_hours(q, pf, st) < 12]
        rot = sorted([(lo, i, q) for i, (q, lo) in enumerate(sel) if interval_hours(q, pf, st) >= 12], key=lambda x: (x[0], x[1]))
        used = {1: 0, 2: 0, 3: 0}
        keep_rot = []
        for lo, i, q in rot:
            t = int(q["tier"])
            if force or not rot_cap.get(t) or used[t] < rot_cap[t]:
                keep_rot.append(q)
                used[t] += 1
        res = main + keep_rot
        out[pf] = res[:limit_per_platform] if limit_per_platform else res
    return out
