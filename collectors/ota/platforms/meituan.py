"""美团（H5 i.meituan.com）：门票度假/游玩类 POI 与团购(deal)发现 + 评价采集。

实测（2026-12-15，未登录，无账号）：
- i.meituan.com 全站（首页、/s/<关键词> 搜索）对匿名访问直接 302 到
  verify.meituan.com/v2/app/general_page?...&action=spiderindefence（“身份核实”页）→ 本模块一律按 Blocked 停止；
- PC 消费站已下线（cq.meituan.com/s/... → www.meituan.com/error/404，www.meituan.com 现为企业官网）；
- 登录只有手机号+短信（PC passport 也只有账号密码/手机动态码，没有扫码登录）。

因此本模块的搜索/评价接口无法在无账号条件下实测：URL 模板放在 targets.yaml（meituan.discover）里可改，
评价解析按美团公开文档化的评论结构（comments[]：reviewId/commentId、star 0–50、comment、commentTime 毫秒、
merchantComment、picUrls、zanCnt）实现，结构不符时抛 LayoutChanged。由页面自己发请求（mtgsig 由页面 JS 生成），
不伪造签名、不处理验证页。

与点评的重复：同一 POI 在点评“全部评价”(merge=1) 中也会展示美团评价（点评侧 feedUser.source 标注来源），
接口里没有发现跨端共享的评价ID；若美团条目上出现 dpReviewId 一类字段，会写入 native_link_id（'dp:<ID>'）。
"""
from __future__ import annotations

import re
from typing import Any, Iterator, Optional
from urllib.parse import quote, unquote

from base import BaseCrawler
from browser import check_challenge, first, goto, save_raw, scroll
from common import AuthExpired, Blocked, LayoutChanged, Review, Target, author_hash, infer_brand_ship
from platforms.dianping import PageRecorder, link_id, obfuscated, poi_kind, rel_date, rich_text, star_to_5, to_int

SEARCH_URL = "https://i.meituan.com/s/{kw}"
REVIEW_URLS = {"poi": "https://i.meituan.com/poi/{id}/feedbacks", "deal": "https://i.meituan.com/deal/{id}/feedbacks"}
REVIEW_RX = r"meituan\.com/(?!.*\.(?:js|css|png|jpg|webp)(?:\?|$)).*(comment|feedback|review)"
SEARCH_RX = r"meituan\.com/(?!.*\.(?:js|css)(?:\?|$)).*(search|/s/)"
LOGIN_WALL = re.compile(r"passport\.meituan\.com/(useraccount/ilogin|account/unitivelogin)")
DEFAULT_KEYWORDS = ["世纪游轮", "三峡游轮 重庆", "三峡游轮 宜昌", "长江游轮"]
RELEVANT = re.compile(r"游轮|邮轮|游船|码头|港|客运|三峡|长江")


