"""大众点评（H5 m.dianping.com）：门店(POI)发现 + 评价采集。

实测（2026-12-15，未登录，无账号）：
- m.dianping.com 的搜索页、营业中门店页都 302 到 mlogin.dianping.com/mlogin/smslogin（必须登录）；
  已关门门店页可匿名打开，品类接口 /an/gear/dpmapp/api/poi/breadcrumb 返回城市 + 三级品类（已实测结构）。
- 全部评价页 m.dianping.com/review-list/index.html?referid=<门店>&merge=1 由页面 JS 调
  mapi.dianping.com/mapi/review/outsidesiftedreviewlist.bin（页面自带 mtgsig/optimus 参数），未登录返回 403。
  返回结构取自该页面公开 JS（list[] / nextStartIndex / isEnd / reviewAbstractList[]；
  条目 mainId、star(0–50)、content|richContent、time|actionNote、pictures[]、feedUser.source、feedScoreList）。
  merge=1 时列表含美团用户的评价，feedUser.source 标注来源（如“来自美团”）——没有找到跨端共享评价ID。
- H5 评价正文是 JSON 明文；PC 站（www.dianping.com）的 svgmtsi/woff 字形替换不在本采集路径上。
  若正文出现私有区字形（U+E000–U+F8FF）或 svgmtsi，解析器抛 LayoutChanged，不做反混淆。
- 登录：account.dianping.com/pclogin 默认显示“大众点评APP扫码”二维码（移动端上下文也能渲染，已实测截图）。

规则：只打开页面、读取页面自己发出的接口响应；遇验证页立即 Blocked；不识别/拖动滑块，不伪造签名。
"""
from __future__ import annotations

import datetime as dt
import json
import re
from typing import Any, Iterator, Optional
from urllib.parse import quote, unquote

from base import BaseCrawler
from browser import GENERIC_CHALLENGE, Recorder, check_challenge, first, goto, save_raw, scroll
from common import AuthExpired, Blocked, LayoutChanged, Review, Target, author_hash, infer_brand_ship, norm_date, now

SEARCH_URL = "https://m.dianping.com/shoplist/{city}/search?keyword={kw}"
SHOP_URL = "https://m.dianping.com/shop/{sid}"
LIST_URL = "https://m.dianping.com/review-list/index.html?notitlebar=1&refertype=0&referid={sid}&selecttab=0&merge=1"
LIST_RX = r"/mapi/review/outsidesiftedreviewlist\.bin"
CRUMB_RX = r"/an/gear/dpmapp/api/poi/breadcrumb"
SEARCH_RX = r"m\.dianping\.com/.*(search|shoplist)|mapi\.dianping\.com/.*search"
LOGIN_WALL = re.compile(r"mlogin\.dianping\.com|account\.dianping\.com/(pc)?login|passport\.meituan\.com")
DEFAULT_CITIES = {"重庆": 9, "宜昌": 179}
DEFAULT_KEYWORDS = ["世纪游轮", "三峡游轮", "长江游轮"]
RELEVANT = re.compile(r"游轮|邮轮|游船|码头|港|客运|三峡|长江")


# ================================================================ 纯解析函数（离线可测）
PUA = re.compile(r"[-]")


def obfuscated(text: Any) -> bool:
    """字体反爬（svgmtsi 标签 / woff 私有区字形）特征。命中时不解析、不还原。"""
    t = str(text or "")
    return "svgmtsi" in t or len(PUA.findall(t)) >= 2


