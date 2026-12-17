"""飞猪（Fliggy）商品评价采集。

2026-12-15 实测（无账号、境外出口 IP、共约 10 次页面加载）：
- 搜索需要登录。PC 搜索 travelsearch.fliggy.com/index.htm 匿名即被 tmd 跳到 login.taobao.com（…/_____tmd_____/page/login_jump）；
  H5 搜索 outfliggys.m.taobao.com/app/trip/rx-search-all/pages/list 匿名首搜可见，结果在 SSR 的 window.__INITIAL_DATA__
  （pageInitialProps.pageData.model.srps[].auctions[].fields），第二次搜索即跳 login.m.taobao.com。
- 商品详情 traveldetail.fliggy.com/item.htm?id= 匿名可打开：SSR window.__INITIAL_STATE__（标题、店铺 id/名称/公司名）；
  评价由页面自己请求 /async/queryRateList.do?id=&tagId=:0&pageNo=1&sort=0&pageSize=20（普通同源 JSON，不是 mtop、无签名），
  字段 rateId/rateDate/rateContent/skuInfo/reply/replayId/appendRate/picList/userNick（匿名为 null）。逐条评价没有星级，
  只有商品综合分 module.rateScore.totalScore 与分项 perScore。评价区 #J_Comments：排序“按时间/按推荐”，翻页“下一页”。
- 第二次打开详情页即出现阿里滑块页（“亲，请拖动下方滑块完成验证”，URL 不变）→ 按规定停止探测。因此“按时间”排序后的
  sort 取值、翻页是否需要登录、登录后 userNick/追评/商家回复的内部结构都未实测；解析对 reply/appendRate 兼容字符串和对象两种形态。

翻页与排序全部点击页面自带控件（由页面发请求），我们只读页面收到的 JSON。遇登录跳转 → AuthExpired；遇验证页 → Blocked。
"""
from __future__ import annotations

import json
import re
import urllib.parse as up
from typing import Any, Iterator, Optional

from base import BaseCrawler
from browser import Recorder, check_challenge, first, platform_cfg, save_raw
from common import (AuthExpired, LayoutChanged, ProductSnapshot, Review, Target, apply_mapping, author_hash, clean_text,
                    fingerprint, norm_date, today)

HOME = "https://www.fliggy.com/"
DETAIL_URL = "https://traveldetail.fliggy.com/item.htm?id={id}"
DEFAULT_SEARCH_URLS = [
    "https://outfliggys.m.taobao.com/app/trip/rx-search-all/pages/list?titleBarHidden=1&disableNav=YES&nav=AUCTION&keyword={kw}",
    "https://travelsearch.fliggy.com/index.htm?searchType=product&keyword={kw}",
]
RATE_RX = r"traveldetail\.fliggy\.com/async/queryRateList\.do"
# 搜索翻页接口名未实测：宽匹配搜索类 mtop / PC 异步接口，按结构解析；筛选条件类接口排除
SEARCH_XHR_RX = r"mtop\.trip\.(?:travel)?search\.(?!(?:ai\.)?condition|srp\.filter)|travelsearch\.fliggy\.com/(?:async|ajax)/"
USERINFO_RX = r"membercenter\.userinfo\.get|ffa\.fliggy\.com/userInfo\.htm"
LOGIN_RX = re.compile(r"login\.taobao\.com|login\.m\.taobao\.com|login\.fliggy\.com|havanaone/login", re.I)
LOGIN_COOKIES = ("unb", "cookie17")

SEL_COMMENTS = "#J_Comments"
SEL_SORT_TIME = "#J_Comments .comments-filter .sort:has-text('按时间')"
SEL_NEXT = "#J_Comments .comments-page .btn:has-text('下一页')"
SEL_LOGIN_POPUP = "iframe[src*='login.taobao.com'], iframe[src*='havanaone'], #J_MiniLogin, .login-dialog"
SEL_ITEM_LINKS = "a[href*='item.htm?id='], a[href*='rx-travel-detail']"
JS_LINKS = "els => els.slice(0, 300).map(e => ({href: e.href || '', text: (e.innerText || e.title || '').slice(0, 300)}))"
GONE_RX = re.compile(r"宝贝不存在|商品已下架|宝贝已下架|该商品已失效|商品已失效|页面不存在|很抱歉，您查看的宝贝")
DEFAULT_TEXT_RX = re.compile(r"^(此用户没有填写评价|该用户未填写评价(内容)?|系统默认好评|评价方未及时做出评价[,，]?系统默认好评)[。！!]?$")


