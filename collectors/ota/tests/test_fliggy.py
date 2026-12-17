"""飞猪采集器离线测试：解析函数 + 用假页面驱动的 discover / fetch_reviews / 登录 hooks。不访问网络。

fixtures/fliggy_*.json 的字段名与层级来自 2026-12-15 实测响应，取值全部为合成数据。
"""
import copy
import json
import os

import pytest

import browser
from common import AuthExpired, Blocked, LayoutChanged, author_hash
from notify import Notifier
from platforms import fliggy as F

FX = os.path.join(os.path.dirname(__file__), "fixtures")


def fx(name):
    with open(os.path.join(FX, name), encoding="utf-8") as f:
        return json.load(f)


def search_html(data):
    return f'<html><body><div id="root"></div><script data-from="server">window.__INITIAL_DATA__={json.dumps(data, ensure_ascii=False)}</script></body></html>'


def detail_html(d=None):
    d = d or fx("fliggy_detail_state.json")
    return (f'<script>window._asyncshop_params = "{d["_asyncshop_params"]}";</script>'
            f'<script>window.__INITIAL_STATE__ = {json.dumps(d["__INITIAL_STATE__"], ensure_ascii=False)};</script>'
            '<div class="item-comments-wrap J_LiftFloor" id="J_Comments"></div>')


# ------------------------------------------------------------------ 纯解析
def test_search_ssr_parse():
    items, meta = F.parse_search_html(search_html(fx("fliggy_search_h5.json")))
    assert [i["item_id"] for i in items] == ["900000000001", "900000000002", "900000000003"]      # 酒店卡片无 itemId，跳过
    a, b, c = items
    assert a["shop_name"] == "测试世纪游轮旗舰店" and a["price"] == 2999.0 and a["sold"] == 5000 and a["sold_text"] == "已售5000+"
    assert a["seller_id"] == "1000001" and b["seller_id"] == ""          # 卖家ID只在广告卡片 trackArgs 里
    assert a["score"] == 4.9 and a["nav"] == "SHIP" and a["url"].endswith("id=900000000001")
    assert b["sold"] == 12000 and c["sold"] is None
    assert meta == dict(docs_found=37, has_more=True, keyword="世纪游轮", buyer_loc="重庆")
    assert F.parse_search_html("<html>no ssr</html>") == ([], {})


@pytest.mark.parametrize("s,n", [("已售5000+", 5000), ("已售1.2万+", 12000), ("86", 86), ("已售 3w+", 30000), ("", None), (None, None)])
def test_parse_count(s, n):
    assert F.parse_count(s) == n


def test_rate_page_and_cells():
    data = F.parse_rate_page(fx("fliggy_rate_list.json"))
    assert data["total"] == 3 and data["score"] == 4.8 and data["dims"] == {"旅行交通": 4.7, "酒店住宿": 4.9}
    assert data["tags"][0] == dict(tag_id=":6", tip="最新", count=3)
    r1, r2, r3 = [F.parse_rate_cell(c) for c in data["cells"]]
    assert r1["review_id"] == "1000000000001" and r1["publish_time"] == "2026-12-12T20:15:03" and r1["content"].startswith("测试评价一")
    assert r1["travel_date"] == "2026-12-08" and r1["package"] == "标准阳台房2人" and r1["sku"]["出游人群"] == "成人"
    assert r1["reply_text"] == "测试回复：感谢您的认可。" and r1["reply_id"] == "2000000000001"
    assert r1["append_text"] == "测试追评：岸上游讲解不错。" and r1["append_time"] == "2026-12-14T09:00:00"
    assert r1["rating"] is None and not r1["has_media"] and r1["nick"] == "测***客"
    assert r2["travel_date"] == "" and r2["has_media"] and r2["pics"] == 1 and r2["reply_text"] == "" and r2["nick"] == ""
    assert r3["content"] == ""                                   # 系统默认文案不入库


