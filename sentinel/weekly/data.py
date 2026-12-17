"""周报数据层：从 sentinel.db（已分类条目、事件、工单、盯防命中）和 collect.db（采集台账、热榜、指数）算出周报的全部表格。
口径沿用 2026-10 定稿周报（附录 E）：
- 携程为主对标口径：同一品牌、同一船、正文前 60 字相同的点评只计 1 条；低分点评＝评分低于 3.5 分；年内＝当年 1 月 1 日至本周日。
- 互动量：内容平台＝点赞＋评论＋转发＋收藏；交易平台＝点评“有用”数。
- 内容平台＝小红书、抖音、视频号、微博、B站、知乎、快手、微信公众号。
"""
from __future__ import annotations

import os
from collections import Counter
import re
import sqlite3
from dataclasses import dataclass, field

import pandas as pd
import yaml

S = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(S, "data")
SELF = "世纪"
COMP = ["长江探索", "长江行", "长航", "重轮", "美维", "黄金", "华夏", "楚天", "星际", "总统"]
ORDER = [SELF] + COMP
OTA = ["携程", "同程", "飞猪", "去哪儿", "美团", "大众点评", "途牛"]
CONTENT = ["小红书", "抖音", "视频号", "微博", "B站", "知乎", "快手", "微信公众号"]
PLATFORMS = OTA + CONTENT
LOW = 3.5
SHIPS = ["世纪梦想号", "世纪远航号", "世纪荣耀号", "世纪凯歌号", "世纪绿洲号", "世纪传奇号", "世纪江山如诗", "世纪之星", "世纪神话号", "世纪天子号"]
# 子话题（定稿表 6 的口径）
THEMES = {"餐饮": r"餐|吃|菜|自助|美食|口味", "岸上游览": r"岸上|景点|鬼城|丰都|大坝|小官山|白帝城|神女|三峡之巅",
          "价格/收费/自选项目": r"价格|价钱|贵|便宜|收费|服务费|小费|自费|折扣|几折|优惠|早鸟", "管家/服务人员": r"管家|服务员|领班|礼宾|工作人员|服务生",
          "客房/隔音": r"房间|客房|隔音|阳台|套房|床", "登船/接驳/行李": r"登船|上船|下船|接驳|接站|送站|码头|行李",
          "适老/亲子": r"父母|老人|爸妈|长辈|孩子|亲子|带娃|婆婆|老年", "上下水/选船攻略": r"上水|下水|选船|怎么选|攻略",
          "演艺/NPC/活动": r"演艺|NPC|npc|表演|演出|节目|活动", "客服/售后": r"客服|投诉|快递|退款|退票|改签|售后",
          "赠送重庆一日游": r"一日游", "升船机": r"升船机", "网络/WiFi": r"wifi|WiFi|WIFI|网络|信号"}
DISSAT = (r"差|不好|一般|遗憾|失望|不满|(?<![缓慢])慢(?![慢旅节悠])|贵|离谱|烦|难吃|冷冻|不新鲜|千篇一律|油腻|吵|老旧|鸡肋|赶|错误|漏列|"
          r"不敢恭维|缺点|美中不足|不太|太差|不稳定|拥挤|排队|坑")
CATS = ["行程履约", "产品体验", "服务投诉", "交易纠纷", "重大风险"]


def sentinel_db():
    return os.environ.get("CRUISE_SENTINEL_DB", os.path.join(DATA, "sentinel.db"))


def collect_db():
    return os.environ.get("CRUISE_COLLECT_DB", os.path.join(DATA, "collect.db"))


def _q(path, sql, params=()):
    if not os.path.exists(path):
        return pd.DataFrame()
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return pd.read_sql(sql, c, params=params)
    except Exception:
        return pd.DataFrame()
    finally:
        c.close()


def norm(t) -> str:
    return re.sub(r"\s+", "", str(t or ""))


@dataclass
class Week:
    start: str
    end: str

    @property
    def rng(self):
        return pd.Timestamp(self.start), pd.Timestamp(self.end)


def weeks(asof_sunday: str) -> tuple[Week, Week, Week]:
    e = pd.Timestamp(asof_sunday)
    w = Week((e - pd.Timedelta(days=6)).date().isoformat(), e.date().isoformat())
    p = Week((e - pd.Timedelta(days=13)).date().isoformat(), (e - pd.Timedelta(days=7)).date().isoformat())
    p2 = Week((e - pd.Timedelta(days=20)).date().isoformat(), (e - pd.Timedelta(days=14)).date().isoformat())
    return w, p, p2


@dataclass
class WeekData:
    W: Week
    P: Week
    P2: Week
    it: pd.DataFrame                    # 年初至本周日的全部条目（已去重复内容）
    ctrip: pd.DataFrame                 # 携程点评（同船同文去重）
    events: pd.DataFrame
    cases: pd.DataFrame
    watch: pd.DataFrame
    runs: pd.DataFrame
    names: dict
    watch_rules: list = field(default_factory=list)

    # ------------------------------------------------------------ 取数
    def win(self, wk: Week, df=None):
        df = self.it if df is None else df
        a, b = wk.rng
        return df[(df.d >= a) & (df.d <= b)]

    def ctrip_win(self, wk: Week, brand=None):
        a, b = wk.rng
        x = self.ctrip[(self.ctrip.d >= a) & (self.ctrip.d <= b)]
        return x if brand is None else x[x.brand == brand]

    def ytd(self, brand=None):
        a, b = pd.Timestamp(f"{self.W.end[:4]}-01-01"), pd.Timestamp(self.W.end)
        src = getattr(self, "ctrip_all", self.ctrip)
        x = src[(src.d >= a) & (src.d <= b)]
        return x if brand is None else x[x.brand == brand]


