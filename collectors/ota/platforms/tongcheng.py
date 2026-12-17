"""同程旅行（m.ly.com）邮轮点评采集。

实测（2026-12-15，未登录）：
- 邮轮列表：m.ly.com/youlun/cruise-line-<区域>-0-0-0-0-0-0-0-0-1.html，页面自己 POST /youlun/fetch/list/getList（表单、无签名）。
  三峡区域 crsARId=8；返回 lineList（商品：id/crsSpId 船/crsCpName 公司/tcPrice/totalScore/favRate）、totalCount、
  cruisesConfig[区域]（快捷筛选的船列表，含暂无在售商品的船，如 世纪神话号 182）。
- 点评按“船”聚合：商品详情页 /cruise/webapp/detail?lineId=<商品> 请求 POST /vacation/webapp/comment
  {"project":"youlun","lineId":<船ID crsSpId>,...}，接口没有商品参数 → 同一条船的所有商品共用一个点评池。
  全部点评页 /tourism/comment/list?lineId=<船ID>&labId=0&project=youlun：
  “推荐”= orderType 1，“最新”= orderType 3（按 dpTime 倒序，实测）；pageSize 10；只有第 1 页返回 totalCount/labs/评分。
- rating 标志位：点评页“差评”tab（labId=4）只返回 rating=3 的点评 → 3=差评（实测）；rating=1 为常规好评，
  rating=2 出现在“整体满意但有遗憾”的点评上 → 按同程惯例 1=好评/2=中评/3=差评（1、2 为推断，未见对应 tab）。
  score 字段在所有点评上都是 5（含差评），不是真实星级 → rating_5 留空，score 仅存 raw。
- 点评接口无需登录；登录后是否多给数据未验证（没有账号）。所以 needs_login=False，登录配置留给 login/keepalive 命令备用。
- 登录：手机版登录页无扫码；PC 登录页 passport.ly.com 只有账号密码/短信 + 微信/QQ/支付宝快捷登录，
  页面预载了腾讯滑块组件（不可见，但 body 文本含“安全验证”，会让 check_challenge 误判）。
  扫码路径 = PC 登录页勾选协议 → 微信快捷登录 → open.weixin.qq.com 二维码（需要采集专用同程账号已绑定微信）。
- 船ID 182：cruisesConfig 写“世纪游轮/世纪神话号”，在售商品写“楚天轮船/长江神话号”。点评池按船ID，可能混有更名前的点评；
  映射以在售商品为准（extra.config_name 留痕）。targets.yaml 映射按采集日作用于整个对象，无法按点评日期拆分。
"""
from __future__ import annotations

import html
import json
import re
import time
import urllib.parse
from typing import Any, Iterator, Optional

from base import BaseCrawler
from browser import Recorder, check_challenge, goto, page_fetch, save_raw
from common import Blocked, LayoutChanged, ProductSnapshot, Review, Target, author_hash, clean_text, fingerprint, norm_date, today, scrub_pii

ORIGIN = "https://m.ly.com"
LIST_PAGE = ORIGIN + "/youlun/cruise-line-{area}-0-0-0-0-0-0-0-0-1.html"
LIST_API = ORIGIN + "/youlun/fetch/list/getList"
COMMENT_API = ORIGIN + "/vacation/webapp/comment"
COMMENT_PAGE = ORIGIN + "/tourism/comment/list?lineId={sid}&labId=0&project=youlun"
DETAIL_PAGE = ORIGIN + "/cruise/webapp/detail?lineId={pid}"
PASSPORT = "https://passport.ly.com/"

ORDER_NEWEST = 3            # 点评页“最新”
LAB_ALL = 1                 # labId 1=全部，4=差评，5=有图（其余为话题标签）
RATING_FLAG = {1: "好评", 2: "中评", 3: "差评"}
FORM_HEADERS = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8", "X-Requested-With": "XMLHttpRequest"}
JSON_HEADERS = {"Content-Type": "application/json"}


# ---------------------------------------------------------------- 纯解析（离线可测）
def list_form(area: Any, page: int, page_size: int = 60, sort: str = "appLocationNew:asc") -> str:
    """与列表页自己发出的 getList 表单一致。"""
    fields = [("isInit", "true" if page == 1 else "false"), ("sort", sort), ("page", page), ("pagesize", page_size),
              ("crsSpId", ""), ("crsARId", area), ("crsARSubId", ""), ("pm", ""), ("priceRegion", ""), ("days", ""),
              ("crsUpPtId", ""), ("crsCpId", ""), ("keyword", ""), ("gd[]", ""), ("gd[]", ""), ("lbId", ""), ("newLabelId", ""),
              ("updateList", 1), ("updatefilter", 0), ("updateShipFilter", 0), ("newVersion", 1), ("supplierGroup", 1), ("pure", "")]
    return urllib.parse.urlencode(fields)