# ================================================================ 纯解析（无浏览器）
def js_object(html: str, name: str) -> Any:
    """取页面内联脚本里的 window.<name> = {...}（SSR 数据）。"""
    m = re.search(r"window\.%s\s*=\s*" % re.escape(name), html or "")
    if not m:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(html[m.end():])
    except ValueError:
        return None
    return obj


def find_dict_with(obj: Any, key: str, depth: int = 10) -> Optional[dict]:
    """广度优先找第一个含 key 的 dict。"""
    q = [(obj, 0)]
    while q:
        cur, d = q.pop(0)
        if isinstance(cur, dict):
            if key in cur:
                return cur
            if d < depth:
                q.extend((v, d + 1) for v in cur.values() if isinstance(v, (dict, list)))
        elif isinstance(cur, list) and d < depth:
            q.extend((v, d + 1) for v in cur if isinstance(v, (dict, list)))
    return None


def to_float(v: Any) -> Optional[float]:
    m = re.search(r"\d+(?:\.\d+)?", str(v if v is not None else ""))
    return float(m.group(0)) if m else None


def parse_count(s: Any) -> Optional[int]:
    """'已售5000+' → 5000；'已售1.2万+' → 12000；'86' → 86（'+' 表示下限）。"""
    m = re.search(r"(\d+(?:\.\d+)?)\s*(万|w|W)?", str(s or ""))
    if not m:
        return None
    return int(round(float(m.group(1)) * (10000 if m.group(2) else 1)))


def parse_auction(f: dict) -> Optional[dict]:
    """H5 搜索结果卡片 fields → 商品摘要。卖家ID只在广告卡片的 trackArgs 里出现；店铺ID搜索结果里没有（详情页补）。"""
    if not isinstance(f, dict):
        return None
    ext = f.get("extendData") or {}
    iid = str(ext.get("itemId") or "")
    if not iid.isdigit():
        m = re.search(r"(\d{6,})$", str(ext.get("itemPk") or ""))
        iid = m.group(1) if m else ""
    if not iid:
        return None
    shops = first(f, "shopStruct.shopInfo") or []
    shop = clean_text(shops[0].get("text")) if shops and isinstance(shops[0], dict) else ""
    hot = [t.get("text") for t in (first(f, "auctionHot.tagInfos") or []) if isinstance(t, dict)]
    sold_text = next((x for x in hot + [first(f, "bottomSalesInfo.text")] if x and "售" in str(x)), "")
    rd = f.get("recommendDescription") or {}
    track = up.unquote(up.unquote(json.dumps(f.get("trackArgs") or {}, ensure_ascii=False)))
    seller = re.search(r"sellerId\W{1,10}(\d{5,})", track)
    score = to_float(rd.get("scoreDesc"))
    return dict(item_id=iid, title=clean_text(f.get("originTitle") or first(f, "titleStruct.title") or ""), shop_name=shop,
                seller_id=seller.group(1) if seller else "", price=to_float(first(f, "priceInfo.priceStruct.price")),
                sold_text=sold_text, sold=parse_count(sold_text), score=score if score is not None and score <= 5 else None,
                review_count=parse_count(rd.get("rateCount")), nav=str(f.get("nav") or ""), cate_id=str(f.get("cateId") or ""),
                tags=[t.get("text") for t in (first(f, "auctionFeature.tagInfos") or []) if isinstance(t, dict) and t.get("text")],
                url=DETAIL_URL.format(id=iid))


def parse_search_model(model: Optional[dict]) -> list[dict]:
    out = []
    for srp in (model or {}).get("srps") or []:
        for a in (srp or {}).get("auctions") or []:
            it = parse_auction((a or {}).get("fields") or {})
            if it:
                it["biz_type"] = str((a or {}).get("businessType") or "")
                out.append(it)
    return out