def load(asof_sunday: str) -> WeekData:
    W, P, P2 = weeks(asof_sunday)
    y0 = f"{W.end[:4]}-01-01"
    it = _q(sentinel_db(), "select * from items where date between ? and ?", (min(y0, P2.start), W.end))
    for c in ("engagement", "likes", "comments", "shares", "collects", "views", "rating", "rating_star", "risk_level", "promo", "brand_event", "needs_review"):
        if c in it:
            it[c] = pd.to_numeric(it[c], errors="coerce")
    if len(it):
        it = it[it.get("dup_of", pd.Series("", index=it.index)).fillna("") == ""].copy()
        it["d"] = pd.to_datetime(it.date, errors="coerce")
        it["brand"] = it.primary_brand.fillna("")
        it["t"] = (it.title.fillna("") + " " + it.text.fillna("")).str.replace(r"\s+", " ", regex=True).str.strip()
        it["k"] = it.t.map(norm).str[:60]
        # 同平台同文只计一次（同一内容被多个检索词命中、或转载）
        it = it.sort_values("d").drop_duplicates(["platform", "brand", "k"])
    else:
        it = pd.DataFrame(columns=["d", "brand", "t", "k", "platform", "source_type", "sentiment", "engagement", "rating"])
    ct = it[it.platform == "携程"].copy()
    ct["r"] = pd.to_numeric(ct.get("rating_star", ct.rating), errors="coerce").fillna(pd.to_numeric(ct.rating, errors="coerce"))
    ct_all = ct.copy()                                   # 年内口径：全部携程点评，不剔除重复（定稿附录 E6）
    ct = ct.drop_duplicates(["brand", "ships", "k"])
    names = display_names()
    ev = _q(sentinel_db(), "select * from events")
    cs = _q(sentinel_db(), "select * from cases")
    wh = _q(sentinel_db(), "select * from watch_hits")
    runs = _q(collect_db(), "select * from runs")
    for c in ("platform", "status", "started_at", "finished_at", "error", "rows"):
        if c not in runs:
            runs[c] = None
    rules = (yaml.safe_load(open(os.path.join(S, "config", "risk_rules.yaml"), encoding="utf-8")) or {}).get("case_watch") or []
    D = WeekData(W, P, P2, it, ct, ev, cs, wh, runs, names, rules)
    D.ctrip_all = ct_all
    return D


def display_names():
    E = yaml.safe_load(open(os.path.join(S, "config", "entities.yaml"), encoding="utf-8"))
    out = {b: (d.get("display") or b).split("（")[0] for b, d in E["brands"].items()}
    out["总统"] = "总统（七、八号）"
    return out


# ---------------------------------------------------------------- 表格
def _sent(g):
    v = g.sentiment.value_counts()
    return int(v.get("正面", 0)), int(v.get("中性", 0)), int(v.get("负面", 0))


def eng(g):
    """互动量：内容平台按互动，交易平台按“有用”数（likes）。"""
    if not len(g):
        return 0
    ota = g.platform.isin(OTA)
    return int(g[~ota].engagement.fillna(0).sum() + g[ota].likes.fillna(0).sum())


def platform_table(D: WeekData) -> list[dict]:
    out = []
    w, p = D.win(D.W), D.win(D.P)
    for pf in PLATFORMS:
        a = w[(w.brand == SELF) & (w.platform == pf)]
        b = p[(p.brand == SELF) & (p.platform == pf)]
        if pf == "携程":
            a, b = D.ctrip_win(D.W, SELF), D.ctrip_win(D.P, SELF)
        if not len(a) and not len(b):
            continue
        pos, neu, neg = _sent(a)
        row = dict(平台=pf, 本周条目=len(a), 内容评论="—" if pf in OTA else f"{int((a.source_type == '内容').sum())}/{int((a.source_type == '评论区').sum())}",
                   正面=pos, 中性=neu, 负面=neg, 本周互动=eng(a), 上周条目=len(b), 上周负面=_sent(b)[2], 上周互动=eng(b))
        if pf in OTA:
            r = pd.to_numeric(a.get("rating_star", a.rating), errors="coerce").dropna() if len(a) else pd.Series(dtype=float)
            row["均分"] = hu(r.mean(), 2) if len(r) else None
            row["低分"] = int((r < LOW).sum())
        out.append(row)
    return out


def brand_table(D: WeekData) -> list[dict]:
    rows = []
    wc, pc = D.win(D.W), D.win(D.P)
    for b in ORDER:
        cw, cp, y = D.ctrip_win(D.W, b), D.ctrip_win(D.P, b), D.ytd(b)
        aw, ap = wc[wc.brand == b], pc[pc.brand == b]
        kw, kp = aw[aw.platform.isin(CONTENT)], ap[ap.platform.isin(CONTENT)]
        rows.append(dict(品牌=D.names.get(b, b), key=b, 携程点评=len(cw), 本周均分=_avg(cw), 低分点评=int((cw.r < LOW).sum()), 上周携程点评=len(cp), 上周均分=_avg(cp),
                         年内点评=len(y), 年内均分=_avg(y), 年内低分占比=hu((y.r < LOW).mean() * 100, 1) if len(y) else None,
                         内容条目=len(kw), 内容互动=eng(kw), 上周内容条目=len(kp), 上周内容互动=eng(kp),
                         条目=len(aw), 负面=_sent(aw)[2], 互动=eng(aw), 上周条目=len(ap), 上周负面=_sent(ap)[2], 上周互动=eng(ap)))
    return rows


def hu(x, n=0):
    """四舍五入（不用银行家舍入），评分卡与各表同一口径。"""
    from decimal import ROUND_HALF_UP, Decimal
    return float(Decimal(str(round(float(x), 8))).quantize(Decimal(1).scaleb(-n), rounding=ROUND_HALF_UP))


def _avg(g):
    r = g.r.dropna() if len(g) and "r" in g else pd.Series(dtype=float)
    return hu(r.mean(), 2) if len(r) else None