def rel_date(v: Any, today: Optional[dt.datetime] = None) -> str:
    """点评/美团时间文案 → ISO：'刚刚' '5分钟前' '3小时前' '昨天 12:00' '前天' '3天前' '2026-12-01' '12-01' '更新于2026.12.01'、毫秒时间戳。"""
    if v is None or v == "":
        return ""
    if isinstance(v, (int, float)) or (isinstance(v, str) and v.strip().isdigit()):
        return norm_date(v)
    s = str(v).strip()
    t = today or now()
    if re.search(r"刚刚|\d+\s*秒前|\d+\s*分钟前", s):
        return t.date().isoformat()
    m = re.search(r"(\d+)\s*小时前", s)
    if m:
        return (t - dt.timedelta(hours=int(m.group(1)))).date().isoformat()
    for word, back in (("今天", 0), ("昨天", 1), ("前天", 2)):
        if word in s:
            return (t - dt.timedelta(days=back)).date().isoformat()
    m = re.search(r"(\d+)\s*天前", s)
    if m:
        return (t - dt.timedelta(days=int(m.group(1)))).date().isoformat()
    m = re.search(r"\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?(?:\s*\d{1,2}:\d{2}(?::\d{2})?)?", s)
    if m:
        return norm_date(re.sub(r"(日)(\d)", r"\1 \2", m.group(0)))
    m = re.search(r"(?<!\d)\d{1,2}[-/.月]\d{1,2}日?(?!\d)", s)
    if m:
        return norm_date(m.group(0))
    return ""


def to_int(v: Any) -> int:
    """'赞 12' '1.2万' 12 → int。"""
    if isinstance(v, bool) or v is None:
        return 0
    if isinstance(v, (int, float)):
        return int(v)
    m = re.search(r"(\d+(?:\.\d+)?)\s*(万|w|W)?", str(v))
    if not m:
        return 0
    x = float(m.group(1))
    return int(x * 10000) if m.group(2) else int(x)


def star_to_5(v: Any) -> Optional[float]:
    """美团/点评星级常见 0–50（10=1星，45=4.5星）；≤5 视为已是 5 分制；0/空=未打分。"""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if x <= 0:
        return None
    return round(x / 10, 1) if x > 5 else x


def rich_text(v: Any) -> str:
    """点评富文本 → 纯文本。支持字符串、JSON 字符串 {"richtextlist":[{"text":..}]}、wx-rich-text 节点树 {children:[...]}。"""
    if v is None:
        return ""
    if isinstance(v, str):
        s = v.strip()
        if s.startswith("{") and "richtextlist" in s:
            try:
                return rich_text(json.loads(s))
            except Exception:
                return s
        return v
    if isinstance(v, list):
        return "".join(rich_text(x) for x in v)
    if isinstance(v, dict):
        if isinstance(v.get("richtextlist"), list):
            return "".join(str(x.get("text") or "") for x in v["richtextlist"] if isinstance(x, dict))
        if v.get("name") == "br":
            return "\n"
        if v.get("type") == "text" or ("text" in v and not v.get("children")):
            return str(v.get("text") or "")
        if "children" in v:
            return rich_text(v["children"])
    return ""


def link_id(item: dict, other: str) -> str:
    """平台若在评价上给出另一端的评价ID（如 mtReviewId / dpReviewId），返回 '<端>:<ID>'；实测接口里未见此类字段。"""
    pre = {"meituan": r"(mt|meituan)", "dianping": r"(dp|dianping)"}[other]
    for k, v in (item or {}).items():
        if v not in (None, "", 0) and re.fullmatch(pre + r"_?(review|comment|feedback)?_?id", str(k), re.I):
            return f"{'mt' if other == 'meituan' else 'dp'}:{v}"
    return ""


def poi_kind(category: str, title: str = "") -> str:
    """POI 归类，供分析区分“码头/停车/交通”投诉与“船上服务”：pier | travel_agency | cruise | attraction | other。"""
    c, t = category or "", title or ""
    if re.search(r"港口|码头|客运|交通设施|停车", c) or re.search(r"码头|港$|港\)|客运|停车场", t):
        return "pier"
    if re.search(r"旅行社|旅游服务", c) or re.search(r"旅行社|国旅|旅游公司", t):
        return "travel_agency"
    if re.search(r"游轮|邮轮|游船|船", c) or re.search(r"游轮|邮轮|游船|号$", t):
        return "cruise"
    if re.search(r"景点|景区|周边游|游玩", c):
        return "attraction"
    return "other"