def test_reply_append_shapes_and_rating():
    assert F._text_time([{"content": "a", "replyDate": "2026-12-01"}, {"content": "b"}]) == ("a / b", "2026-12-01")
    c = dict(fx("fliggy_rate_list.json")["module"]["rateList"]["rateCellList"][1], score=4)
    assert F.parse_rate_cell(c)["rating"] == 4.0
    assert F.parse_rate_cell(dict(c, score=0))["rating"] is None


def test_rate_page_errors():
    with pytest.raises(AuthExpired):
        F.parse_rate_page({"success": False, "messageCode": "NEED_LOGIN", "errTrace": "请先登录"})
    with pytest.raises(LayoutChanged):
        F.parse_rate_page({"success": False, "messageCode": "SYSTEM_ERROR"})
    with pytest.raises(LayoutChanged):
        F.parse_rate_page({"success": True, "module": {"rateScore": {}}})
    with pytest.raises(LayoutChanged):
        F.parse_rate_page(None)
    with pytest.raises(LayoutChanged):
        F.parse_rate_cell({"foo": 1})
    empty = F.parse_rate_page({"success": True, "module": {"rateList": {"total": 0, "rateCellList": None}}})
    assert empty["total"] == 0 and empty["cells"] == []


def test_detail_parse():
    d = F.parse_detail_html(detail_html())
    assert d["title"].startswith("测试商品") and d["shop_id"] == "2000001" and d["shop_name"] == "测试世纪游轮旗舰店"
    assert d["company"] == "重庆测试世纪游轮有限公司" and d["seller_id"] == "1000001" and d["category_id"] == "124720017" and d["has_state"]
    fallback = F.parse_detail_html('<div class="item-title"><h1 class="title-txt"><span>某商品</span></h1></div>'
                                   '<a class="shop-name" href="//shop1.taobao.com" title="某店">某店</a>')
    assert fallback["title"] == "某商品" and fallback["shop_name"] == "某店" and not fallback["has_state"]


def test_generic_items_and_links():
    j = {"data": {"list": [{"itemId": 912345678901, "title": "长江三峡 世纪荣耀号 5天4晚", "shopName": "某店", "price": "2999", "sold": "已售30"},
                           {"itemId": 123, "title": "太短的ID"}, {"id": 1, "name": "非商品"}]}}
    g = F.parse_generic_items(j)
    assert len(g) == 1 and g[0]["item_id"] == "912345678901" and g[0]["sold"] == 30 and g[0]["shop_name"] == "某店"
    links = [{"href": "https://traveldetail.fliggy.com/item.htm?spm=a&id=900000000009&x=1", "text": ""},
             {"href": "https://traveldetail.fliggy.com/item.htm?id=900000000009", "text": "世纪传奇号 重庆-宜昌 4天3晚\n¥2599起\n已售300+"},
             {"href": "https://www.fliggy.com/other", "text": "x"}]
    li = F.parse_item_links(links)
    assert li == [dict(item_id="900000000009", title="世纪传奇号 重庆-宜昌 4天3晚", shop_name="", seller_id="", price=2599.0,
                       sold_text="已售300+", sold=300, score=None, review_count=None, nav="", cate_id="", tags=[],
                       url="https://traveldetail.fliggy.com/item.htm?id=900000000009")]


def test_login_state_and_nick():
    assert F.login_state({"api": "mtop.alitrip.ffatouch.membercenter.userinfo.get", "ret": ["GET_USER_INFO_UNLOGIN::用户未登录"]}) is False
    assert F.login_state({"ret": ["FAIL_SYS_TOKEN_EMPTY::令牌为空"]}) is None
    assert F.login_state({"ret": ["SUCCESS::调用成功"], "data": {}}) is True
    assert F.login_state(None, 'try{jsonp89({"code":"100002","isLogin":false})}catch(e){}') is False
    assert F.decode_nick("%5Cu6d4b%5Cu8bd5abc") == "测试abc"
    assert F.scrub({"a": [{"userNick": "x", "rateContent": "y"}]}) == {"a": [{"userNick": None, "rateContent": "y"}]}