# 分销/营销内容的识别（2026-12-17：旅行社、分销账号发的“参考价格”“春节航次价格”被当成了消费者声音；Gemini 复审补充特征词）
SELLER_RX = re.compile(r"参考价|价格表|报价|元/人|/人起|\d{3,}元?起|立减|特价|尾单|秒杀|抢购|下单|报名|预订|预定|订购|咨询(?:热线|电话|请)|私信|私聊|加[vV微]|[vV][xX]|微信号|"
                       r"客服电话|电话[:：]|热线|联系我|欢迎咨询|名额|余位|团期|班期|出团|代办|旅行社|旅游顾问|航次及价格|航次价格|价格全曝光|船期表|航期|评论区扣|拿行程|"
                       r"旅游推荐官|旅行推荐官|中老年团|小编|粉丝专享|专享福利|一价全含|一价全包")
NOISE_RX = re.compile(r"招聘|五险一金|朝九晚五|千元/月|[0-9]千-[0-9]+千|包吃住|诚聘|岗位职责|任职要求")   # 招聘启事等与口碑无关的内容


def is_seller(x) -> bool:
    return bool(SELLER_RX.search(str(x.get("t") if "t" in x else x.get("text") or "")))


def is_noise(x) -> bool:
    return bool(NOISE_RX.search(str(x.get("t") if "t" in x else x.get("text") or "")))


def ship_table(D: WeekData) -> list[dict]:
    rows = []
    w, p = D.win(D.W), D.win(D.P)
    nonoff = lambda g: g[~g.account_type.fillna("").str.contains("官方")]     # 分船的“全平台提及/互动”不含官方发布（Gemini 复审）
    sw, sp = nonoff(w[w.brand == SELF]), nonoff(p[p.brand == SELF])
    for sh in SHIPS:
        core = sh.replace("号", "")
        m = lambda df: df[df.ships.fillna("").str.contains(core) | df.t.str.contains(core)]
        cw, cp = D.ctrip_win(D.W, SELF), D.ctrip_win(D.P, SELF)
        qw, qp = cw[cw.ships.fillna("").str.contains(core)], cp[cp.ships.fillna("").str.contains(core)]
        mw = m(sw)
        rows.append(dict(船=sh, 携程点评=len(qw), 本周均分=_avg(qw), 低分=int((qw.r < LOW).sum()), 上周均分=_avg(qp), 上周点评=len(qp),
                         全平台提及=len(mw), 上周提及=len(m(sp)), 内容互动=eng(mw[mw.platform.isin(CONTENT)])))
    return rows


def dissat_mask(g):
    r = pd.to_numeric(g.get("rating_star", g.rating), errors="coerce")
    return (g.sentiment == "负面") | (r < LOW) | g.t.str.contains(DISSAT, regex=True)


def theme_table(D: WeekData) -> list[dict]:
    w, p = D.win(D.W), D.win(D.P)
    a, b = w[w.brand == SELF], p[p.brand == SELF]
    ind = w[w.platform.isin(CONTENT)]
    rows = []
    for k, pat in THEMES.items():
        ma, mb, mi = a[a.t.str.contains(pat, regex=True)], b[b.t.str.contains(pat, regex=True)], ind[ind.t.str.contains(pat, regex=True)]
        rows.append(dict(子话题=k, 本周提及=len(ma), 含不满=int(dissat_mask(ma).sum()) if len(ma) else 0, 上周提及=len(mb),
                         上周含不满=int(dissat_mask(mb).sum()) if len(mb) else 0, 行业内容平台提及=len(mi)))
    return sorted(rows, key=lambda r: -r["本周提及"])


def system_categories(D: WeekData, wk: Week) -> dict:
    g = D.win(wk)
    g = g[(g.brand == SELF) & (g.category.fillna("") != "")]
    return {c: int((g.category == c).sum()) for c in CATS}


def events_in(D: WeekData, wk: Week, brand=None, max_level=3) -> pd.DataFrame:
    e = D.events
    if not len(e):
        return e
    e = e[(e.last_date >= wk.start) & (e.last_date <= wk.end) & (pd.to_numeric(e.risk_level, errors="coerce") <= max_level)]
    return e if brand is None else e[e.brand == brand]


def coverage(D: WeekData) -> tuple[list[str], list[str]]:
    """本周采集成功的渠道、本周没有成功采集的渠道（台账口径）。"""
    r = D.runs
    if not len(r):
        return [], []
    ever = {re.sub(r"^TikHub·", "", x) for x in r[r.status.isin(["ok_new", "ok_no_new"])].platform}   # 从未成功过的渠道（未开通账号）不列为“未采到”（2026-12-17 业主：别写）
    r = r[(r.started_at.fillna("") >= D.W.start) & (r.started_at.fillna("") <= D.W.end + "T23:59:59")]
    ok = sorted({re.sub(r"^TikHub·", "", x) for x in r[r.status.isin(["ok_new", "ok_no_new"])].platform})
    bad = sorted(({re.sub(r"^TikHub·", "", x) for x in r.platform} - set(ok)) & ever)
    drop = {"传播追踪", "官方号", "热榜"}
    return [x for x in ok if x not in drop], [x for x in bad if x not in drop]


def first_collect_date(D: WeekData) -> str:
    r = D.runs
    return str(r.started_at.min())[:10] if len(r) else ""