def _num(v: Any) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x


def parse_list(J: Any) -> tuple[list[dict], int]:
    """getList → (商品列表, totalCount)。"""
    if not isinstance(J, dict) or "lineList" not in J:
        raise LayoutChanged("同程 getList 缺少 lineList")
    out = []
    for x in J.get("lineList") or []:
        if not isinstance(x, dict) or not x.get("id"):
            continue
        out.append(dict(
            product_id=str(x["id"]), title=clean_text(x.get("title")), sub_title=clean_text(x.get("subTitle")),
            ship_id=str(x.get("crsSpId") or ""), ship_name=clean_text(x.get("crsSpName")),
            company_id=str(x.get("crsCpId") or ""), company=clean_text(x.get("crsCpName")),
            price=_num(x.get("tcPrice")), score=_num(x.get("totalScore")), fav_rate=_num(x.get("favRate")),
            days=x.get("days"), nights=x.get("nights"), up_port=x.get("crsUpPtName"), down_port=x.get("crsDownPtName"),
            next_date=x.get("lineDate") or "", n_dates=len(x.get("gdList") or []), area=x.get("crsARName") or "",
            url=DETAIL_PAGE.format(pid=x["id"])))
    try:
        total = int(J.get("totalCount") or 0)
    except (TypeError, ValueError):
        total = 0
    return out, total


def parse_ship_config(J: Any, area: Any) -> list[dict]:
    """cruisesConfig[区域]：列表页顶部的船快捷筛选，包含暂时没有在售商品的船。"""
    cfg = (J or {}).get("cruisesConfig") if isinstance(J, dict) else None
    rows = (cfg or {}).get(str(area)) or []
    return [dict(ship_id=str(x.get("crsSpId")), ship_name=clean_text(x.get("crsSpName")), company_id=str(x.get("crsCpId") or ""),
                 company=clean_text(x.get("crsCpName"))) for x in rows if isinstance(x, dict) and x.get("crsSpId")]


def group_ships(products: list[dict], config_ships: list[dict] = ()) -> list[dict]:
    """商品按船聚合（点评池按船）。船ID → 船名/公司/商品ID列表/最低价/列表评分。"""
    ships: dict[str, dict] = {}
    for p in products:
        sid = p.get("ship_id")
        if not sid:
            continue
        s = ships.setdefault(sid, dict(ship_id=sid, ship_name=p["ship_name"], company=p["company"], company_id=p["company_id"],
                                       products=[], source="list"))
        s["products"].append({k: p.get(k) for k in ("product_id", "title", "price", "score", "fav_rate", "next_date", "up_port", "down_port")})
    for c in config_ships:
        if c["ship_id"] not in ships:
            ships[c["ship_id"]] = dict(c, products=[], source="config")
        elif (c["ship_name"], c["company"]) != (ships[c["ship_id"]]["ship_name"], ships[c["ship_id"]]["company"]):
            # 同一船ID两处写法不同（实测 182：快捷筛选“世纪游轮/世纪神话号”，在售商品“楚天轮船/长江神话号”）→ 以在售商品为准，留痕待人工核验
            ships[c["ship_id"]].update(config_name=c["ship_name"], config_company=c["company"])
    out = []
    for s in ships.values():
        prices = [p["price"] for p in s["products"] if p.get("price")]
        scores = [p["score"] for p in s["products"] if p.get("score")]
        s.update(min_price=min(prices) if prices else None, list_score=max(scores) if scores else None,
                 product_ids=[p["product_id"] for p in s["products"]])
        out.append(s)
    return out


def comment_body(ship_id: Any, page: int, page_size: int = 10, order: int = ORDER_NEWEST, lab: int = LAB_ALL) -> dict:
    return {"project": "youlun", "lineId": str(ship_id), "labId": lab, "orderType": order, "pageIndex": page, "pageSize": page_size}


def parse_comments(J: Any) -> tuple[list[dict], Optional[dict]]:
    """点评接口 → (点评列表, 第1页的汇总或 None)。"""
    if not isinstance(J, dict) or "comments" not in J:
        raise LayoutChanged("同程点评接口缺少 comments")
    rows = J.get("comments") or []
    for c in rows:
        if not isinstance(c, dict) or "content" not in c or "dpTime" not in c:
            raise LayoutChanged("同程点评缺少 content/dpTime 字段")
    summary = None
    if "totalCount" in J:
        labs = {str(x.get("labName")): x.get("labNum") for x in J.get("labs") or [] if isinstance(x, dict)}
        summary = dict(total=_int(J.get("totalCount")), score=_num(J.get("resScore")), satisfaction=J.get("satisfaction"),
                       sub_scores=J.get("subItemScores") or {}, labs=labs, bad=_int(labs.get("差评")) or 0,
                       ai_summary=clean_text(J.get("summary"))[:300])
    return rows, summary