def test_platform_config():
    c = browser.platform_cfg("fliggy")
    lg = c["login"]
    assert "cookie2" not in lg["cookies_any"] and "unb" in lg["cookies_any"]       # cookie2 匿名也会下发
    assert lg["qr"]["selector"] == "#qrcode-img" and lg["qr"]["expired_text"] == "二维码已失效" and lg["qr"]["ttl_s"] == 180
    assert c["pace"]["min_seconds"] >= 8 and not c["mobile"]


# ------------------------------------------------------------------ 假页面
class Resp:
    def __init__(self, url, body, status=200, rt="xhr"):
        self.url, self._b, self.status = url, body, status
        self.request = type("Req", (), {"resource_type": rt})()

    def text(self):
        return self._b


class Loc:
    def __init__(self, page, sel):
        self.page, self.sel = page, sel

    @property
    def first(self):
        return self

    def count(self):
        return 1 if self.sel in self.page.present else 0

    def get_attribute(self, name):
        return self.page.classes.get(self.sel, "")

    def is_visible(self):
        return self.count() > 0

    def click(self, timeout=None):
        self.page.clicks.append(self.sel)
        for u, b in self.page.on_click(self.sel):
            self.page.emit(u, b)

    def scroll_into_view_if_needed(self, timeout=None):
        self.page.scrolled += 1


class Mouse:
    def __init__(self, page):
        self.page = page

    def wheel(self, x, y):
        self.page.wheels += 1
        for u, b in self.page.on_wheel():
            self.page.emit(u, b)


class FakePage:
    def __init__(self, router, on_click=None, on_wheel=None, present=(), classes=None, body="正常页面"):
        self.router, self._on_click, self._on_wheel = router, on_click, on_wheel
        self.present, self.classes, self.body = set(present), dict(classes or {}), body
        self.url, self.html, self.handlers = "about:blank", "", []
        self.clicks, self.loads, self.wheels, self.scrolled = [], [], 0, 0
        self.mouse = Mouse(self)
        self.links = []

    def on(self, ev, cb):
        self.handlers.append(cb)

    def remove_listener(self, ev, cb):
        self.handlers.remove(cb)

    def emit(self, url, body):
        for h in list(self.handlers):
            h(Resp(url, body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)))

    def goto(self, url, wait_until=None):
        self.loads.append(url)
        self.url, self.html, resps = self.router(url)
        for u, b in resps:
            self.emit(u, b)

    def on_click(self, sel):
        return self._on_click(sel) if self._on_click else []

    def on_wheel(self):
        return self._on_wheel() if self._on_wheel else []

    def content(self):
        return self.html

    def inner_text(self, sel, timeout=None):
        return self.body

    def wait_for_timeout(self, ms):
        pass

    def locator(self, sel):
        return Loc(self, sel)

    def eval_on_selector_all(self, sel, js):
        return self.links

    def screenshot(self, **kw):
        return b""


def make(store, **kw):
    c = F.Crawler(store=store, notifier=Notifier(dry_run=True), **kw)
    c.pacer.lo = c.pacer.hi = 0
    return c


RATE = "https://traveldetail.fliggy.com/async/queryRateList.do?id={id}&tagId=:0&pageNo={p}&sort={s}&pageSize=3"


def rate_body(dates, total, start=0):
    base = fx("fliggy_rate_list.json")
    tpl = base["module"]["rateList"]["rateCellList"][1]
    cells = []
    for i, d in enumerate(dates):
        c = copy.deepcopy(tpl)
        c.update(rateId=3000000000000 + start + i, rateDate=d, rateContent=f"合成评价{start + i}", userNick=f"用户{start + i}")
        cells.append(c)
    base["module"]["rateList"].update(total=total, rateCellList=cells)
    return base


@pytest.fixture
def quiet(monkeypatch):
    saved = []
    monkeypatch.setattr(F, "save_raw", lambda pf, name, obj: saved.append(obj))
    monkeypatch.setattr(browser, "evidence", lambda *a, **k: "")
    return saved