# ---------------------------------------------------------------- 交给写作层的原帖
def item_view(r, iid, n=300) -> dict:
    rating = r.get("rating_star") if pd.notna(r.get("rating_star")) else r.get("rating")
    body = str(r.get("text") or "") if r.get("platform") in OTA else str(r.get("t") or "")     # 点评的标题是船名，正文里不重复
    body = re.sub(r"\s+", " ", body).strip()
    return dict(id=iid, item_id=r.get("item_id"), brand=r.get("brand"), platform=r.get("platform"), type=r.get("source_type"), date=str(r.get("date") or "")[:10],
                ship=str(r.get("ships") or ""), rating=None if pd.isna(rating) else float(rating), engagement=int(r.get("engagement") or 0),
                useful=int(r.get("likes") or 0) if r.get("platform") in OTA else None, sentiment=r.get("sentiment"),
                category=r.get("category") or "", subtype=r.get("subtype") or "", account=r.get("account_type") or "",
                reply=str(r.get("reply_text") or "").strip() if pd.notna(r.get("reply_text")) else "", text=body[:n], url=r.get("url") or "")


def self_candidates(D: WeekData) -> list[dict]:
    """世纪本周需要复核的条目：全部内容平台条目（用于意图分布）＋交易平台中负面、评分≤4.3、命中负面分类或含不满词的点评。"""
    w = D.win(D.W)
    a = w[w.brand == SELF]
    ota = a[a.platform.isin(OTA)]
    r = pd.to_numeric(ota.get("rating_star", ota.rating), errors="coerce")
    flagged = ota[(ota.sentiment == "负面") | (r <= 4.3) | (ota.category.fillna("") != "") | ota.t.str.contains(DISSAT, regex=True)]
    content = a[a.platform.isin(CONTENT)].sort_values("engagement", ascending=False).head(120)
    rows = pd.concat([flagged, content])
    return [item_view(x, f"i{i + 1}") for i, (_, x) in enumerate(rows.iterrows())]


def positive_candidates(D: WeekData, k=24) -> list[dict]:
    w = D.win(D.W)
    a = w[(w.brand == SELF) & (w.sentiment == "正面")]
    a = a[~a.account_type.fillna("").str.contains("官方") & ~a.t.str.contains(NOISE_RX) & ~(a.platform.isin(CONTENT) & a.t.str.contains(SELLER_RX))]   # 好评亮点只要消费者原声（Gemini 复审：混进了分销广告和招聘启事）
    staff = a[a.t.str.contains(r"管家|领班|服务员|经理|主管|NPC|小姐姐|小哥|[一-龥]{2,3}(?:管家|领班)", regex=True)]
    top = a[a.platform.isin(CONTENT)].sort_values("engagement", ascending=False).head(10)
    rest = a[a.platform.isin(OTA)].sort_values("likes", ascending=False).head(8)
    rows = pd.concat([staff.head(10), top, rest]).drop_duplicates("item_id").head(k)
    return [item_view(x, f"p{i + 1}") for i, (_, x) in enumerate(rows.iterrows())]


def competitor_material(D: WeekData, per_low=8, per_other=5, per_content=5) -> list[dict]:
    out = []
    w = D.win(D.W)
    n = 0
    for b in COMP:
        cw = D.ctrip_win(D.W, b).sort_values("r")
        low = cw[cw.r < 4.0].head(per_low)
        other = cw[~cw.index.isin(low.index)].sort_values("likes", ascending=False).head(per_other)
        others_ota = w[(w.brand == b) & w.platform.isin(OTA) & (w.platform != "携程")].head(3)
        content = w[(w.brand == b) & w.platform.isin(CONTENT)].sort_values("engagement", ascending=False).head(per_content)
        rows = pd.concat([low, other, others_ota, content])
        views = []
        for _, x in rows.iterrows():
            n += 1
            views.append(item_view(x, f"b{n}", 260))
        out.append(dict(brand=b, name=D.names.get(b, b), items=views))
    return out


def self_official(D: WeekData, k=12) -> list[dict]:
    w = D.win(D.W)
    a = w[(w.brand == SELF) & w.platform.isin(CONTENT) & (w.source_type == "内容")]
    off = a[a.account_type.fillna("").str.contains("官方")]
    rows = pd.concat([off.sort_values("engagement", ascending=False).head(8), a.sort_values("engagement", ascending=False).head(6)]).drop_duplicates("item_id").head(k)
    return [item_view(x, f"o{i + 1}", 240) for i, (_, x) in enumerate(rows.iterrows())]


def theme_quotes(D: WeekData, k=4) -> dict:
    """每个子话题本周世纪的原话摘录（含不满的在前），供写“要点”时概括用户说了什么。"""
    w = D.win(D.W)
    a = w[w.brand == SELF]
    out = {}
    for th, pat in THEMES.items():
        m = a[a.t.str.contains(pat, regex=True)]
        if not len(m):
            continue
        m = m.assign(_d=dissat_mask(m).astype(int)).sort_values(["_d", "engagement"], ascending=False).head(k)
        out[th] = [dict(platform=x.platform, rating=None if pd.isna(x.get("rating")) else x.get("rating"), dissat=int(x._d), text=x.t[:120]) for _, x in m.iterrows()]
    return out


def ship_quotes(D: WeekData, k=4) -> dict:
    cw = D.ctrip_win(D.W, SELF)
    out = {}
    for sh in SHIPS:
        q = cw[cw.ships.fillna("").str.contains(sh.replace("号", ""))].sort_values("r").head(k)
        if len(q):
            out[sh] = [dict(rating=None if pd.isna(x.r) else x.r, text=x.t[:120]) for _, x in q.iterrows()]
    return out


def completeness(D: WeekData) -> dict:
    """社交媒体数据是否覆盖整周：系统开始采集日期晚于周一时，该周社交媒体只含检索回溯到的部分内容；晚于周日则本周未采集。携程为全量回填。"""
    f = first_collect_date(D)
    w = D.win(D.W)
    has_social = bool(len(w[w.platform.isin(CONTENT)]))
    return {"社交媒体本周已采集": has_social, "社交媒体本周完整": not f or f <= D.W.start, "社交媒体上周完整": not f or f <= D.P.start, "携程完整": True, "系统开始采集": f}


# ---------------------------------------------------------------- 携程分项评分、出游类型、商家回复（2026-12-16 周报 v3）
SUBDIMS = ["邮轮服务", "邮轮餐饮", "邮轮住宿", "邮轮玩乐", "岸上活动", "岸上导游"]