def parse_breadcrumb(obj: Any) -> dict:
    """/an/gear/dpmapp/api/poi/breadcrumb（已实测）→ 城市、品类路径。"""
    d = first(obj, "data")
    if not isinstance(d, dict) or "cat" not in d:
        raise LayoutChanged("点评门店品类接口结构变化：缺少 data.cat")
    path = []
    for chain in d.get("cat") or []:
        names = [str(x.get("categoryName") or "") for x in (chain or []) if isinstance(x, dict)]
        if names:
            path = names
            break
    city = d.get("city") or {}
    return dict(city=str(city.get("cityName") or ""), city_id=city.get("cityId"), category_path=path,
                poi_category=">".join(path), region=str(d.get("regionName") or ""))


def parse_review_list(obj: Any) -> tuple[list[dict], dict]:
    """outsidesiftedreviewlist.bin 响应 → (条目, 元信息)。页面 JS 同时兼容 {list:[]} 与 {data:{list:[]}} 两种包法。"""
    if not isinstance(obj, dict):
        raise LayoutChanged("点评评价列表接口返回的不是 JSON 对象")
    if obj.get("code") in (401, 419) or str(first(obj, "data.code", default="")) in ("401", "419"):
        raise AuthExpired("点评评价列表要求登录（code 419）")
    body = obj["data"] if isinstance(obj.get("data"), dict) and isinstance(obj["data"].get("list"), list) else obj
    lst = body.get("list")
    if not isinstance(lst, list):
        raise LayoutChanged(f"点评评价列表结构变化：缺少 list（键：{sorted(body)[:12]}）")
    tabs = [dict(rank_type=x.get("rankType"), name=str(x.get("name") or ""), count=x.get("count"))
            for x in (body.get("reviewAbstractList") or []) if isinstance(x, dict)]
    meta = dict(next_start=body.get("nextStartIndex"), is_end=bool(body.get("isEnd")), tabs=tabs,
                total=first(body, "totalCount", "reviewCount", "recordCount"))
    return [x for x in lst if isinstance(x, dict)], meta


def newest_tab(tabs: list[dict]) -> Optional[dict]:
    for x in tabs or []:
        if "最新" in (x.get("name") or ""):
            return x
    return None


def review_fields(item: dict, today: Optional[dt.datetime] = None) -> dict:
    """一条点评评价 → Review 字段（不含对象信息）。不保存昵称/头像/用户ID，只存不可逆摘要。"""
    rid = first(item, "mainId", "reviewId", "id")
    if rid in (None, ""):
        raise LayoutChanged(f"点评评价条目缺少 mainId（键：{sorted(item)[:15]}）")
    title = rich_text(first(item, "contentTitle", default=""))
    text = rich_text(first(item, "richContent", default="")) or rich_text(first(item, "content", "reviewBody", default=""))
    if obfuscated(text):
        raise LayoutChanged("点评评价正文为字体混淆文本（私有区字形/svgmtsi）。按规则不做反混淆或 OCR；请确认走的是 H5 接口而不是 PC 页面")
    time_text = first(item, "time", "actionNote", "lastTimeStr", "addTime", default="")
    star = first(item, "star", "accurateStar", default=None)
    user = item.get("feedUser") or {}
    src = str(user.get("source") or "")
    origin = "meituan" if ("美团" in src or str(item.get("platform")) == "2") else "dianping"
    reply = rich_text(first(item, "shopReply.content", "shopReply", "merchantReply.content", "merchantReply", "replyContent", default=""))
    append = first(item, "followReview", "appendReview", "addReview", default=None)
    append_text = rich_text(append.get("content") if isinstance(append, dict) else append)
    pics = first(item, "pictures", "reviewPics", default=[]) or []
    who = user.get("userIdentifier") or user.get("userId") or user.get("userNickName") or item.get("userNickName") or ""
    raw = dict(api="outsidesiftedreviewlist", main_id=str(rid), feed_type=item.get("feedType"), review_type=item.get("reviewType"),
               star=star, sub_scores=item.get("feedScoreList"), price=item.get("price"), title=title,
               tags=[rich_text(x) for x in (item.get("richTags") or [])][:10], time_text=str(time_text),
               origin_note=src, origin_platform=origin, pictures=len(pics) if isinstance(pics, list) else 0)
    return dict(review_id=str(rid), content=(title + "\n" + text).strip() if title and title not in text else text.strip(),
                publish_time=rel_date(time_text, today), rating_raw=star, rating_scale="5star", rating_5=star_to_5(star),
                reply_text=reply.strip(), append_text=append_text.strip(),
                append_time=rel_date(append.get("time") if isinstance(append, dict) else "", today),
                likes=to_int(first(item, "likeCount", "flowerTotal", "flowerCount", "flowerTotalStr", default=0)),
                has_media=bool(pics), author_hash=author_hash(who), native_link_id=link_id(item, "meituan"), raw=raw)