# ================================================================ 纯解析函数（离线可测）
def parse_search_json(obj: Any) -> list[dict]:
    """搜索接口 JSON → POI / 团购。兼容 searchResult[]{id,title,backCateName,deals[]} 与 poiId/dealId 字段两种写法。"""
    out: dict[tuple, dict] = {}

    def add(kind: str, oid: Any, title: Any, cate: Any = "", poi: Any = "") -> None:
        if oid in (None, "", 0) or not isinstance(title, str) or not title:
            return
        out.setdefault((kind, str(oid)), dict(object_type=kind, object_id=str(oid), title=title[:80],
                                              category=str(cate or ""), poi_id=str(poi or "")))

    def walk(x: Any, parent: str = "", poi_ctx: Any = "", depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(x, list):
            for v in x:
                walk(v, parent, poi_ctx, depth + 1)
            return
        if not isinstance(x, dict):
            return
        title = first(x, "title", "name", "poiName", "dealTitle", "brandname")
        cate = first(x, "backCateName", "cateName", "frontCateName", "categoryName", default="")
        poi_id = first(x, "poiid", "poiId", "poi_id")
        deal_id = first(x, "dealid", "dealId", "did")
        here = poi_ctx
        if parent in ("deals", "dealList", "dealModels") and x.get("id") not in (None, ""):
            add("deal", x["id"], title, cate, poi_ctx)
        elif deal_id not in (None, ""):
            add("deal", deal_id, title, cate, poi_id or poi_ctx)
        elif poi_id not in (None, ""):
            add("poi", poi_id, title, cate)
            here = poi_id
        elif parent in ("searchResult", "poiList", "pois") and x.get("id") not in (None, ""):
            add("poi", x["id"], title, cate)
            here = x["id"]
        for k, v in x.items():
            if isinstance(v, (dict, list)):
                walk(v, k, here, depth + 1)
    walk(obj)
    return list(out.values())


def parse_search_links(links: list[dict]) -> list[dict]:
    """搜索结果页 <a> 链接 → POI / 团购（/poi/<ID>、/deal/<ID>、poiId=、dealId=）。"""
    out: dict[tuple, dict] = {}
    for a in links or []:
        href = str(a.get("href") or "")
        m = re.search(r"/deal/(\d+)|[?&]dealId=(\d+)", href)
        kind = "deal"
        if not m:
            m = re.search(r"/poi/(\d+)|[?&]poiId=(\d+)", href, re.I)
            kind = "poi"
        if not m:
            continue
        oid = next(g for g in m.groups() if g)
        lines = [x.strip() for x in str(a.get("text") or "").splitlines() if x.strip()]
        if lines and (kind, oid) not in out:
            out[(kind, oid)] = dict(object_type=kind, object_id=oid, title=lines[0][:80], category="", poi_id="")
    return list(out.values())


def parse_comments(obj: Any) -> tuple[list[dict], dict]:
    """评价接口 JSON → (条目, 元信息)。找不到评论数组时抛 LayoutChanged。"""
    if not isinstance(obj, dict):
        raise LayoutChanged("美团评价接口返回的不是 JSON 对象")
    lst = first(obj, "data.comments", "comments", "data.commentList", "commentList", "data.feedbacks", "feedbacks", "data.list")
    if not isinstance(lst, list):
        raise LayoutChanged(f"美团评价接口结构变化：找不到评论数组（顶层键：{sorted(obj)[:12]}）")
    total = first(obj, "data.total", "total", "data.totalCount", "totalCount")
    more = first(obj, "data.hasMore", "hasMore", "data.more", default=None)
    return [x for x in lst if isinstance(x, dict)], dict(total=total, has_more=more)


def review_fields(item: dict) -> dict:
    """一条美团评价 → Review 字段。昵称/用户ID 只做不可逆摘要。"""
    rid = first(item, "reviewId", "commentId", "feedbackId", "feedbackid", "id")
    text = rich_text(first(item, "comment", "content", "feedback", "text", default=""))
    if rid in (None, "") or not isinstance(text, str):
        raise LayoutChanged(f"美团评价条目缺少评价ID/正文（键：{sorted(item)[:15]}）")
    if obfuscated(text):
        raise LayoutChanged("美团评价正文为字体混淆文本（私有区字形）。按规则不做反混淆或 OCR")
    t_raw = first(item, "commentTime", "feedbacktime", "addtime", "createTime", "ctime", "time", default="")
    star = first(item, "star", "score", default=None)
    reply = first(item, "merchantComment", "bizreply", "replyContent", "merchantReply", "reply", default="")
    reply_text = rich_text(reply.get("content") if isinstance(reply, dict) else reply)
    reply_time = rel_date(reply.get("time") or reply.get("replyTime") if isinstance(reply, dict) else first(item, "replyTime", default=""))
    app = first(item, "appendComment", "followComment", "addComment", "appendContent", default=None)
    app_text = rich_text(app.get("comment") or app.get("content") if isinstance(app, dict) else app)
    app_time = rel_date(first(app, "commentTime", "time", default="") if isinstance(app, dict) else first(item, "appendTime", default=""))
    pics = first(item, "picUrls", "pics", "picList", "images", default=[]) or []
    src = str(first(item, "sourceName", "source", "from", default=""))
    who = first(item, "userId", "userName", default="")
    raw = dict(api="comments", review_id=str(rid), star=star, time_raw=str(t_raw), deal=str(first(item, "menu", "dealTitle", default=""))[:60],
               deal_id=str(first(item, "did", "dealId", default="")), reply_cnt=to_int(first(item, "replyCnt", default=0)),
               read_cnt=to_int(first(item, "readCnt", default=0)), anonymous=bool(item.get("anonymous")),
               origin_note=src, origin_platform="dianping" if ("点评" in src or "dianping" in src.lower()) else "meituan",
               pictures=len(pics) if isinstance(pics, list) else 0)
    return dict(review_id=str(rid), content=text.strip(), publish_time=rel_date(t_raw), rating_raw=star, rating_scale="5star",
                rating_5=star_to_5(star), reply_text=(reply_text or "").strip(), reply_time=reply_time,
                append_text=(app_text or "").strip(), append_time=app_time,
                likes=to_int(first(item, "zanCnt", "likeCnt", "praiseCnt", "likeCount", "usefulCount", default=0)),
                has_media=bool(pics), author_hash=author_hash(who), native_link_id=link_id(item, "dianping"), raw=raw)


# ================================================================ 采集器
class Crawler(BaseCrawler):
    key = "meituan"
    name = "美团"
    needs_login = True

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._rec: Optional[PageRecorder] = None
        d = self.targets_cfg.get("discover") or {}
        self.search_url = d.get("search_url") or SEARCH_URL
        self.review_urls = {**REVIEW_URLS, **(d.get("review_urls") or {})}

    # ------------------------------------------------------------ 登录钩子
    def whoami(self, ctx, page) -> str:
        """美团 passport 登录后写入 n cookie（昵称，未实测）；只用于与采集专用账号名比对，不落库。"""
        for c in ctx.cookies():
            if c.get("name") == "n" and "meituan.com" in c.get("domain", ""):
                return unquote(c.get("value") or "")
        return ""

    # ------------------------------------------------------------ 内部工具
    def recorder(self, page) -> PageRecorder:
        if self._rec is None or self._rec.page is not page:
            if self._rec:
                self._rec.close()
            self._rec = PageRecorder(page, [REVIEW_RX, SEARCH_RX])
        return self._rec

    def _login_wall(self, page, what: str) -> None:
        if LOGIN_WALL.search(page.url or ""):
            raise AuthExpired(f"{what}跳转到美团登录页（会话失效）")

    def target(self, kind: str, oid: str, title: str, poi_id: str = "", **extra) -> Target:
        url = self.review_urls.get(kind, REVIEW_URLS["poi"]).format(id=oid)
        t = self.mapped(kind, str(oid), title=title, shop_id=str(poi_id or (oid if kind == "poi" else "")), shop_name=title if kind == "poi" else "",
                        url=url, extra={k: v for k, v in extra.items() if v not in (None, "")})
        t.extra.setdefault("poi_kind", poi_kind(t.extra.get("poi_category", ""), title))
        return t

    # ------------------------------------------------------------ 发现
    def discover(self, ctx, page) -> list[Target]:
        cfg = self.targets_cfg.get("discover") or {}
        found: dict[tuple, Target] = {}
        for s in self.targets_cfg.get("seeds") or []:
            kind, oid = s.get("object_type", "poi"), str(s.get("object_id") or "")
            if oid:
                found[(kind, oid)] = self.target(kind, oid, s.get("title", ""), s.get("poi_id", ""), poi_category=s.get("poi_category", ""), seed=True)
        rec = self.recorder(page)
        for kw in cfg.get("keywords") or DEFAULT_KEYWORDS:
            rec.take()
            goto(page, self.search_url.format(kw=quote(kw)), self.pacer, self.key)
            self._login_wall(page, "搜索页")
            for _ in range(int(cfg.get("scrolls", 1))):
                scroll(page, 1, pacer=self.pacer, platform=self.key)
            rows = []
            for x in rec.take(SEARCH_RX):
                rows += parse_search_json(x.get("json"))
            rows += parse_search_links(page.eval_on_selector_all("a[href]", "els => els.map(a => ({href: a.href, text: (a.innerText || '').slice(0, 300)}))"))
            save_raw(self.key, f"search_{kw}", dict(url=page.url, rows=rows[:80]))
            n = 0
            for r in rows:
                k = (r["object_type"], r["object_id"])
                if k in found or not (infer_brand_ship(r["title"])[0] or RELEVANT.search(r["title"])):
                    continue
                found[k] = self.target(r["object_type"], r["object_id"], r["title"], r.get("poi_id", ""), poi_category=r.get("category", ""), query=kw)
                n += 1
            self.note(f"搜索 {kw}：结果 {len(rows)}，相关新对象 {n}")
            self._n_rows = getattr(self, "_n_rows", 0) + len(rows)
        if not found and not getattr(self, "_n_rows", 0):   # 一条都解析不出：多半是搜索页结构/URL 变了，不能记成“成功无新增”
            raise LayoutChanged("美团搜索没有解析出任何结果（targets.yaml 的 search_url 或页面结构可能已变；可在 seeds 里手工填对象）")
        return list(found.values())

    # ------------------------------------------------------------ 评价
    def fetch_reviews(self, ctx, page, t: Target, since: str) -> Iterator[Review]:
        rec = self.recorder(page)
        rec.take()
        goto(page, t.url or self.review_urls[t.object_type].format(id=t.object_id), self.pacer, self.key, wait_ms=3500)
        self._login_wall(page, "评价页")
        batch = rec.take(REVIEW_RX)
        sorted_newest = False
        newest = page.get_by_text("最新", exact=True)
        if newest.count():
            self.pacer.wait()
            try:
                newest.first.click(timeout=5000)
                page.wait_for_timeout(3000)
                check_challenge(page, self.key)
                again = rec.take(REVIEW_RX)
                if again:
                    sorted_newest, batch = True, again
            except (Blocked, AuthExpired):
                raise
            except Exception as e:
                self.note(f"{t.title[:20]} 切换“最新”失败，按默认顺序采集并按日期过滤：{type(e).__name__}")
        pages, seen, old_streak, more_flags = 0, set(), 0, []
        while True:
            batch = [x for x in batch if x.get("json") is not None or x.get("status") in (401, 403)]
            if any(x.get("status") in (401, 403) for x in batch):
                raise Blocked(f"美团评价接口 HTTP {next(x.get('status') for x in batch if x.get('status') in (401, 403))}（按风控处理，停止本平台）")
            # REVIEW_RX 较宽，会带上标签/计数等同名接口：只保留解析得出评价列表的响应；整批都解析不出才算结构变化
            parsed, errs = [], []
            for x in batch:
                try:
                    parsed.append((x, *parse_comments(x["json"])))
                except LayoutChanged as e:
                    errs.append(str(e))
            if not parsed:
                if pages == 0:
                    raise LayoutChanged("美团评价页没有返回可识别的评价接口 JSON（URL 模板或页面结构可能已变）" + (f"：{errs[0]}" if errs else ""))
                if not (more_flags and all(m_ is not None and not m_ for m_ in more_flags)):
                    self.object_incomplete = "滚动后没有拿到下一页（接口未表明已到底）"
                break
            stop, more_flags = False, []
            for x, items, meta in parsed:
                save_raw(self.key, f"reviews_{t.object_type}_{t.object_id}", dict(url=x["url"][:300], n=len(items), meta=meta))
                more_flags.append(meta.get("has_more"))
                for it in items:
                    f = review_fields(it)
                    if f["review_id"] in seen:
                        continue
                    seen.add(f["review_id"])
                    day = (f["publish_time"] or "")[:10]
                    if day and day < since:
                        old_streak += 1
                        if sorted_newest and old_streak >= 2:
                            stop = True
                            break
                        continue
                    old_streak = 0
                    f["raw"].update(poi_category=t.extra.get("poi_category", ""), poi_kind=t.extra.get("poi_kind", ""), sorted_newest=sorted_newest)
                    yield self.review(t, **f)
                if stop:
                    break
            pages += 1
            if stop or (more_flags and all(m is not None and not m for m in more_flags)):
                break
            if pages >= self.max_pages:
                self.object_incomplete = f"达到每对象页数上限 {self.max_pages}，更早的评价未读"
                break
            scroll(page, 1, pacer=self.pacer, platform=self.key)
            page.wait_for_timeout(1500)
            batch = rec.take(REVIEW_RX)