def ctrip_detail(D: WeekData, start: str, end: str) -> pd.DataFrame:
    """携程点评明细（含分项评分、出游类型、商家回复），直接读采集库：引擎条目表不带这些字段。同船同文去重。"""
    import json as _j
    r = _q(collect_db(), "select brand, ship, publish_time, rating_5, content, reply_text, raw from reviews where platform='携程' and substr(publish_time,1,10) between ? and ?",
           (start, end))
    if not len(r):
        return pd.DataFrame(columns=["brand", "ship", "date", "r", "replied", "tour_type", "room", "photos", "content", "reply_text", "k"] + SUBDIMS)
    raw = r.raw.map(lambda s: _j.loads(s) if s else {})
    for k in SUBDIMS:
        r[k] = [pd.to_numeric((x.get("sub_scores") or {}).get(k), errors="coerce") for x in raw]
    r["tour_type"] = [x.get("tour_type") or "" for x in raw]
    r["room"] = [x.get("room") or "" for x in raw]
    r["photos"] = [int(x.get("photos") or 0) for x in raw]
    r["date"] = r.publish_time.str[:10]
    r["r"] = pd.to_numeric(r.rating_5, errors="coerce")
    r["replied"] = r.reply_text.fillna("").str.strip() != ""
    r["k"] = r.content.map(norm).str[:60]
    return r.drop_duplicates(["brand", "ship", "k"]).drop(columns=["raw"])


def subscore_table(D: WeekData) -> list[dict]:
    """各品牌本周携程分项评分均值（样本≥3条才给分）。"""
    x = ctrip_detail(D, D.W.start, D.W.end)
    rows = []
    for b in ORDER:
        g = x[x.brand == b]
        row = {"品牌": D.names.get(b, b), "key": b, "点评": len(g)}
        for k in SUBDIMS:
            v = g[k].dropna()
            row[k] = hu(v.mean(), 2) if len(v) >= 3 else None
        rows.append(row)
    return rows


def ship_subscores(D: WeekData) -> list[dict]:
    x = ctrip_detail(D, D.W.start, D.W.end)
    x = x[x.brand == SELF]
    rows = []
    for sh in SHIPS:
        g = x[x.ship.fillna("").str.contains(sh.replace("号", ""))]
        if not len(g):
            continue
        rows.append({"船": sh, "点评": len(g), **{k: (hu(g[k].dropna().mean(), 2) if g[k].notna().any() else None) for k in SUBDIMS}})
    return rows


def tour_types(D: WeekData) -> list[dict]:
    """世纪本周携程点评的出游类型分布与各类均分。"""
    x = ctrip_detail(D, D.W.start, D.W.end)
    x = x[(x.brand == SELF) & (x.tour_type != "")]
    out = []
    for t, g in x.groupby("tour_type"):
        out.append({"出游类型": t, "点评": len(g), "占比%": hu(len(g) / len(x) * 100, 1), "均分": hu(g.r.mean(), 2) if g.r.notna().any() else None,
                    "低分": int((g.r < LOW).sum())})
    return sorted(out, key=lambda r: -r["点评"])


def reply_rates(D: WeekData) -> dict:
    """各品牌携程商家回复率：本周与年内（%）。"""
    w = ctrip_detail(D, D.W.start, D.W.end)
    y = ctrip_detail(D, f"{D.W.end[:4]}-01-01", D.W.end)
    out = {}
    for b in ORDER:
        a, c = w[w.brand == b], y[y.brand == b]
        out[b] = {"本周": hu(a.replied.mean() * 100, 1) if len(a) else None, "年内": hu(c.replied.mean() * 100, 1) if len(c) else None,
                  "本周低分已回复": f"{int(a[a.r < LOW].replied.sum())}/{int((a.r < LOW).sum())}" if len(a) else "—"}
    return out


def reply_of(D: WeekData, item: dict) -> str:
    """该条携程点评的商家回复原文（无则空）。"""
    if item.get("platform") != "携程":
        return ""
    x = D.it[(D.it.platform == "携程") & (D.it.t.str[:40] == str(item.get("text") or "")[:40])]
    return str(x.reply_text.iloc[0]).strip() if len(x) and pd.notna(x.reply_text.iloc[0]) else ""


def comments_under(D: WeekData, post_item_ids: list[str], k=8) -> list[dict]:
    """帖子下的一级评论（按点赞排序）。"""
    if not post_item_ids or "parent_id" not in D.it:
        return []
    c = D.win(D.W)                                       # 只要本周的评论（Gemini 复审：12 月的帖子下混进了 2—6 月的旧评论）
    c = c[(c.source_type == "评论区") & c.parent_id.isin(post_item_ids)].sort_values("likes", ascending=False).head(k)
    return [dict(platform=r.platform, date=str(r.date)[:10], likes=int(r.likes or 0), text=str(r.t)[:120], sentiment=r.sentiment) for r in c.itertuples()]


def hot_comments(D: WeekData, brand=SELF, k=12) -> list[dict]:
    """本周该品牌帖子下点赞最高的评论（评论区观点）。"""
    w = D.win(D.W)
    posts = w[(w.brand == brand) & (w.source_type == "内容")].item_id.tolist()
    c = w[(w.source_type == "评论区") & w.parent_id.isin(posts)] if posts and "parent_id" in w else w.iloc[0:0]      # 只要本周的评论
    c = c[~c.t.str.contains(NOISE_RX)].sort_values(["likes", "engagement"], ascending=False)
    return [item_view(r, f"h{i + 1}", 200) | {"likes": int(r.get("likes") or 0)} for i, (_, r) in enumerate(c.head(k).iterrows())]