def parse_search_html(html: str) -> tuple[list[dict], dict]:
    """H5 搜索页 SSR：window.__INITIAL_DATA__.pageInitialProps.pageData.model。"""
    data = js_object(html, "__INITIAL_DATA__")
    if not isinstance(data, dict):
        return [], {}
    model = find_dict_with(data, "srps")
    args = find_dict_with(data, "requestArgs") or {}
    ra = args.get("requestArgs") if isinstance(args.get("requestArgs"), dict) else {}
    meta = dict(docs_found=(model or {}).get("docsFound"), has_more=(model or {}).get("hasMore"),
                keyword=ra.get("keyword", ""), buyer_loc=ra.get("buyerLoc") or ra.get("cityName") or "")
    return parse_search_model(model), meta


def parse_generic_items(obj: Any) -> list[dict]:
    """结构未知的搜索接口 JSON：找“有商品ID又有标题”的对象（PC 搜索结果接口未能实测，按此兜底）。"""
    out, seen = [], set()
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, list):
            stack.extend(reversed(cur))
            continue
        if not isinstance(cur, dict):
            continue
        iid = next((str(cur[k]) for k in ("itemId", "item_id", "nid", "auctionId") if str(cur.get(k) or "").isdigit()), "")
        title = next((cur[k] for k in ("title", "itemTitle", "originTitle") if isinstance(cur.get(k), str)), "")
        if len(iid) >= 8 and len(clean_text(title)) >= 4 and iid not in seen:
            seen.add(iid)
            shop = next((cur[k] for k in ("shopName", "shopTitle", "sellerNick") if isinstance(cur.get(k), str)), "")
            sold_text = next((str(cur[k]) for k in ("sold", "soldCount", "sales", "soldText") if cur.get(k) not in (None, "")), "")
            out.append(dict(item_id=iid, title=clean_text(title), shop_name=clean_text(shop), seller_id=str(cur.get("sellerId") or ""),
                            price=to_float(cur.get("price")), sold_text=sold_text, sold=parse_count(sold_text), score=None,
                            review_count=None, nav="", cate_id=str(cur.get("categoryId") or ""), tags=[], url=DETAIL_URL.format(id=iid)))
            continue
        stack.extend(v for v in cur.values() if isinstance(v, (dict, list)))
    return out


def parse_item_links(links: list[dict]) -> list[dict]:
    """页面上的商品链接（href + 卡片文字）→ 商品摘要。最后的兜底。"""
    by: dict[str, dict] = {}
    for ln in links or []:
        href = str(ln.get("href") or "")
        m = re.search(r"(?:item\.htm|rx-travel-detail/pages/index)\?(?:[^#]*?&)?id=(\d{6,})", href)
        if not m:
            continue
        text = str(ln.get("text") or "")
        lines = [clean_text(x) for x in text.splitlines() if clean_text(x)]
        title = max((x for x in lines if len(x) >= 6 and not re.match(r"^[¥￥\d.,起+ ]+$", x)), key=len, default="")
        sold = next((x for x in lines if "售" in x), "")
        price = next((to_float(x) for x in lines if re.match(r"^[¥￥]\s*\d", x)), None)
        it = by.setdefault(m.group(1), dict(item_id=m.group(1), title="", shop_name="", seller_id="", price=None, sold_text="",
                                            sold=None, score=None, review_count=None, nav="", cate_id="", tags=[],
                                            url=DETAIL_URL.format(id=m.group(1))))
        if len(title) > len(it["title"]):
            it["title"] = title
        it["sold_text"] = it["sold_text"] or sold
        it["sold"] = parse_count(it["sold_text"]) if it["sold_text"] else None
        it["price"] = it["price"] if it["price"] is not None else price
    return [x for x in by.values() if x["title"]]


def dedupe_items(items: list[dict]) -> list[dict]:
    by: dict[str, dict] = {}
    for it in items:
        old = by.get(it["item_id"])
        if old is None:
            by[it["item_id"]] = dict(it)
        else:
            for k, v in it.items():
                if old.get(k) in (None, "", []) and v not in (None, "", []):
                    old[k] = v
    return list(by.values())