def parse_search_links(links: list[dict]) -> list[dict]:
    """搜索结果页 <a> 链接 → 门店（m.dianping.com/shop/<ID> 或 shopinfo/<ID>）。"""
    out: dict[str, dict] = {}
    for a in links or []:
        m = re.search(r"dianping\.com/(?:shop|shopinfo)/([A-Za-z0-9]+)", str(a.get("href") or ""))
        if not m or m.group(1) in out:
            continue
        lines = [x.strip() for x in str(a.get("text") or "").splitlines() if x.strip()]
        if lines:
            out[m.group(1)] = dict(shop_id=m.group(1), title=lines[0][:80], snippet=" ".join(lines[1:4])[:120])
    return list(out.values())


def parse_search_json(obj: Any) -> list[dict]:
    """搜索接口 JSON（结构未实测）→ 门店：递归找同时有门店ID键和名称键的对象。"""
    out: dict[str, dict] = {}

    def walk(x: Any, depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(x, dict):
            sid = first(x, "shopUuid", "shopuuid", "shopId", "shopid")
            name = first(x, "shopName", "name", "title")
            if sid not in (None, "", 0) and isinstance(name, str) and name:
                out.setdefault(str(sid), dict(shop_id=str(sid), title=name[:80],
                                              category=str(first(x, "categoryName", "mainCategoryName", "cateName", default="")),
                                              snippet=str(first(x, "regionName", "address", default=""))[:60]))
            for v in x.values():
                walk(v, depth + 1)
        elif isinstance(x, list):
            for v in x:
                walk(v, depth + 1)
    walk(obj)
    return list(out.values())


class PageRecorder(Recorder):
    """美团/点评的正常页面都会加载安全 SDK（s0.meituan.net/mxx/yoda/yoda.seed.js），通用 Recorder 会把这个脚本
    当成验证页。这里只把“文档/接口”响应里的验证地址算作验证页；监听器固定为一个函数，便于摘除。"""

    def __init__(self, page, patterns: list[str]):
        self.rx = [re.compile(p) for p in patterns]
        self.items = []
        self.page = page
        self._h = lambda r: self._on(r)
        page.on("response", self._h)

    def _on(self, r) -> None:
        try:
            rt = r.request.resource_type
        except Exception:
            rt = ""
        if rt not in ("document", "xhr", "fetch") and GENERIC_CHALLENGE.search(r.url):
            return
        super()._on(r)

    def take(self, pattern: Optional[str] = None) -> list[dict]:
        if any(x.get("challenge") for x in self.items):     # 任一文档/接口跳到验证页都算，不论是否匹配 pattern
            self.items = []
            raise Blocked("页面请求跳转到验证页（verify.meituan.com / yoda），已停止")
        return super().take(pattern)

    def close(self) -> None:
        try:
            self.page.remove_listener("response", self._h)
        except Exception:
            pass


# ================================================================ 采集器
class Crawler(BaseCrawler):
    key = "dianping"
    name = "大众点评"
    needs_login = True

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._rec: Optional[PageRecorder] = None

    # ------------------------------------------------------------ 登录钩子（auth.LoginManager 调用）
    def qr_prepare(self, page) -> None:
        """扫码页 account.dianping.com/pclogin 是 PC 版式：在手机视口里被整体缩放，二维码元素坐标落在截图区域外
        （实测 _qr_png 报 'Clipped area is ... outside'）。扫码期间临时换成桌面宽度视口，discover() 开始时还原。"""
        vp = page.viewport_size
        if vp and vp["width"] < 1000:
            self._phone_viewport = vp
            page.set_viewport_size({"width": 1280, "height": 900})
            page.wait_for_timeout(1500)

    def _restore_viewport(self, page) -> None:
        vp = getattr(self, "_phone_viewport", None)
        if vp:
            page.set_viewport_size(vp)
            self._phone_viewport = None

    def whoami(self, ctx, page) -> str:
        """登录后点评会写入 ua cookie（昵称，未实测）；只用于与采集专用账号名比对，不落库。"""
        for c in ctx.cookies():
            if c.get("name") == "ua" and "dianping.com" in c.get("domain", ""):
                return unquote(c.get("value") or "")
        return ""

    # ------------------------------------------------------------ 内部工具
    def recorder(self, page) -> PageRecorder:
        if self._rec is None or self._rec.page is not page:
            if self._rec:
                self._rec.close()
            self._rec = PageRecorder(page, [LIST_RX, CRUMB_RX, SEARCH_RX])
        return self._rec

    def _login_wall(self, page, what: str) -> None:
        if LOGIN_WALL.search(page.url or ""):
            raise AuthExpired(f"{what}跳转到登录页（会话失效）")

    def target(self, shop_id: str, title: str, **extra) -> Target:
        t = self.mapped("poi", str(shop_id), title=title, shop_id=str(shop_id), shop_name=title,
                        url=SHOP_URL.format(sid=shop_id), extra={k: v for k, v in extra.items() if v not in (None, "")})
        if t.extra.get("poi_category") or title:
            t.extra.setdefault("poi_kind", poi_kind(t.extra.get("poi_category", ""), title))
        return t

    # ------------------------------------------------------------ 发现
    def discover(self, ctx, page) -> list[Target]:
        self._restore_viewport(page)
        cfg = self.targets_cfg.get("discover") or {}
        found: dict[str, Target] = {}
        for s in self.targets_cfg.get("seeds") or []:          # 人工核验过的门店（不依赖搜索）
            sid = str(s.get("shop_id") or s.get("object_id") or "")
            if sid:
                found[sid] = self.target(sid, s.get("title", ""), poi_category=s.get("poi_category", ""), seed=True)
        rec = self.recorder(page)
        cities = cfg.get("cities") or DEFAULT_CITIES
        for city, cid in cities.items():
            for kw in cfg.get("keywords") or DEFAULT_KEYWORDS:
                rec.take()                                     # 丢弃上一页残留
                goto(page, SEARCH_URL.format(city=cid, kw=quote(kw)), self.pacer, self.key)
                self._login_wall(page, "搜索页")
                for _ in range(int(cfg.get("scrolls", 1))):
                    scroll(page, 1, pacer=self.pacer, platform=self.key)
                rows = []
                for x in rec.take(SEARCH_RX):
                    rows += parse_search_json(x.get("json"))
                links = page.eval_on_selector_all("a[href]", "els => els.map(a => ({href: a.href, text: (a.innerText || '').slice(0, 300)}))")
                rows += parse_search_links(links)
                save_raw(self.key, f"search_{cid}_{kw}", dict(url=page.url, rows=rows[:80]))
                n = 0
                for r in rows:
                    title = r.get("title", "")
                    if r["shop_id"] in found or not (infer_brand_ship(title)[0] or RELEVANT.search(title)):
                        continue
                    found[r["shop_id"]] = self.target(r["shop_id"], title, poi_category=r.get("category", ""), city=city, query=kw)
                    n += 1
                self.note(f"搜索 {city}/{kw}：结果 {len(rows)}，相关新门店 {n}")
                self._n_rows = getattr(self, "_n_rows", 0) + len(rows)
        if not found and not getattr(self, "_n_rows", 0):
            raise LayoutChanged("点评搜索没有解析出任何门店（页面结构可能已变；可在 targets.yaml seeds 里手工填门店）")
        return list(found.values())

    # ------------------------------------------------------------ 评价
    def fetch_reviews(self, ctx, page, t: Target, since: str) -> Iterator[Review]:
        rec = self.recorder(page)
        rec.take()
        sid = t.shop_id or t.object_id
        if not t.extra.get("poi_category"):                    # 先看门店品类（码头/旅行社/游轮），一次即可
            goto(page, SHOP_URL.format(sid=sid), self.pacer, self.key)
            self._login_wall(page, "门店页")
            for x in rec.take(CRUMB_RX):
                if x.get("json"):
                    info = parse_breadcrumb(x["json"])
                    t.extra.update(poi_category=info["poi_category"], city=info["city"] or t.extra.get("city", ""),
                                   poi_kind=poi_kind(info["poi_category"], t.title))
                    self.store.upsert_targets([t])
        goto(page, LIST_URL.format(sid=sid), self.pacer, self.key, wait_ms=3500)
        self._login_wall(page, "评价列表页")
        first_batch = rec.take(LIST_RX)
        sorted_newest = False
        tabs = []
        for x in first_batch:
            if isinstance(x.get("json"), dict):
                try:
                    tabs = parse_review_list(x["json"])[1]["tabs"] or tabs
                except LayoutChanged:
                    pass
        tab = newest_tab(tabs)
        if tab:
            self.pacer.wait()
            try:
                page.locator(".label", has_text=tab["name"]).first.click(timeout=5000)
                page.wait_for_timeout(3000)
                check_challenge(page, self.key)
                again = rec.take(LIST_RX)
                if again:                                       # 点了“最新”且页面按新条件重新请求了第一页
                    sorted_newest, first_batch = True, again
            except (Blocked, AuthExpired):
                raise
            except Exception as e:
                self.note(f"{t.title[:20]} 切换“最新”失败，按默认顺序采集并按日期过滤：{type(e).__name__}")
        batch, pages, seen, old_streak = first_batch, 0, set(), 0
        while True:
            if not batch:
                if pages == 0:
                    raise LayoutChanged("评价列表页没有发出 outsidesiftedreviewlist 请求（页面结构可能已变）")
                self.object_incomplete = "滚动后没有拿到下一页（接口显示未到底）"
                break
            stop, is_end = False, False
            for x in batch:
                if x.get("status") in (401, 403):
                    raise Blocked(f"点评评价列表接口 HTTP {x.get('status')}（已登录仍被拒，按风控处理，停止本平台）")
                items, meta = parse_review_list(x.get("json"))
                save_raw(self.key, f"reviews_{sid}", dict(url=x["url"][:300], n=len(items), meta=meta))
                is_end = is_end or meta["is_end"]
                for it in items:
                    f = review_fields(it)
                    if f["review_id"] in seen:
                        continue
                    seen.add(f["review_id"])
                    day = (f["publish_time"] or "")[:10]
                    if day and day < since:
                        old_streak += 1
                        if sorted_newest and old_streak >= 2:      # 允许 1 条置顶旧评
                            stop = True
                            break
                        continue
                    old_streak = 0
                    f["raw"].update(poi_category=t.extra.get("poi_category", ""), poi_kind=t.extra.get("poi_kind", ""),
                                    sorted_newest=sorted_newest)
                    yield self.review(t, **f)
                if stop:
                    break
            pages += 1
            if stop or is_end:
                break
            if pages >= self.max_pages:
                self.object_incomplete = f"达到每对象页数上限 {self.max_pages}，更早的评价未读"
                break
            scroll(page, 1, pacer=self.pacer, platform=self.key)     # 列表滚到底由页面加载下一页
            page.wait_for_timeout(1500)
            batch = rec.take(LIST_RX)