def competitor_key_reviews(D: WeekData, per=3) -> list[dict]:
    """竞品本周重点点评：每家最低分的几条（低于 4 分）与“有用”数最高的一条。"""
    out = []
    for b in COMP:
        cw = D.ctrip_win(D.W, b)
        low = cw[cw.r < 4.0].sort_values("r").head(per)
        top = cw[~cw.index.isin(low.index)].sort_values("likes", ascending=False).head(1)
        for _, x in pd.concat([low, top]).iterrows():
            out.append(item_view(x, f"k{len(out) + 1}", 220))
    return out


# ---------------------------------------------------------------- v3：评审意见（Codex、Gemini 2026-12-16）带来的补充
def clip(t, n) -> str:
    """按句子截取：不超过 n 字，尽量在句号、问号、感叹号、分号处断开，其次逗号；截断处加省略号。"""
    t = re.sub(r"\s+", " ", str(t or "")).strip()
    if len(t) <= n:
        return t
    cut = max(t.rfind(ch, 0, n) for ch in "。！？；!?;")
    if cut < n * 0.5:
        cut = max(t.rfind(ch, 0, n) for ch in "，,、 ")
    return (t[:cut + 1] if cut >= n * 0.4 else t[:n]).rstrip("，,、 ") + "…"


def is_official(x: dict) -> bool:
    return "官方" in str(x.get("account") or "")


_CT_CACHE: dict = {}


def ctrip_index(D: WeekData) -> dict:
    """携程点评的附加字段（出游类型、房型、照片数、分项评分、商家回复），按“品牌+正文前40字”查。"""
    key = (D.W.end,)
    if key not in _CT_CACHE:
        x = ctrip_detail(D, f"{D.W.end[:4]}-01-01", D.W.end)
        _CT_CACHE[key] = {(r.brand, norm(r.content)[:40]): r for r in x.itertuples()} if len(x) else {}
    return _CT_CACHE[key]


def enrich(D: WeekData, items: list[dict]) -> list[dict]:
    """给携程条目补上出游类型、房型、照片、分项评分、商家回复。"""
    idx = ctrip_index(D)
    for x in items:
        if x.get("platform") != "携程":
            continue
        nt = norm(x.get("text"))
        r = next((idx[(x.get("brand"), nt[o:o + 40])] for o in range(0, 16) if (x.get("brand"), nt[o:o + 40]) in idx), None)
        if r is None:
            continue
        x["tour_type"], x["room"], x["reply"] = r.tour_type, r.room, str(r.reply_text or "").strip()
        x["subs"] = {k: getattr(r, k) for k in SUBDIMS if pd.notna(getattr(r, k))}
        x["photos"] = int(r.photos or 0)
    return items


def theme_table_reviewed(D: WeekData, dissat: list) -> list[dict]:
    """子话题：只统计消费者声音（剔除官方账号发布）；“含不满”只算复核确认的不满条目（评审意见：关键词粗匹配会把攻略、好评算进不满）。"""
    w, p = D.win(D.W), D.win(D.P)
    keep = lambda g: g[~g.account_type.fillna("").str.contains("官方")]
    a, b = keep(w[w.brand == SELF]), keep(p[p.brand == SELF])
    ind = keep(w[w.platform.isin(CONTENT)])
    # 复核不满：按复核给出的子话题计（2026-12-16 评审：一条只抱怨岸上行程的点评顺带夸了餐饮，被关键词算成了餐饮不满）；没有复核子话题时才按关键词
    by_topic = Counter(x.get("话题") or x.get("子话题") for x in dissat if isinstance(x, dict) and (x.get("话题") or x.get("子话题")))   # 与 1.2 一览表同一话题（事件成员按事件话题）
    ds = pd.Series([str(x.get("text") if isinstance(x, dict) else x) for x in dissat if not (isinstance(x, dict) and x.get("子话题"))], dtype=str)
    rows = []
    for k, pat in THEMES.items():
        ma, mb, mi = a[a.t.str.contains(pat, regex=True)], b[b.t.str.contains(pat, regex=True)], ind[ind.t.str.contains(pat, regex=True)]
        rows.append(dict(子话题=k, 本周提及=len(ma), 含不满=by_topic.get(k, 0) + (int(ds.str.contains(pat, regex=True).sum()) if len(ds) else 0), 上周提及=len(mb),
                         行业内容平台提及=len(mi)))
    return sorted(rows, key=lambda r: (-r["含不满"], -r["本周提及"]))


def official_split(D: WeekData) -> dict:
    """世纪本周内容平台：官方发布与消费者/达人内容分开统计（条数、互动）。"""
    w = D.win(D.W)
    a = w[(w.brand == SELF) & w.platform.isin(CONTENT)]
    off = a.account_type.fillna("").str.contains("官方")
    return {"官方条数": int(off.sum()), "官方互动": eng(a[off]), "非官方条数": int((~off).sum()), "非官方互动": eng(a[~off]),
            "按平台": {pf: {"官方互动": eng(g[g.account_type.fillna("").str.contains("官方")]), "官方条数": int(g.account_type.fillna("").str.contains("官方").sum())}
                     for pf, g in a.groupby("platform")}}


def ship_ytd(D: WeekData) -> dict:
    y = D.ytd(SELF)
    out = {}
    for sh in SHIPS:
        g = y[y.ships.fillna("").str.contains(sh.replace("号", ""))]
        out[sh] = {"年内点评": len(g), "年内均分": _avg(g), "年内低分率": hu((g.r < LOW).mean() * 100, 1) if len(g) else None}
    return out


def theme_history(D: WeekData, theme: str) -> dict:
    """世纪年内携程点评中某子话题的提及数、低分数与含不满词数（用于判断偶发还是反复）。"""
    pat = THEMES.get(theme)
    if not pat:
        return {}
    y = D.ytd(SELF)
    m = y[y.t.str.contains(pat, regex=True)]
    if not len(m):
        return {"子话题": theme, "年内提及": 0}
    four = m[m.d >= pd.Timestamp(D.W.end) - pd.Timedelta(days=27)]
    return {"子话题": theme, "年内提及": len(m), "年内低分": int((m.r < LOW).sum()), "年内低分占比%": hu((m.r < LOW).mean() * 100, 1),
            "近4周提及": len(four), "近4周低分": int((four.r < LOW).sum())}