def parse_detail_html(html: str) -> dict:
    """详情页 SSR window.__INITIAL_STATE__ + window._asyncshop_params → 标题、店铺、卖家。"""
    st = js_object(html, "__INITIAL_STATE__")
    data = st.get("data") if isinstance(st, dict) and isinstance(st.get("data"), dict) else {}
    shop = first(data, "shopInfo.data") or {}
    basic = first(data, "itemBasic.data") or {}
    out = dict(title=clean_text(first(data, "itemTitle.data.title") or ""), shop_id=str(shop.get("id") or basic.get("shopId") or ""),
               shop_name=clean_text(shop.get("shopTitle") or ""), company=clean_text(shop.get("companyName") or ""),
               seller_id="", category_id=str(basic.get("categoryId") or ""), item_id=str(basic.get("itemId") or ""),
               shop_type=shop.get("shopType"), has_state=bool(data))
    m = re.search(r"_asyncshop_params\s*=\s*['\"]([^'\"]*)['\"]", html or "")
    if m:
        q = dict(up.parse_qsl(m.group(1)))
        out["seller_id"] = q.get("userId", "")
        out["shop_id"] = out["shop_id"] or q.get("shopId", "")
    if not out["title"]:
        m = re.search(r'<h1 class="title-txt">\s*<span>(.*?)</span>', html or "", re.S)
        out["title"] = clean_text(m.group(1)) if m else ""
    if not out["shop_name"]:
        m = re.search(r'class="shop-name"[^>]*title="([^"]+)"', html or "")
        out["shop_name"] = clean_text(m.group(1)) if m else ""
    return out


def parse_sku(s: Any) -> dict:
    """'套餐类型:A;出发月份:需预约;出发日期:2026-12-20;出游人群:成人' → dict。"""
    out = {}
    for part in re.split(r"[;；]", str(s or "")):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"([^:：]+)[:：](.*)$", part, re.S)
        if m:
            out[clean_text(m.group(1))] = clean_text(m.group(2))
        else:
            out.setdefault("其他", clean_text(part))
    return out


def _text_time(v: Any) -> tuple[str, str]:
    """商家回复 / 追评：观测到的值为 null；登录后形态未知，兼容字符串、对象、对象列表。"""
    if v in (None, "", [], {}):
        return "", ""
    if isinstance(v, str):
        return clean_text(v), ""
    if isinstance(v, list):
        parts = [_text_time(x) for x in v]
        return " / ".join(t for t, _ in parts if t), next((d for _, d in parts if d), "")
    if isinstance(v, dict):
        text = next((v[k] for k in ("content", "rateContent", "replyContent", "appendContent", "text", "reply") if isinstance(v.get(k), str)), "")
        when = next((v[k] for k in ("rateDate", "replyDate", "appendDate", "replyTime", "gmtCreate", "date", "time") if v.get(k)), "")
        return clean_text(text), norm_date(when)
    return clean_text(v), ""


def parse_rate_page(obj: Any) -> dict:
    """queryRateList.do 响应 → {total, cells, score, dims, tags}。结构不符抛 LayoutChanged；要求登录抛 AuthExpired。"""
    if not isinstance(obj, dict):
        raise LayoutChanged("queryRateList.do 返回的不是 JSON 对象")
    if obj.get("success") is False:
        blob = json.dumps(obj, ensure_ascii=False)[:500]
        if re.search(r"login|登录", blob, re.I):
            raise AuthExpired(f"飞猪评价接口要求登录：{blob[:120]}")
        raise LayoutChanged(f"queryRateList.do success=false：{blob[:160]}")
    rl = first(obj, "module.rateList")
    if not isinstance(rl, dict) or not isinstance(rl.get("rateCellList") or [], list):
        raise LayoutChanged("queryRateList.do 缺少 module.rateList.rateCellList")
    tags = [dict(tag_id=t.get("tagId"), tip=t.get("tagTip"), count=t.get("count")) for t in (rl.get("rateTagList") or []) if isinstance(t, dict)]
    dims = {d.get("dimensionName"): d.get("score") for d in (first(obj, "module.rateScore.perScore") or []) if isinstance(d, dict)}
    return dict(total=int(rl.get("total") or 0), cells=rl.get("rateCellList") or [], score=to_float(first(obj, "module.rateScore.totalScore")),
                dims=dims, tags=tags)


