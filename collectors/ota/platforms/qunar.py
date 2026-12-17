"""去哪儿度假（touch.dujia.qunar.com）邮轮：商品经营快照（价格/累计·90天·15天已售），按出发城市。

实测（2026-12-15，未登录）：
- 列表页 /p/list?dep=<出发城市>&query=<关键词> 自己发出 GET /list?modules=list,bookingInfo,...&limit=<起始>,<条数>（无签名）；
  data.list.numFound 为总数，results 每条含 encodeId（详情页“编号”）、company/shipName、price/originalPrice、
  soldCount/soldCount90/soldCount15、wrapperName（供应商店铺）、jumpInfo.touchUrl。category=邮轮 只保留邮轮商品。
  dep 是用户所在出发城市（影响排序和“多地出发”价格），商品本身的登船城市在 dep 字段（如 重庆）。
- 邮轮详情页 /pg/cruise/detail_ticket/index?id=<encodeId>：只有 详情/行程/须知 三个 tab，接口 /cruise/detail/info 里
  isLogin=false、无点评字段，前端 bundle（vacation_cruise detail/index）里没有任何 comment/点评 代码 → H5 不展示点评，
  登录与否都没有点评入口。列表里 productScore=0.0、productCommentLabels=null。供应商有售后分 supplier.postSaleScore。
- 因此：discover 返回商品对象（用于映射与看板），fetch_reviews 不产出；needs_login=False；snapshots() 写经营快照。
- 登录（备用）：PC 登录页 user.qunar.com/passport/login.jsp 有“手机扫码安全登录”二维码（去哪儿App/微信扫），
  手机号+短信验证码表单；会员接口 user.qunar.com/index/basic 未登录时返回 {"errmsg":"用户未登录"}。
"""
from __future__ import annotations

import urllib.parse
from typing import Any, Iterator, Optional

from base import BaseCrawler
from browser import goto, page_fetch, save_raw
from common import BudgetExhausted, LayoutChanged, ProductSnapshot, Review, Target, clean_text, today

ORIGIN = "https://touch.dujia.qunar.com"
LIST_PAGE = ORIGIN + "/p/list?"
LIST_API = ORIGIN + "/list?"
DETAIL_PAGE = ORIGIN + "/pg/cruise/detail_ticket/index?id={eid}"


# ---------------------------------------------------------------- 纯解析（离线可测）
def list_page_url(dep: str, query: str) -> str:
    return LIST_PAGE + urllib.parse.urlencode({"dep": dep, "query": query})


def list_api_url(dep: str, query: str, start: int, size: int, category: str = "邮轮") -> str:
    q = {"modules": "list,bookingInfo", "dep": dep, "query": query, "originalquery": query, "type": "all", "ddf": "true",
         "filterTagPlatform": "mobile_touch", "limit": f"{start},{size}"}
    if category:
        q["category"] = category
    return LIST_API + urllib.parse.urlencode(q)


def parse_list(J: Any) -> tuple[list[dict], int]:
    """列表接口 → (原始商品列表, numFound)。"""
    if not isinstance(J, dict):
        raise LayoutChanged("去哪儿列表接口返回非 JSON")
    if J.get("ret") is False:
        raise LayoutChanged(f"去哪儿列表接口 ret=false：{str(J.get('errmsg') or J.get('errcode') or '')[:80]}")
    lst = (J.get("data") or {}).get("list") if isinstance(J.get("data"), dict) else None
    if not isinstance(lst, dict) or "results" not in lst:
        raise LayoutChanged("去哪儿列表接口缺少 data.list.results")
    try:
        n = int(lst.get("numFound") or 0)
    except (TypeError, ValueError):
        n = 0
    return [r for r in lst.get("results") or [] if isinstance(r, dict)], n