def detail_scenario(iid, sort_control=True, total=7):
    """按推荐首屏 3 条；点“按时间”后每页 3 条，日期递减；第 3 页“下一页”置灰。"""
    by_time = [["2026-12-14 10:00:00", "2026-12-12 10:00:00", "2026-12-10 10:00:00"],
               ["2026-12-08 10:00:00", "2026-12-06 10:00:00", "2026-12-03 10:00:00"],
               ["2026-11-20 10:00:00"]]
    state = {"page": 1, "sorted": False}
    present = {F.SEL_COMMENTS, F.SEL_NEXT} | ({F.SEL_SORT_TIME} if sort_control else set())
    classes = {}

    def router(url):
        return url, detail_html(), [(RATE.format(id=iid, p=1, s=0), rate_body(["2026-12-03 10:00:00", "2026-12-14 10:00:00", "2026-11-20 10:00:00"], total, 100))]

    def on_click(sel):
        if sel == F.SEL_SORT_TIME:
            state.update(page=1, sorted=True)
            return [(RATE.format(id=iid, p=1, s=1), rate_body(by_time[0], total, 0))]
        if sel == F.SEL_NEXT:
            state["page"] += 1
            if state["page"] >= 3:
                classes[F.SEL_NEXT] = "btn disabled"
            if state["sorted"]:
                return [(RATE.format(id=iid, p=state["page"], s=1), rate_body(by_time[state["page"] - 1], total, 10 * state["page"]))]
            return [(RATE.format(id=iid, p=state["page"], s=0), rate_body(["2026-12-13 10:00:00", "2026-12-01 10:00:00", "2026-12-09 10:00:00"], total, 10 * state["page"]))]
        return []

    return FakePage(router, on_click=on_click, present=present, classes=classes)


# ------------------------------------------------------------------ fetch_reviews
def test_fetch_reviews_by_time_stops_at_since(store, quiet):
    c = make(store)
    t = c.mapped("product", "900000000004", title="", shop_name="")
    page = detail_scenario("900000000004")
    revs = list(c.fetch_reviews(None, page, t, "2026-12-05"))
    assert [r.publish_time[:10] for r in revs] == ["2026-12-14", "2026-12-12", "2026-12-10", "2026-12-08", "2026-12-06"]
    assert page.clicks == [F.SEL_SORT_TIME, F.SEL_NEXT]            # 第 2 页出现早于 since 的评价即停
    assert c.pacer.used == 3 and len(page.loads) == 1
    r = revs[0]
    assert r.platform == "飞猪" and r.object_type == "product" and r.rating_scale == "none" and r.rating_5 is None
    assert r.author_hash == author_hash("用户0") and "用户0" not in json.dumps(r.raw, ensure_ascii=False)
    assert r.raw["sort"] == "时间" and r.has_media and r.source_channel == "fliggy"
    # 详情页补齐：标题/店铺ID/店铺名；品牌由公司名推断，并回写 targets 表
    assert t.shop_id == "2000001" and t.shop_name == "测试世纪游轮旗舰店" and t.brand == "世纪" and t.mapping_status == "自动识别"
    assert r.shop_id == "2000001" and r.brand == "世纪"
    row = store.c.execute("select shop_id, brand from targets where object_id='900000000004'").fetchone()
    assert tuple(row) == ("2000001", "世纪")
    assert all(x["body"]["module"]["rateList"]["rateCellList"][0]["userNick"] is None for x in quiet)    # 留档已去昵称
    assert c._detail["900000000004"]["total"] == 7 and c._detail["900000000004"]["sort_param"] == "1"


def test_fetch_reviews_max_pages(store, quiet):
    c = make(store, max_pages=1)
    t = c.mapped("product", "900000000004", title="x")
    page = detail_scenario("900000000004")
    revs = list(c.fetch_reviews(None, page, t, "2026-01-01"))
    assert len(revs) == 3 and page.clicks == [F.SEL_SORT_TIME]