def _int(v: Any) -> Optional[int]:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _text(v: Any) -> str:
    # 接口里的正文是 HTML 转义过的（&lt;br&gt;）：先反转义再去标签
    return clean_text(html.unescape(str(v or "")))


def _reply(c: dict) -> tuple[str, str]:
    parts = [_text(c.get("sjReply")), _text(c.get("tcReply"))]
    t = c.get("replyTime") or ""
    for r in c.get("replyList") or []:          # 未见过非空样本：兼容常见字段名
        if isinstance(r, dict):
            parts.append(_text(r.get("content") or r.get("replyContent") or r.get("reply")))
            t = t or r.get("replyTime") or r.get("time") or ""
        elif isinstance(r, str):
            parts.append(_text(r))
    return " / ".join(dict.fromkeys(p for p in parts if p)), norm_date(t)


def review_fields(c: dict, ship_id: str, platform: str = "同程") -> dict:
    """单条点评 → Review 关键字参数（不含对象字段）。不保存昵称/头像。"""
    content = _text(c.get("content"))
    pt = norm_date(c.get("dpTime"))
    rid = str(c.get("dpGuid") or "") or fingerprint(platform, ship_id, pt, content)
    reply, reply_time = _reply(c)
    flag = _int(c.get("rating"))
    imgs = c.get("images") or []
    raw = dict(dpGuid=c.get("dpGuid"), rating=c.get("rating"), rating_label=RATING_FLAG.get(flag, ""), score=c.get("score"),
               dpTime=c.get("dpTime"), location=c.get("location") or "", userLevel=c.get("userLevel"), best=c.get("best"),
               images=len(imgs) if isinstance(imgs, list) else 0)
    return dict(review_id=rid, content=content, publish_time=pt, rating_raw=flag if flag is not None else c.get("rating"),
                rating_scale="tc_flag", rating_5=None, author_hash=author_hash(c.get("userName") or c.get("nickName")),
                reply_text=reply, reply_time=reply_time, has_media=bool(imgs), raw=raw)


def ship_snapshot(t: Target, summary: dict, platform: str = "同程", date: str = "") -> ProductSnapshot:
    """船级点评汇总（总分、点评数、差评数、分项分）。object_id 加 ship: 前缀，与商品快照区分。"""
    ex = t.extra or {}
    return ProductSnapshot(platform=platform, object_id=f"ship:{t.object_id}", snapshot_date=date or today(), title=t.title,
                           brand=t.brand, ship=t.ship, vendor=ex.get("company", ""), price=ex.get("min_price"),
                           score=summary.get("score"), review_count=summary.get("total"), url=t.url,
                           extra=dict(level="ship", bad_count=summary.get("bad"), labs=summary.get("labs"),
                                      sub_scores=summary.get("sub_scores"), satisfaction=summary.get("satisfaction"),
                                      product_ids=ex.get("product_ids", []), list_score=ex.get("list_score")))


# ---------------------------------------------------------------- 登录辅助（腾讯滑块组件是否真的显示）
VISIBLE_CAPTCHA_JS = """() => {
  const els = Array.from(document.querySelectorAll('[class*="tencent-captcha"], [id^="tcaptcha"], iframe[src*="captcha"]'));
  for (const e of els) {
    const r = e.getBoundingClientRect();
    if (r.width * r.height < 4000) continue;
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    if (cx < 0 || cy < 0 || cx > innerWidth || cy > innerHeight) continue;
    let shown = true;
    for (let x = e; x && x !== document.documentElement; x = x.parentElement) {
      const s = getComputedStyle(x);
      if (s.display === 'none' || s.visibility === 'hidden' || parseFloat(s.opacity) < 0.05) { shown = false; break; }
    }
    const hit = document.elementFromPoint(cx, cy);
    if (shown && hit && (hit === e || e.contains(hit))) return true;
  }
  return false;
}"""