def _num(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _int(v: Any) -> Optional[int]:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def is_cruise(r: dict) -> bool:
    return "邮轮" in {r.get("subFunction"), r.get("twoLeveltype"), r.get("ttsRouteAllType")}


def product_fields(r: dict) -> dict:
    """单个列表商品 → 规范字段。object_id 用 encodeId（详情页“编号”，详情链接 id 参数）。"""
    eid = str(r.get("encodeId") or r.get("ttsEnid") or r.get("sourceurl") or r.get("id") or "")
    if not eid:
        raise LayoutChanged("去哪儿列表商品缺少 encodeId/id")
    jump = r.get("jumpInfo") or {}
    score = _num(r.get("productScore"))
    return dict(
        object_id=eid, list_id=str(r.get("id") or ""), title=clean_text(r.get("title") or (r.get("mainSearchMap") or {}).get("title")),
        company=clean_text(r.get("company")), ship_name=clean_text(r.get("shipName")),
        price=_num(r.get("price")), original_price=_num(r.get("originalPrice")),
        sold_total=_int(r.get("soldCount")), sold_90d=_int(r.get("soldCount90")), sold_15d=_int(r.get("soldCount15")),
        score=score if score else None, vendor=clean_text(r.get("wrapperName")), vendor_score=_num(r.get("wrapperScore")),
        supplier_id=str(r.get("supplierId") or ""), board_city=r.get("dep") or "", days=r.get("dayHotelNight") or "",
        route=r.get("routeSummary") or "", next_date=r.get("recentValidperiodsDate") or "",
        url=jump.get("touchUrl") or DETAIL_PAGE.format(eid=eid))


def to_snapshot(f: dict, dep_city: str, query: str, brand: str = "", ship: str = "", rank: Optional[int] = None,
                num_found: Optional[int] = None, date: str = "", platform: str = "去哪儿") -> ProductSnapshot:
    """sold_* 是平台滚动/累计值：只作为当天快照保存，不得逐日相加。"""
    return ProductSnapshot(
        platform=platform, object_id=f["object_id"], snapshot_date=date or today(), query=query, dep_city=dep_city,
        title=f["title"], brand=brand, ship=ship, vendor=f["vendor"], price=f["price"], original_price=f["original_price"],
        sold_total=f["sold_total"], sold_90d=f["sold_90d"], sold_15d=f["sold_15d"], score=f["score"], review_count=None, url=f["url"],
        extra=dict(list_id=f["list_id"], company=f["company"], ship_name=f["ship_name"], vendor_score=f["vendor_score"],
                   supplier_id=f["supplier_id"], board_city=f["board_city"], days=f["days"], route=f["route"],
                   next_date=f["next_date"], rank=rank, num_found=num_found))


# ---------------------------------------------------------------- 采集器
class Crawler(BaseCrawler):
    key = "qunar"
    name = "去哪儿"
    needs_login = False     # H5 邮轮商品无点评；列表与快照公开可读。登录配置见 platforms.yaml，供 login/keepalive 备用
    has_reviews = False

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        d = (self.targets_cfg or {}).get("discover") or {}
        self.deps = list(d.get("dep_cities") or ["上海"])
        self.queries = list(d.get("queries") or ["三峡游轮"])
        self.category = d.get("category", "邮轮")
        self.page_size = int(d.get("page_size", 60))
        self.list_pages = int(d.get("max_pages", 4))
        self.rows: list[tuple[str, str, int, int, dict]] = []     # (出发城市, 关键词, 名次, numFound, 规范字段)
        self.partial = ""
        self._map: dict[str, Target] = {}

    def discover(self, ctx, page) -> list[Target]:
        goto(page, list_page_url(self.deps[0], self.queries[0]), self.pacer, self.key, wait_ms=3000)
        try:
            for dep in self.deps:              # 上海为长期基线，放第一位：预算不足时优先保证
                for q in self.queries:
                    self._search(page, dep, q)
        except BudgetExhausted as e:
            self.partial = f"{e}（已完成 {len({(d, q) for d, q, *_ in self.rows})} 组 出发城市×关键词）"
            self.note("列表未覆盖完整：" + self.partial)
        out: dict[str, Target] = {}
        for dep, q, rank, n, f in self.rows:
            if f["object_id"] in out:
                out[f["object_id"]].extra.setdefault("dep_cities", [])
                if dep not in out[f["object_id"]].extra["dep_cities"]:
                    out[f["object_id"]].extra["dep_cities"].append(dep)
                continue
            t = self.mapped("product", f["object_id"], title=f["title"], ship_text=f["ship_name"], company=f["company"],
                            shop_id=f["supplier_id"], shop_name=f["vendor"], url=f["url"],
                            extra=dict(list_id=f["list_id"], company=f["company"], ship_name=f["ship_name"], board_city=f["board_city"],
                                       days=f["days"], dep_cities=[dep]))
            out[t.object_id] = t
        self._map = out
        self.note(f"商品 {len(out)} 个（{len(self.rows)} 条 出发城市×关键词 命中）")
        if not out and not self.partial:
            raise LayoutChanged(f"去哪儿列表没有得到任何邮轮商品（解析 {getattr(self, "_n_raw", 0)} 条，按品类过滤后为 0；字段或品类标识可能已变）")
        return list(out.values())

    def _search(self, page, dep: str, q: str) -> None:
        got, seen = 0, set()
        for p in range(self.list_pages):
            J = page_fetch(page, list_api_url(dep, q, p * self.page_size, self.page_size, self.category), pacer=self.pacer)
            try:
                rows, n = parse_list(J)
            except LayoutChanged:
                save_raw(self.key, "layout_list", {"dep": dep, "q": q, "page": p, "body": str(J)[:3000]})
                raise
            self._n_raw = getattr(self, "_n_raw", 0) + len(rows)
            for r in rows:
                got += 1
                if self.category and not is_cruise(r):
                    continue
                f = product_fields(r)
                if f["object_id"] in seen:
                    continue
                seen.add(f["object_id"])
                self.rows.append((dep, q, got, n, f))
            if not rows or got >= n:
                break

    def wanted(self, t: Target) -> bool:
        """H5 邮轮商品没有点评：不进入逐对象点评采集（台账 expected=0），商品只做映射与快照。"""
        return self.has_reviews and super().wanted(t)

    def fetch_reviews(self, ctx, page, t: Target, since: str) -> Iterator[Review]:
        return iter(())

    def snapshots(self, ctx, page, targets: list[Target]) -> list[ProductSnapshot]:
        self.snapshot_partial = bool(self.partial)      # BaseCrawler 据此把台账记为“部分覆盖”
        snaps = []
        for dep, q, rank, n, f in self.rows:
            t = self._map.get(f["object_id"])
            s = to_snapshot(f, dep, q, t.brand if t else "", t.ship if t else "", rank, n)
            if self.partial:
                s.extra["partial_run"] = self.partial
            snaps.append(s)
        return snaps