def test_fetch_reviews_without_sort_control_pages_to_end(store, quiet):
    c = make(store)
    t = c.mapped("product", "900000000004", title="x")
    page = detail_scenario("900000000004", sort_control=False)
    revs = list(c.fetch_reviews(None, page, t, "2026-12-05"))
    assert page.clicks == [F.SEL_NEXT, F.SEL_NEXT]                 # 不能确认时间序 → 不提前停，翻到“下一页”置灰
    assert all(r.publish_time[:10] >= "2026-12-05" for r in revs) and revs[0].raw["sort"] == "推荐"
    assert len(revs) == 5                                          # 1 + 2 + 2 条在窗口内


def test_fetch_reviews_login_redirect_and_challenge(store, quiet):
    c = make(store)
    t = c.mapped("product", "900000000004", title="x")
    login = FakePage(lambda u: ("https://login.taobao.com/member/login.jhtml?redirectURL=x%2F_____tmd_____%2Fpage%2Flogin_jump", "", []))
    with pytest.raises(AuthExpired):
        list(c.fetch_reviews(None, login, t, "2026-12-01"))
    slider = FakePage(lambda u: (u, "<html></html>", []), body="亲，请拖动下方滑块完成验证\n通过验证以确保正常访问")
    with pytest.raises(Blocked):
        list(c.fetch_reviews(None, slider, t, "2026-12-01"))
    nocomments = FakePage(lambda u: (u, detail_html(), []), present=())
    with pytest.raises(LayoutChanged):
        list(c.fetch_reviews(None, nocomments, t, "2026-12-01"))
    gone = FakePage(lambda u: (u, '<h1 class="title-txt"><span>x</span></h1>', []), body="很抱歉，您查看的宝贝不存在")
    assert list(c.fetch_reviews(None, gone, t, "2026-12-01")) == []


def test_fetch_reviews_xhr_challenge(store, quiet):
    c = make(store)
    t = c.mapped("product", "900000000004", title="x")
    punish = "https://traveldetail.fliggy.com/async/queryRateList.do/_____tmd_____/punish?x5secdata=abc&x5step=1"
    page = FakePage(lambda u: (u, detail_html(), [(punish, "<html>滑块</html>")]), present={F.SEL_COMMENTS})
    with pytest.raises(Blocked):
        list(c.fetch_reviews(None, page, t, "2026-12-01"))


# ------------------------------------------------------------------ discover + 快照
def test_discover_and_snapshots(store, quiet):
    c = make(store)
    c.disc = {"keywords": ["世纪游轮", "美维游轮"], "search_urls": [F.DEFAULT_SEARCH_URLS[0]], "scrolls": 1}
    c.targets_cfg = dict(c.targets_cfg, items=["900000000777"], mapping=[])
    data = fx("fliggy_search_h5.json")
    more = {"api": "mtop.trip.search.srp.list", "ret": ["SUCCESS::调用成功"],
            "data": {"srps": [{"auctions": [copy.deepcopy(data["pageInitialProps"]["pageData"]["model"]["srps"][0]["auctions"][0])]}]}}
    more["data"]["srps"][0]["auctions"][0]["fields"]["extendData"]["itemId"] = "900000000005"
    more["data"]["srps"][0]["auctions"][0]["fields"]["originTitle"] = "世纪荣耀号 测试下拉加载商品"
    cond = {"data": {"x": [{"itemId": 999999999999, "title": "筛选条件里的伪商品"}]}}
    page = FakePage(lambda u: (u, search_html(data), [("https://h5api.m.taobao.com/h5/mtop.trip.search.condition.cache.render/1.0?x", cond)]),
                    on_wheel=lambda: [("https://h5api.m.taobao.com/h5/mtop.trip.search.srp.list/1.0?data=1", more)])
    ts = c.discover(None, page)
    by = {t.object_id: t for t in ts}
    assert set(by) == {"900000000777", "900000000001", "900000000002", "900000000003", "900000000005"}
    assert "999999999999" not in by                                    # 筛选条件接口不当作结果
    assert len(page.loads) == 2 and c.pacer.used == 4                  # 2 词 × (打开 + 下拉 1 次)
    a = by["900000000001"]
    assert a.brand == "世纪" and a.ship == "世纪梦想号" and a.mapping_status == "自动识别" and a.self_operated is None
    assert a.shop_name == "测试世纪游轮旗舰店" and a.shop_id == "" and a.extra["queries"] == ["世纪游轮", "美维游轮"]
    assert by["900000000002"].brand == "美维" and by["900000000003"].brand == ""
    assert c.wanted(by["900000000001"]) and not c.wanted(by["900000000003"])
    assert c.wanted(by["900000000777"])                                # targets.yaml items 固定采
    snaps = c.snapshots(None, page, ts)
    assert len(snaps) == 8 and {s.query for s in snaps} == {"世纪游轮", "美维游轮"}
    s = next(x for x in snaps if x.object_id == "900000000002")
    assert s.sold_total == 12000 and s.price == 3599.0 and s.extra["sold_is_lower_bound"] and s.extra["buyer_loc"] == "重庆"
    store.save_snapshots(snaps)
    assert store.c.execute("select count(*) from product_snapshots").fetchone()[0] == 4