def parse_rate_cell(c: Any) -> dict:
    if not isinstance(c, dict) or not ({"rateId", "rateContent"} & set(c)):
        raise LayoutChanged("评价条目缺少 rateId/rateContent")
    text = clean_text(c.get("rateContent"))
    reply, reply_time = _text_time(c.get("reply"))
    app, app_time = _text_time(c.get("appendRate"))
    if DEFAULT_TEXT_RX.match(text) and not app:
        text = ""                       # 系统默认好评：无正文，不入库
    sku = parse_sku(c.get("skuInfo"))
    dep = norm_date(sku.get("出发日期", ""))
    rating = next((to_float(c[k]) for k in ("score", "rateScore", "star", "rateStar") if isinstance(c.get(k), (int, float, str)) and str(c.get(k)).strip()), None)
    if rating is not None and not 0 < rating <= 5:
        rating = None
    app_obj = c.get("appendRate") if isinstance(c.get("appendRate"), dict) else {}
    pics = len(c.get("picList") or []) + len(app_obj.get("picList") or [])
    videos = len(c.get("videoList") or c.get("videos") or [])
    return dict(review_id=str(c.get("rateId") or ""), content=text, publish_time=norm_date(c.get("rateDate")), nick=c.get("userNick") or "",
                rating=rating, reply_text=reply, reply_time=reply_time, reply_id=str(c.get("replayId") or c.get("replyId") or ""),
                append_text=app, append_time=app_time, sku=sku, package=sku.get("套餐类型", ""),
                travel_date=dep if re.match(r"^\d{4}-\d{2}-\d{2}", dep) else "", pics=pics, videos=videos, has_media=bool(pics or videos))