# ---------------------------------------------------------------- 采集器
class Crawler(BaseCrawler):
    key = "tongcheng"
    name = "同程"
    needs_login = False     # 点评接口公开可读；登录配置见 platforms.yaml，供 login/keepalive 备用

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        d = (self.targets_cfg or {}).get("discover") or {}
        self.areas = d.get("areas") or [8]
        self.list_pages = int(d.get("list_max_pages", 4))
        self.list_size = int(d.get("list_page_size", 60))
        self.page_size = int(d.get("comment_page_size", 10))
        self.summaries: dict[str, dict] = {}
        self._targets: dict[str, Target] = {}

    # ------------------------------------------------------------ 发现：商品 → 船
    def discover(self, ctx, page) -> list[Target]:
        products, cfg_ships = [], []
        for area in self.areas:
            rec = Recorder(page, [r"/youlun/fetch/list/getList"])
            goto(page, LIST_PAGE.format(area=area), self.pacer, self.key, wait_ms=4000)
            first = [x for x in rec.take() if isinstance(x.get("json"), dict) and "lineList" in x["json"]]
            try:
                page.remove_listener("response", rec._on)
            except Exception:
                pass
            got, n_area = 0, 0
            for p in range(1, self.list_pages + 1):
                if p == 1 and first:
                    J = first[0]["json"]
                else:
                    J = page_fetch(page, LIST_API, "POST", list_form(area, p, self.list_size), FORM_HEADERS, pacer=self.pacer)
                rows, total = parse_list(J)
                if p == 1:
                    cfg_ships += parse_ship_config(J, area)
                products += rows
                got += len(rows)
                n_area = total
                if not rows or got >= total:
                    break
            self.note(f"区域{area} 商品 {got}/{n_area}")
        targets = []
        for s in group_ships(products, cfg_ships):
            extra = {k: s.get(k) for k in ("company", "company_id", "product_ids", "min_price", "list_score", "source")}
            if s.get("config_name"):
                extra.update(config_name=s["config_name"], config_company=s["config_company"])
                self.note(f"船ID {s['ship_id']} 名称不一致：在售商品 {s['company']}/{s['ship_name']}，快捷筛选 {s['config_company']}/{s['config_name']}（待人工核验）")
            extra["products"] = s["products"][:30]
            t = self.mapped("ship", s["ship_id"], title=s["ship_name"], ship_text=s["ship_name"], company=s["company"],
                            url=COMMENT_PAGE.format(sid=s["ship_id"]), extra=extra)
            targets.append(t)
            self._targets[t.object_id] = t
        return targets

    # ------------------------------------------------------------ 点评：按船，最新在前
    def fetch_reviews(self, ctx, page, t: Target, since: str) -> Iterator[Review]:
        if not (page.url or "").startswith(ORIGIN + "/"):
            goto(page, COMMENT_PAGE.format(sid=t.object_id), self.pacer, self.key)
        for p in range(1, self.max_pages + 1):
            J = page_fetch(page, COMMENT_API, "POST", json.dumps(comment_body(t.object_id, p, self.page_size)), JSON_HEADERS, pacer=self.pacer)
            try:
                rows, summary = parse_comments(J)
            except LayoutChanged:
                save_raw(self.key, "layout_comment", {"ship": t.object_id, "page": p, "body": str(scrub_pii(J))[:3000]})
                raise
            if summary:
                self.summaries[t.object_id] = summary
            older = False
            for c in rows:
                kw = review_fields(c, t.object_id, self.name)
                if kw["publish_time"] and kw["publish_time"][:10] < since:
                    older = True
                    continue
                yield self.review(t, **kw)
            total = (self.summaries.get(t.object_id) or {}).get("total")
            if older or len(rows) < self.page_size or (total is not None and p * self.page_size >= total):
                break

    def snapshots(self, ctx, page, targets: list[Target]) -> list[ProductSnapshot]:
        by_id = {t.object_id: t for t in targets}
        return [ship_snapshot(by_id[sid], s, self.name) for sid, s in self.summaries.items() if sid in by_id]

    # ------------------------------------------------------------ 登录 hooks（LoginManager 调用；run_ota login 时未执行 __init__）
    def qr_prepare(self, page) -> None:
        """login_url 是会员页（m.ly.com/member，文本无验证词）；这里转到 PC 登录页 → 勾选协议 → 微信快捷登录 → 微信二维码页。

        PC 登录页预载了腾讯滑块组件，文本含“安全验证”，通用 check_challenge 会误判；这里只在组件真正显示时才判定为验证页。
        """
        page.goto(PASSPORT, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        if page.evaluate(VISIBLE_CAPTCHA_JS):
            raise Blocked("同程登录页显示滑块验证")
        page.locator("#privacy_checkbox").first.click(timeout=8000)
        time.sleep(1.5)
        page.locator("a.sp_weix").first.click(timeout=8000)
        page.wait_for_url(re.compile(r"open\.weixin\.qq\.com/"), timeout=20000)
        page.wait_for_timeout(2000)
        check_challenge(page, self.key, allow_login=True)