def hotlist_week(D: WeekData) -> list[dict]:
    h = _q(collect_db(), "select platform, board, rank, word, matched_brand, ts from hotlist_snapshots where substr(ts,1,10) between ? and ? and coalesce(matched_brand,'')!=''",
           (D.W.start, D.W.end))
    if not len(h):
        return []
    h = h.sort_values("rank").drop_duplicates(["platform", "word"])
    return [dict(平台=r.platform + (r.board or ""), 最高排名=int(r.rank), 词条=r.word, 关联=r.matched_brand, 日期=str(r.ts)[:10]) for r in h.head(10).itertuples()]


def index_week(D: WeekData) -> list[dict]:
    """抖音第三方热度：主关键词本周日均与上周日均（最近一天为 0 视为未出数，不计）。"""
    d = _q(collect_db(), "select date, keyword, metric, value from index_daily where provider='tikhub' and status='ok' and value is not null and date between ? and ?",
           (D.P.start, D.W.end))
    out = []
    if not len(d):
        return out
    d = d[d.keyword.isin(["世纪游轮", "三峡游轮"])]
    for (kw, m), g in d.groupby(["keyword", "metric"]):
        g = g.sort_values("date")
        while len(g) > 1 and g.iloc[-1].value == 0 and (g.value > 0).any():
            g = g.iloc[:-1]
        a, b = g[g.date >= D.W.start], g[g.date <= D.P.end]
        name = "搜索热度" if m.endswith("search_hot_list") else "综合热度" if m.endswith("hot_list") else m
        if len(a):
            out.append({"关键词": kw, "指标": name, "本周日均": hu(a.value.mean(), 0), "本周峰值": hu(a.value.max(), 0),
                        "上周日均": hu(b.value.mean(), 0) if len(b) else None, "本周天数": len(a)})
    return out


def competitor_voices(D: WeekData, low_per=2, high_per=1) -> list[dict]:
    """竞品代表原声：每家本周低于 4 分的点评（痛点）与最高分且最长的一条（亮点）。"""
    out = []
    for b in COMP:
        cw = D.ctrip_win(D.W, b)
        if not len(cw):
            continue
        bad = dissat_mask(cw) | (cw.r < 3.0)
        low = cw[bad].sort_values(["r", "likes"], ascending=[True, False]).head(low_per)                 # 痛点：文字写出不满（低分优先）
        bad = bad | cw.t.str.contains(r"咸|辣|油腻|太少|不足|问题|抱怨|吐槽|拥挤|排队|嘈杂|不方便|没有|可惜|但是|不过", regex=True)
        hi = cw[(cw.r >= 5) & ~bad & (cw.sentiment == "正面") & (cw.t.str.len() >= 25)].assign(_n=lambda g: g.t.str.len()).sort_values("_n", ascending=False).head(high_per)
        for kind, g in (("痛点", low), ("亮点", hi)):
            for _, x in g.iterrows():
                out.append(dict(item_view(x, f"v{len(out) + 1}", 400), 类型=kind))
    return out


RISKWORDS = r"滑倒|摔|跌|受伤|骨折|安全|隐患|危险|凸起|油腻|湿滑|中毒|拉肚子|投诉|维权|欺诈|骗|宣传不符|与宣传|差距大|落差|退款"


SAFETY = r"滑倒|摔|跌倒|受伤|骨折|碰伤|磕伤|安全|隐患|危险|凸起|湿滑|中毒|拉肚子|变质|异味"


def focus_clip(t, n=200, pat=RISKWORDS, first=SAFETY) -> str:
    """长文围绕风险或不满关键词截取（评审：竞品二级事件从开头截取，丢掉了安全隐患原话）；安全、卫生类词优先于一般不满词（Gemini 复审：先命中“落差”截丢了摔伤原话）。"""
    t = re.sub(r"\s+", " ", str(t or "")).strip()
    if len(t) <= n:
        return t
    m = (re.search(first, t) if first else None) or re.search(pat, t) or re.search(DISSAT, t)
    if not m:
        return clip(t, n)
    start = max(t.rfind(ch, 0, m.start()) for ch in "。！？；!?;\n") + 1
    start = max(0, min(start, m.start() - 10))
    seg = clip(t[start:], n)
    return ("…" if start > 0 else "") + seg


def name_clip(t, name, n=90) -> str:
    """含人名的那一句。"""
    t = re.sub(r"\s+", " ", str(t or "")).strip()
    i = t.find(name)
    if i < 0 or len(t) <= n:
        return clip(t, n)
    start = max(t.rfind(ch, 0, i) for ch in "。！？；!?;，,") + 1
    return ("…" if start > 0 else "") + clip(t[start:], n)


