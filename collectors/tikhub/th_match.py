"""品牌/船名/风险/行业词识别（采集侧的轻量版，规则与 sentinel/engine.detect_brands 同源）：
- 决定哪些帖子值得花钱拉评论、补查公众号阅读数；
- 热榜词条打标（本品牌 / 竞品 / 行业）。
正式的品牌归属、情感、风险分级仍由 sentinel/engine.py 完成。"""
from __future__ import annotations

import re
from typing import Optional

import th_common as C


def _alt(words) -> str:
    return "|".join(re.escape(w) for w in sorted({w for w in words if w}, key=len, reverse=True))


class Matcher:
    def __init__(self, ent: Optional[dict] = None, st: Optional[dict] = None):
        ent = ent if ent is not None else C.entities()
        st = st if st is not None else C.settings()
        self.self_brand = ent.get("self_brand", "世纪")
        self.ambiguous = set(st.get("ambiguous_terms") or [])
        self.prefixes = tuple(st.get("distinct_prefixes") or [])
        self.ctx = re.compile(st.get("cruise_context") or ent.get("cruise_context") or "游轮|邮轮")
        self.risk_rx = re.compile(st.get("risk_terms") or "投诉|避雷")
        self.industry_rx = re.compile(st.get("hotlist_industry") or "游轮|邮轮")
        self.alias_rx, self.ship_rx, strong = {}, {}, []
        for b, bd in (ent.get("brands") or {}).items():
            al = [a for a in bd.get("aliases") or [] if a]
            if al:
                self.alias_rx[b] = re.compile(_alt(al), re.I)
            for ship, sal in (bd.get("ships") or {}).items():
                key = re.sub(r"\(.*?\)|（.*?）", "", ship).strip()      # “世纪钻石号(在建欧洲河轮)” → “世纪钻石号”
                words = [w for w in [key] + list(sal or []) if w and re.search(r"[一-鿿]", w)]
                if words:
                    self.ship_rx[ship] = (b, re.compile(_alt(words), re.I))
                strong += [(w, b) for w in words if self.is_strong(w)]
            strong += [(a, b) for a in al if self.is_strong(a, min_len=4)]
        self.strong = sorted(set(strong), key=lambda x: len(x[0]), reverse=True)
        self.strong_rx = re.compile(_alt([w for w, _ in self.strong]), re.I) if self.strong else None
        self.strong_brand = {w.lower(): b for w, b in self.strong}

    def is_strong(self, w: str, min_len: int = 5) -> bool:
        """不会误命中的名称：含“游轮/邮轮/河轮”，或以消歧前缀开头且不是歧义词本身，或足够长且不是歧义词
        （船名 ≥5 字；品牌别名是人工维护的，≥4 字即可）。"""
        w = str(w).replace("·", "")
        if w in self.ambiguous or re.fullmatch(r"(?:黄金|华夏|总统)[0-9一二三四五六七八九十]+号", w):
            return False
        if re.search(r"游轮|邮轮|河轮", w):
            return True
        if any(w.startswith(p) and len(w) > len(p) + 1 for p in self.prefixes):
            return True
        return len(w) >= min_len and not re.fullmatch(r"[A-Za-z ]+", w)

    def brands(self, text: str) -> tuple[set, list]:
        t = re.sub(r"医美", "医_", text or "")
        found = {b for b, rx in self.alias_rx.items() if rx.search(t)}
        ships = []
        has_ctx = bool(self.ctx.search(t))
        for ship, (b, rx) in self.ship_rx.items():
            if rx.search(t) and (has_ctx or b in found):
                ships.append(ship)
                found.add(b)
        return found, ships

    def risk(self, text: str) -> list:
        return sorted(set(self.risk_rx.findall(text or "")))

    def relevance(self, text: str) -> dict:
        """帖子是否值得深挖：命中监测品牌（直接提及/船名+游轮语境），或 风险词 + 游轮语境。"""
        brands, ships = self.brands(text)
        risk = self.risk(text)
        cruise = bool(self.ctx.search(text or ""))
        return dict(brands=sorted(brands), ships=ships, risk=risk, cruise=cruise,
                    self=self.self_brand in brands, worth=bool(brands) or (bool(risk) and cruise))

    def hot(self, word: str) -> tuple[str, str]:
        """热榜词条 → (matched_brand, matched_term)：本品牌/竞品强名称优先，其次行业词；都不中返回 ('', '')。"""
        w = word or ""
        if self.strong_rx is not None:
            m = self.strong_rx.search(w)
            if m:
                return self.strong_brand.get(m.group(0).lower(), ""), m.group(0)
        m = self.industry_rx.search(w)
        if m:
            return "行业", m.group(0)
        return "", ""