def scrub(obj: Any) -> Any:
    """留档前去掉昵称/头像。"""
    if isinstance(obj, dict):
        return {k: (None if k in ("userNick", "userAvatar", "nick", "avatar") else scrub(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [scrub(x) for x in obj]
    return obj


def login_state(j: Any, text: str = "") -> Optional[bool]:
    """飞猪页面自带的登录态接口：mtop.alitrip.ffatouch.membercenter.userinfo.get（ret=GET_USER_INFO_UNLOGIN 为未登录，
    FAIL_SYS_TOKEN_EMPTY 为取令牌重试，忽略）、ffa.fliggy.com/userInfo.htm（JSONP，isLogin:false）。"""
    if isinstance(j, dict) and "isLogin" in j:
        return bool(j["isLogin"])
    m = re.search(r'"isLogin"\s*:\s*(true|false)', text or "")
    if m:
        return m.group(1) == "true"
    if isinstance(j, dict):
        ret = " ".join(map(str, j.get("ret") or []))
        if re.search(r"UNLOGIN|SESSION_EXPIRED|NOT_LOGIN|未登录", ret):
            return False
        if ret.startswith("SUCCESS"):
            return True
    return None


def decode_nick(v: str) -> str:
    s = up.unquote(str(v or ""))
    return re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), s)


def _detach(page, rec: Recorder) -> None:
    try:
        page.remove_listener("response", rec._on)
    except Exception:
        pass


# ================================================================ 采集器
class Crawler(BaseCrawler):
    key = "fliggy"
    name = "飞猪"
    needs_login = True       # 搜索必须登录；详情页首屏评价匿名可见但极易触发滑块

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.disc = self.targets_cfg.get("discover") or {}
        self._cards: dict[str, list[tuple[str, dict]]] = {}   # 商品ID → [(搜索词, 卡片摘要)]，供经营快照
        self._detail: dict[str, dict] = {}                     # 商品ID → 详情页/评价接口里的综合分、评价总数
        self._buyer_loc = ""

    # ------------------------------------------------------------ 公共
    def _goto(self, page, url: str, wait_ms: int = 3000) -> None:
        self.pacer.wait()
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(wait_ms)
        self._after_action(page)

    def _after_action(self, page) -> None:
        if LOGIN_RX.search(page.url or ""):
            raise AuthExpired(f"飞猪跳转登录页（会话失效或该页需要登录）：{(page.url or '')[:100]}")
        check_challenge(page, self.key)
        try:
            popup = page.locator(SEL_LOGIN_POPUP).first
            if popup.count() and popup.is_visible():
                raise AuthExpired("飞猪页面弹出登录框")
        except AuthExpired:
            raise
        except Exception:
            pass

    def _click(self, page, sel: str, wait_ms: int = 2500) -> bool:
        loc = page.locator(sel).first
        try:
            if not loc.count() or "disabled" in (loc.get_attribute("class") or ""):
                return False
        except Exception:
            return False
        self.pacer.wait()
        loc.click(timeout=8000)
        page.wait_for_timeout(wait_ms)
        self._after_action(page)
        return True

    @staticmethod
    def _wait_json(rec: Recorder, page, rx: str, timeout_ms: int = 12000) -> Optional[dict]:
        waited = 0
        while True:
            got = [x for x in rec.take() if re.search(rx, x["url"])]     # take() 无参：页内出现验证接口即 Blocked
            if got:
                return got[-1]
            if waited >= timeout_ms:
                return None
            page.wait_for_timeout(500)
            waited += 500

    def _target(self, iid: str, title: str = "", shop_name: str = "", it: Optional[dict] = None, fixed: bool = False) -> Target:
        it = it or {}
        extra = {k: it.get(k) for k in ("price", "sold_text", "nav", "cate_id", "seller_id") if it.get(k) not in (None, "")}
        if fixed:
            extra["fixed"] = True
        return self.mapped("product", iid, title=title, company=shop_name, shop_name=shop_name, url=DETAIL_URL.format(id=iid), extra=extra)

    def wanted(self, t: Target) -> bool:
        """targets.yaml 的 items / mapping 里的固定商品总是采（标题在详情页补齐）。"""
        if not self.only and t.extra.get("fixed"):
            return True
        return super().wanted(t)

    # ------------------------------------------------------------ 发现
    def discover(self, ctx, page) -> list[Target]:
        found: dict[str, Target] = {}
        fixed = [str(x) for x in (self.targets_cfg.get("items") or [])]
        fixed += [str(m.get("object_id")) for m in (self.targets_cfg.get("mapping") or []) if m.get("object_id")]
        only_ids = [x.rsplit(":", 1)[-1] for x in self.only]
        for iid in dict.fromkeys(x for x in fixed + only_ids if x.isdigit()):
            found[iid] = self._target(iid, fixed=iid in fixed)
        kws = [] if (self.only and all(x.isdigit() for x in only_ids)) else list(self.disc.get("keywords") or [])
        hits = 0
        for kw in kws:
            items = self._search(page, kw)
            hits += len(items)
            for it in items:
                self._cards.setdefault(it["item_id"], []).append((kw, it))
                old = found.get(it["item_id"])
                if old is None or not old.title:
                    t = self._target(it["item_id"], it["title"], it.get("shop_name", ""), it, fixed=bool(old and old.extra.get("fixed")))
                    found[it["item_id"]] = t
                    old = t
                old.extra.setdefault("queries", [])
                if kw not in old.extra["queries"]:
                    old.extra["queries"].append(kw)
        if kws and not hits:
            raise LayoutChanged(f"飞猪搜索 {len(kws)} 个词均未解析到商品（search_urls 结构可能已变）")
        self.note(f"发现商品 {len(found)} 个（搜索命中 {hits} 次）")
        return list(found.values())

    def _search(self, page, kw: str) -> list[dict]:
        for tpl in self.disc.get("search_urls") or DEFAULT_SEARCH_URLS:
            rec = Recorder(page, [SEARCH_XHR_RX])
            try:
                self._goto(page, tpl.format(kw=up.quote(kw)), wait_ms=4000)
                items, meta = parse_search_html(page.content())
                self._buyer_loc = meta.get("buyer_loc") or self._buyer_loc
                if items:
                    for _ in range(int(self.disc.get("scrolls", 1))):
                        self.pacer.wait()
                        page.mouse.wheel(0, 2400)
                        page.wait_for_timeout(2500)
                    self._after_action(page)
                for x in rec.take():
                    model = find_dict_with(x.get("json"), "srps")
                    items += parse_search_model(model) if model else parse_generic_items(x.get("json"))
                if not items:
                    items = parse_item_links(page.eval_on_selector_all(SEL_ITEM_LINKS, JS_LINKS))
            finally:
                _detach(page, rec)
            items = dedupe_items(items)
            if items:
                self.note(f"搜索「{kw}」{len(items)} 个商品")
                return items
        self.note(f"搜索「{kw}」未解析到商品")
        return []

    # ------------------------------------------------------------ 评价
    def fetch_reviews(self, ctx, page, t: Target, since: str) -> Iterator[Review]:
        rec = Recorder(page, [RATE_RX])
        try:
            self._goto(page, DETAIL_URL.format(id=t.object_id))
            html = page.content()
            meta = parse_detail_html(html)
            self._enrich(t, meta)
            resp = self._wait_json(rec, page, RATE_RX, timeout_ms=1500)
            if resp is None:
                if not page.locator(SEL_COMMENTS).first.count():
                    if GONE_RX.search(page.inner_text("body", timeout=3000)[:3000]):
                        self.note(f"商品已下架/不存在 {t.object_id}")
                        return
                    raise LayoutChanged("详情页没有评价区 #J_Comments")
                self.pacer.wait()
                page.locator(SEL_COMMENTS).first.scroll_into_view_if_needed(timeout=8000)
                page.wait_for_timeout(2000)
                self._after_action(page)
                resp = self._wait_json(rec, page, RATE_RX)
            if resp is None:
                raise LayoutChanged("详情页未请求评价接口 queryRateList.do")
            data = self._page_data(t, resp, 1)
            if data["total"] == 0 and not data["cells"]:
                return
            sort, by_time = "推荐", False
            if self._click(page, SEL_SORT_TIME):
                r2 = self._wait_json(rec, page, RATE_RX)
                if r2 is not None:
                    data, sort = self._page_data(t, r2, 1), "时间"
                    dates = [d for d in (norm_date(c.get("rateDate")) for c in data["cells"] if isinstance(c, dict)) if d]
                    by_time = dates == sorted(dates, reverse=True)
            if not by_time:
                self.note(f"{t.object_id} 未能按时间排序，按页面顺序翻到 max_pages 为止")
            pages, seen = 1, 0
            last_first = str((data["cells"][0] or {}).get("rateId")) if data["cells"] else None
            while True:
                rows = sorted((parse_rate_cell(c) for c in data["cells"]), key=lambda r: r["publish_time"], reverse=True)
                seen += len(rows)
                older = False
                for r in rows:
                    if r["publish_time"] and r["publish_time"][:10] < since:
                        older = True
                        continue
                    rv = self._review(t, r, sort)
                    if rv is not None:
                        yield rv
                if (by_time and older) or pages >= self.max_pages or (data["total"] and seen >= data["total"]) or not rows:
                    break
                if not self._click(page, SEL_NEXT):
                    break
                nxt = self._wait_json(rec, page, RATE_RX)
                if nxt is None:
                    raise LayoutChanged("点击“下一页”后未收到 queryRateList.do 响应")
                pages += 1
                data = self._page_data(t, nxt, pages)
                first_id = str((data["cells"][0] or {}).get("rateId")) if data["cells"] else None
                if first_id is not None and first_id == last_first:
                    break
                last_first = first_id
        finally:
            _detach(page, rec)

    def _page_data(self, t: Target, resp: dict, n: int) -> dict:
        if resp.get("status") and int(resp["status"]) >= 400:
            raise LayoutChanged(f"queryRateList.do HTTP {resp['status']}")
        data = parse_rate_page(resp.get("json"))
        q = dict(up.parse_qsl(up.urlsplit(resp["url"]).query))
        save_raw(self.key, f"rate_{t.object_id}", dict(url_params=q, page=n, body=scrub(resp.get("json"))))
        d = self._detail.setdefault(t.object_id, {})
        d.update(score=data["score"], total=data["total"], dims=data["dims"], sort_param=q.get("sort"))
        return data

    def _enrich(self, t: Target, meta: dict) -> None:
        """详情页补齐店铺ID/名称/标题；未核验映射且品牌为空时，用标题+公司名再推断一次。"""
        if not meta.get("has_state") and not meta.get("title"):
            raise LayoutChanged("详情页缺少 window.__INITIAL_STATE__")
        changed = False
        for k_t, k_m in (("shop_id", "shop_id"), ("shop_name", "shop_name"), ("title", "title")):
            if not getattr(t, k_t) and meta.get(k_m):
                setattr(t, k_t, meta[k_m])
                changed = True
        for k in ("seller_id", "company", "category_id"):
            if meta.get(k) and t.extra.get(k) != meta[k]:
                t.extra[k] = meta[k]
                changed = True
        if not t.brand and t.mapping_status != "已核验":
            m = apply_mapping(self.key, t.object_id, t.title, "", meta.get("company") or t.shop_name)
            if m["brand"]:
                t.brand, t.ship, t.mapping_status = m["brand"], m["ship"], m["mapping_status"]
                changed = True
        self._detail.setdefault(t.object_id, {}).update(shop_id=t.shop_id)
        if changed:
            self.store.upsert_targets([t])

    def _review(self, t: Target, r: dict, sort: str) -> Optional[Review]:
        if not r["content"]:
            return None
        rid = r["review_id"] or fingerprint(self.name, t.object_id, r["publish_time"], r["content"])
        return self.review(t, review_id=rid, content=r["content"], publish_time=r["publish_time"],
                           rating_raw=r["rating"], rating_scale="5star" if r["rating"] is not None else "none", rating_5=r["rating"],
                           author_hash=author_hash(r["nick"]), travel_date=r["travel_date"], reply_text=r["reply_text"],
                           reply_time=r["reply_time"], append_text=r["append_text"], append_time=r["append_time"], has_media=r["has_media"],
                           raw=dict(sku=r["sku"], package=r["package"], pics=r["pics"], videos=r["videos"], reply_id=r["reply_id"], sort=sort))

    # ------------------------------------------------------------ 经营快照（来自搜索卡片 + 评价接口，不额外加载页面）
    def snapshots(self, ctx, page, targets: list[Target]) -> list[ProductSnapshot]:
        by_id = {t.object_id: t for t in targets}
        out = []
        for iid, cards in self._cards.items():
            t, det = by_id.get(iid), self._detail.get(iid, {})
            for kw, it in cards:
                out.append(ProductSnapshot(
                    platform=self.name, object_id=iid, snapshot_date=today(), query=kw, dep_city="", title=it["title"],
                    brand=t.brand if t else "", ship=t.ship if t else "", vendor=it.get("shop_name", ""), price=it.get("price"),
                    sold_total=it.get("sold"), score=det.get("score") if det.get("score") is not None else it.get("score"),
                    review_count=det.get("total") if det.get("total") is not None else it.get("review_count"), url=DETAIL_URL.format(id=iid),
                    extra=dict(sold_text=it.get("sold_text", ""), sold_is_lower_bound="+" in str(it.get("sold_text", "")),
                               buyer_loc=self._buyer_loc, nav=it.get("nav", ""), cate_id=it.get("cate_id", ""), tags=it.get("tags", []),
                               shop_id=det.get("shop_id", ""), seller_id=it.get("seller_id", ""), dims=det.get("dims", {}))))
        return out

    # ------------------------------------------------------------ 登录 hooks（LoginManager 调用；run_ota login/keepalive 用 __new__ 构造，不能依赖实例属性）
    def is_logged_in(self, ctx, page) -> Optional[bool]:
        """无登录 cookie → False（不加载页面）；有 → 打开飞猪首页，读页面自带的会员信息接口判定。page=None 时交给默认 cookie 判定。"""
        if page is None:
            return None
        if not has_login_cookie(ctx):
            return False
        url = (platform_cfg(self.key).get("login") or {}).get("probe_url") or HOME
        rec = Recorder(page, [USERINFO_RX])
        try:
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_timeout(5000)
            if LOGIN_RX.search(page.url or ""):
                return False
            check_challenge(page, self.key)
            states = [login_state(x.get("json"), x.get("text", "")) for x in rec.items]
        finally:
            _detach(page, rec)
        # 什么都没收到时不能当作已登录（会话已被服务端注销时 cookie 仍在）；判为未登录 → 走扫码恢复，扫码页会自动识别仍有效的会话
        return True if True in states and False not in states else False

    def whoami(self, ctx, page) -> str:
        """登录账号昵称（只用于核对是否采集专用账号，不保存）。来自淘宝/飞猪登录 cookie _nk_ / tracknick（未用真实账号验证）。"""
        for name in ("_nk_", "tracknick", "lgc"):
            for c in ctx.cookies():
                if c.get("name") == name and c.get("value"):
                    return decode_nick(c["value"])
        return ""


def has_login_cookie(ctx) -> bool:
    import time
    now_ts = time.time()
    return any(c.get("name") in LOGIN_COOKIES and c.get("value") and (c.get("expires", -1) in (-1, 0) or c["expires"] > now_ts)
               and re.search(r"taobao\.com|fliggy\.com", c.get("domain", "")) for c in ctx.cookies())