def voice_material(D: WeekData, k_posts=80, k_comments=40, k_ota=40, k_off=10) -> dict:
    """“舆情内容分析”的材料（2026-12-17 业主：舆情监测的核心是看舆情表达了什么）：
    本周世纪相关的非官方内容——各社交平台帖子（按互动）、评论区评论（按点赞）、交易平台点评（先低分、再按篇幅）；官方账号发布单列并附其下评论。"""
    w = D.win(D.W)
    a = w[w.brand == SELF]
    a = a[~a.t.str.contains(NOISE_RX)]
    off = a.account_type.fillna("").str.contains("官方")
    soc = a[a.platform.isin(CONTENT) & ~off]
    posts = soc[soc.source_type == "内容"].sort_values("engagement", ascending=False).head(k_posts)
    posts_ids = w[(w.brand == SELF) & (w.source_type == "内容")].item_id.tolist()
    coms = w[w.platform.isin(CONTENT) & (w.source_type == "评论区") & ((w.brand == SELF) | (w.parent_id.isin(posts_ids) if "parent_id" in w else False))]
    coms = coms[~coms.t.str.contains(NOISE_RX)].sort_values("likes", ascending=False).head(k_comments)   # 世纪帖子下的评论即使没写品牌名也算（漏过“维京性价比更高”的比价评论）
    ota = a[a.platform.isin(OTA)].copy()
    if len(ota):
        ota["_r"] = pd.to_numeric(ota.get("rating_star", ota.rating), errors="coerce").fillna(5)
        ota["_n"] = ota.t.str.len()
        ota = ota[ota._n >= 12].sort_values(["_r", "_n"], ascending=[True, False]).head(k_ota)
    voices = []
    for df in (posts, coms, ota):
        for _, x in df.iterrows():
            v = item_view(x, f"v{len(voices) + 1}", 220)
            v["full"] = item_view(x, "", 2000)["text"]
            v["who"] = x.get("account_type") or ("消费者" if x.get("platform") in OTA else "用户")
            if x.get("platform") in CONTENT and x.get("source_type") == "内容" and is_seller(x):
                v["who"] = "分销/营销账号"
            v["likes"] = int(x.get("likes") or 0)
            voices.append(v)
    offp = a[a.platform.isin(CONTENT) & off & (a.source_type == "内容")].sort_values("engagement", ascending=False).head(k_off)
    official = []
    for i, (_, x) in enumerate(offp.iterrows()):
        v = item_view(x, f"o{i + 1}", 160)
        v["full"] = item_view(x, "", 2000)["text"]
        v["comments"] = comments_under(D, [x["item_id"]], 3)
        official.append(v)
    n_seller = sum(1 for v in voices if v["who"] == "分销/营销账号")
    return dict(voices=voices, official=official, n_seller=n_seller, n_posts=int(len(soc[soc.source_type == "内容"])), n_comments=int(len(coms)),
                n_ota=int(len(a[a.platform.isin(OTA)])), n_official=int(len(a[a.platform.isin(CONTENT) & off & (a.source_type == "内容")])))


# ---------------------------------------------------------------- 信号指标（2026-12-17 起：run_tikhub.py signals 每日采集）
def search_intents(D: WeekData, keywords=("世纪游轮", "三峡游轮")) -> dict:
    """小红书搜索联想词（消费者在搜什么）：本周内最近一次快照；与上周最近一次快照比，标出新出现的词。"""
    try:
        s = _q(collect_db(), "select date, platform, keyword, rank, suggestion from search_suggest where platform='xhs' and date between ? and ?", (D.P.start, D.W.end))
    except Exception:
        return {}
    out = {}
    for kw in keywords:
        g = s[s.keyword == kw] if len(s) else s
        if not len(g):
            continue
        cur = g[g.date >= D.W.start]
        if not len(cur):
            continue
        last = cur[cur.date == cur.date.max()].sort_values("rank")
        prev = g[g.date <= D.P.end]
        prevw = set(prev[prev.date == prev.date.max()].suggestion) if len(prev) else set()
        out[kw] = [dict(词=r.suggestion, 新出现=bool(prevw) and r.suggestion not in prevw) for r in last.itertuples()][:12]
    return out


def xhs_index_week(D: WeekData, keywords=None) -> list[dict]:
    """小红书关键词搜索指数与笔记数（蒲公英）：本周日均与上周日均。"""
    try:
        d = _q(collect_db(), "select date, keyword, metric, value from index_daily where provider='xhs_pgy' and value is not null and date between ? and ?", (D.P.start, D.W.end))
    except Exception:
        return []
    out = []
    if not len(d):
        return out
    d["value"] = pd.to_numeric(d.value, errors="coerce")
    for kw, g in d[d.metric.isin(["小红书搜索指数", "小红书笔记数"])].groupby("keyword"):
        if keywords and kw not in keywords:
            continue
        row = {"关键词": kw}
        for m, k in (("小红书搜索指数", "搜索"), ("小红书笔记数", "笔记")):
            x = g[g.metric == m]
            a, b = x[x.date >= D.W.start], x[x.date <= D.P.end]
            row[f"{k}本周日均"] = hu(a.value.mean(), 0) if len(a) else None
            row[f"{k}上周日均"] = hu(b.value.mean(), 0) if len(b) else None
            row[f"{k}天数"] = len(a)
        if row["搜索本周日均"] is not None or row["笔记本周日均"] is not None:
            out.append(row)
    return sorted(out, key=lambda r: -(r["搜索本周日均"] or 0))


def weibo_topics_week(D: WeekData, k=6) -> list[dict]:
    """微博品牌相关话题的累计阅读量与讨论量（本周最近一次快照；有上周快照时给出增量）。"""
    try:
        t = _q(collect_db(), "select date, topic, read_count, discuss_count, keyword from topic_stats where platform='weibo' and date between ? and ?", (D.P.start, D.W.end))
    except Exception:
        return []
    if not len(t):
        return []
    cur = t[t.date >= D.W.start]
    if not len(cur):
        return []
    last = cur[cur.date == cur.date.max()]
    prev = t[t.date <= D.P.end]
    prev = prev[prev.date == prev.date.max()] if len(prev) else prev
    pm = {r.topic: r for r in prev.itertuples()} if len(prev) else {}
    out = []
    for r in last.sort_values("read_count", ascending=False).itertuples():
        p = pm.get(r.topic)
        out.append(dict(话题=f"#{r.topic}#", 关键词=r.keyword, 阅读=int(r.read_count or 0), 讨论=int(r.discuss_count or 0),
                        本周新增阅读=(int(r.read_count or 0) - int(p.read_count or 0)) if p is not None else None))
    return out[:k]