def test_discover_only_ids_skips_search(store, quiet):
    c = make(store, only={"900000000001"})
    page = FakePage(lambda u: pytest.fail("不应打开搜索页"))
    ts = c.discover(None, page)
    assert [t.object_id for t in ts] == ["900000000001"] and c.wanted(ts[0])


def test_discover_nothing_parsed_is_layout_changed(store, quiet):
    c = make(store)
    c.disc = {"keywords": ["世纪游轮"], "search_urls": F.DEFAULT_SEARCH_URLS, "scrolls": 1}
    page = FakePage(lambda u: (u, "<html>空</html>", []))
    with pytest.raises(LayoutChanged):
        c.discover(None, page)
    assert len(page.loads) == 2                                        # H5 与 PC 两个模板都试过


def test_search_login_wall_is_auth_expired(store, quiet):
    c = make(store)
    c.disc = {"keywords": ["世纪游轮"], "search_urls": F.DEFAULT_SEARCH_URLS}
    page = FakePage(lambda u: ("https://login.m.taobao.com/havanaone/login/login.htm?bizEntrance=taobao_h5", "", []))
    with pytest.raises(AuthExpired):
        c.discover(None, page)


# ------------------------------------------------------------------ 登录 hooks
class Ctx:
    def __init__(self, cookies):
        self._c = cookies

    def cookies(self):
        return self._c


def test_login_hooks():
    hooks = F.Crawler.__new__(F.Crawler)          # run_ota login/keepalive 的构造方式：无 __init__
    assert hooks.is_logged_in(Ctx([]), None) is None
    assert hooks.is_logged_in(Ctx([{"name": "cookie2", "value": "x" * 32, "domain": ".taobao.com", "expires": -1}]), FakePage(lambda u: pytest.fail())) is False
    ck = [{"name": "unb", "value": "123", "domain": ".taobao.com", "expires": -1},
          {"name": "_nk_", "value": "%5Cu6d4b%5Cu8bd5", "domain": ".taobao.com", "expires": -1}]
    unlogin = FakePage(lambda u: (u, "", [("https://h5api.m.fliggy.com/h5/mtop.alitrip.ffatouch.membercenter.userinfo.get/1.0?x",
                                          {"ret": ["GET_USER_INFO_UNLOGIN::用户未登录"]})]))
    assert hooks.is_logged_in(Ctx(ck), unlogin) is False and unlogin.handlers == []
    ok = FakePage(lambda u: (u, "", [("https://h5api.m.fliggy.com/h5/mtop.alitrip.ffatouch.membercenter.userinfo.get/1.0?x",
                                     {"ret": ["SUCCESS::调用成功"], "data": {}})]))
    assert hooks.is_logged_in(Ctx(ck), ok) is True
    redirect = FakePage(lambda u: ("https://login.taobao.com/member/login.jhtml", "", []))
    assert hooks.is_logged_in(Ctx(ck), redirect) is False
    assert hooks.whoami(Ctx(ck), None) == "测试"
