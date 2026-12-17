"""大众点评 H5 解析与采集流程的离线测试。fixtures 字段名来自实测接口/页面 JS，取值全部为合成数据。不访问网络。"""
import contextlib
import datetime as dt
import json
import os
from types import SimpleNamespace

import pytest

import platforms.dianping as D
from common import CST, AuthExpired, Blocked, LayoutChanged, load_yaml
from notify import Notifier

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
TODAY = dt.datetime(2026, 12, 15, 10, 0, tzinfo=CST)


def fx(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- 假页面：把响应交给真实的 PageRecorder 处理
class FakeResp:
    def __init__(self, url, body=None, status=200, rt="xhr"):
        self.url, self.status, self._body = url, status, body
        self.request = SimpleNamespace(resource_type=rt)

    def text(self):
        return self._body if isinstance(self._body, str) else json.dumps(self._body, ensure_ascii=False)


class FakeLoc:
    def __init__(self, page, key):
        self.page, self.key = page, key
        self.first = self

    def count(self):
        return 1 if self.key in self.page.script else 0

    def click(self, timeout=0):
        if self.key not in self.page.script:
            raise TimeoutError("no element")
        self.page.events.append(self.key)
        self.page.emit(self.key)


class FakePage:
    """script: 事件 → 该事件后页面收到的响应。事件：('goto', url 片段) / 'click:<文字>' / ('scroll', 第几次)。"""

    def __init__(self, script, redirect=None):
        self.script, self.redirect, self.url, self.h, self.events, self.n_scroll = script, redirect or {}, "", [], [], 0
        self.links = []

    def on(self, ev, h):
        self.h.append(h)

    def remove_listener(self, ev, h):
        self.h.remove(h)

    def emit(self, key):
        for r in self.script.get(key, []):
            for h in list(self.h):
                h(r)

    def wait_for_timeout(self, ms):
        pass

    def locator(self, sel, has_text=None):
        return FakeLoc(self, f"click:{has_text}")

    def get_by_text(self, text, exact=False):
        return FakeLoc(self, f"click:{text}")

    def eval_on_selector_all(self, sel, js):
        return self.links


def fake_nav(monkeypatch, module):
    def goto(page, url, pacer, platform, wait_ms=0):
        pacer.wait()
        page.events.append(("goto", url))
        page.url = next((v for k, v in page.redirect.items() if k in url), url)
        for k in list(page.script):
            if isinstance(k, tuple) and k[0] == "goto" and k[1] in url:
                page.emit(k)

    def scroll(page, times=1, pause_ms=0, pacer=None, platform=""):
        for _ in range(times):
            pacer.wait()
            page.n_scroll += 1
            page.events.append(("scroll", page.n_scroll))
            page.emit(("scroll", page.n_scroll))
    monkeypatch.setattr(module, "goto", goto)
    monkeypatch.setattr(module, "scroll", scroll)
    monkeypatch.setattr(module, "save_raw", lambda *a, **k: "")


LIST = "https://mapi.dianping.com/mapi/review/outsidesiftedreviewlist.bin?referid=SHOP1&start=0&yodaReady=h5"
YODA = FakeResp("https://s0.meituan.net/mxx/yoda/yoda.seed.js", "var x=1", rt="script")    # 正常页面也会加载


def crawler(store, **kw):
    c = D.Crawler(store=store, notifier=Notifier(dry_run=True), since_days=30, **kw)
    c.pacer.lo = c.pacer.hi = 0
    return c


# ---------------------------------------------------------------- 纯函数
def test_breadcrumb_category_and_kind():
    info = D.parse_breadcrumb(fx("dianping_breadcrumb.json"))
    assert info["city"] == "宜昌" and info["poi_category"] == "生活服务>交通设施>港口/码头"
    assert D.poi_kind(info["poi_category"]) == "pier"
    assert D.poi_kind("", "世纪游轮旗舰店") == "cruise" and D.poi_kind("购物>旅行社") == "travel_agency"
    with pytest.raises(LayoutChanged):
        D.parse_breadcrumb({"code": 200, "data": {"city": {}}})


def test_review_list_fields():
    items, meta = D.parse_review_list(fx("dianping_reviewlist_p1.json"))
    assert meta["next_start"] == 3 and meta["is_end"] is False and D.newest_tab(meta["tabs"])["name"] == "最新"
    f = [D.review_fields(x, today=TODAY) for x in items]
    a, b, c = f
    assert a["review_id"] == "9101" and a["publish_time"] == "2026-12-12" and a["rating_raw"] == 45 and a["rating_5"] == 4.5
    assert a["rating_scale"] == "5star" and a["has_media"] and a["raw"]["pictures"] == 2 and a["raw"]["origin_platform"] == "dianping"
    assert b["content"] == "合成样例：房间隔音一般，餐厅服务不错。" and b["publish_time"] == "2026-12-10T18:20:00"
    assert b["rating_5"] == 2.0 and b["raw"]["origin_platform"] == "meituan" and b["raw"]["origin_note"] == "来自美团"
    assert c["rating_5"] is None and c["publish_time"] == "2026-12-14"
    # 隐私：只有不可逆摘要，原始用户标识不进 raw
    assert len(a["author_hash"]) == 12 and "uid9101" not in json.dumps(a, ensure_ascii=False)
    assert a["native_link_id"] == "" and a["reply_text"] == "" and a["append_text"] == ""


def test_review_list_wrapped_and_errors():
    items, meta = D.parse_review_list(fx("dianping_reviewlist_p2.json"))      # {data:{list:[]}} 包法
    assert [x["mainId"] for x in items] == [9104, 9105, 9106, 9107]
    with pytest.raises(AuthExpired):
        D.parse_review_list({"code": 419, "data": {}})
    with pytest.raises(LayoutChanged):
        D.parse_review_list({"code": 200, "data": {"reviews": []}})
    with pytest.raises(LayoutChanged):
        D.review_fields({"content": "没有ID"})


def test_font_obfuscation_is_refused():
    item = dict(fx("dianping_reviewlist_p1.json")["list"][0], content="房间很")
    with pytest.raises(LayoutChanged, match="字体混淆"):
        D.review_fields(item)
    assert D.obfuscated('<svgmtsi class="abc"></svgmtsi>') and not D.obfuscated("正常文本 4.5 分")


def test_cross_platform_link_id():
    assert D.link_id({"mtReviewId": 42}, "meituan") == "mt:42"
    assert D.link_id({"mainId": 1, "reviewId": 2}, "meituan") == ""


def test_rel_dates_and_numbers():
    assert D.rel_date("刚刚", TODAY) == "2026-12-15" and D.rel_date("5小时前", TODAY) == "2026-12-15"
    assert D.rel_date("前天", TODAY) == "2026-12-13" and D.rel_date("10天前", TODAY) == "2026-12-05"
    assert D.rel_date("更新于2026.11.03", TODAY) == "2026-11-03" and D.rel_date("2026年1月2日 08:05", TODAY) == "2026-01-02T08:05:00"
    assert D.rel_date("", TODAY) == "" and D.rel_date("火星时间", TODAY) == ""
    assert D.to_int("赞 12") == 12 and D.to_int("1.2万") == 12000 and D.star_to_5(35) == 3.5 and D.star_to_5(4) == 4


def test_search_parsers():
    links = [{"href": "https://m.dianping.com/shop/H5abcDEF", "text": "世纪游轮(合成店)\n4.6分\n旅行社"},
             {"href": "https://m.dianping.com/shop/H5abcDEF", "text": "重复"},
             {"href": "https://m.dianping.com/shopinfo/123", "text": "朝天门码头(合成)"},
             {"href": "https://m.dianping.com/download", "text": "下载App"}]
    rows = D.parse_search_links(links)
    assert [(r["shop_id"], r["title"]) for r in rows] == [("H5abcDEF", "世纪游轮(合成店)"), ("123", "朝天门码头(合成)")]
    js = {"data": {"shopList": [{"shopUuid": "k1", "shopName": "长江游轮码头(合成)", "categoryName": "港口/码头"}, {"x": 1}]}}
    assert D.parse_search_json(js) == [dict(shop_id="k1", title="长江游轮码头(合成)", category="港口/码头", snippet="")]


def test_config_login_block():
    lg = load_yaml("platforms.yaml")["platforms"]["dianping"]["login"]
    assert "dper" in lg["cookies_any"] and lg["qr"]["selector"] == "img.qrcode-img" and lg["qr"]["app_name"] == "大众点评App"
    assert load_yaml("platforms.yaml")["platforms"]["dianping"]["mobile"] is True


# ---------------------------------------------------------------- 采集流程（假页面）
def list_script():
    return {
        ("goto", "m.dianping.com/shop/"): [YODA, FakeResp("https://m.dianping.com/an/gear/dpmapp/api/poi/breadcrumb?shopId=SHOP1", fx("dianping_breadcrumb.json"))],
        ("goto", "review-list"): [YODA, FakeResp(LIST, fx("dianping_reviewlist_default.json"))],
        "click:最新": [FakeResp(LIST + "&filterid=1", fx("dianping_reviewlist_p1.json"))],
        ("scroll", 1): [FakeResp(LIST.replace("start=0", "start=3"), fx("dianping_reviewlist_p2.json"))],
    }


def test_fetch_reviews_newest_first_stops_at_since(store, monkeypatch):
    fake_nav(monkeypatch, D)
    monkeypatch.setattr(D, "now", lambda: TODAY)
    c = crawler(store)
    c.since = "2026-11-15"
    page = FakePage(list_script())
    t = c.target("SHOP1", "世纪游轮(合成店)")
    revs = list(c.fetch_reviews(None, page, t, c.since))
    assert [r.review_id for r in revs] == ["9101", "9102", "9103", "9104"]      # 9105/9106 早于 since → 停止，9107 不再读取
    assert all(r.source_channel == "dianping" and r.platform == "大众点评" and r.object_type == "poi" for r in revs)
    assert revs[0].raw["poi_category"] == "生活服务>交通设施>港口/码头" and revs[0].raw["poi_kind"] == "pier" and revs[0].raw["sorted_newest"]
    assert t.extra["poi_kind"] == "pier"
    assert ("scroll", 2) not in page.events and c.pacer.used == 4                 # 门店页、列表页、点“最新”、翻一页


def test_fetch_reviews_respects_max_pages_and_403(store, monkeypatch):
    fake_nav(monkeypatch, D)
    c = crawler(store, max_pages=1)
    t = c.target("SHOP1", "世纪游轮(合成店)", poi_category="旅游>游轮")
    revs = list(c.fetch_reviews(None, FakePage(list_script()), t, "2000-01-01"))
    assert [r.review_id for r in revs] == ["9101", "9102", "9103"]
    s = list_script()
    s["click:最新"] = [FakeResp(LIST, "<html>403 Forbidden</html>", status=403)]
    with pytest.raises(Blocked):
        list(crawler(store).fetch_reviews(None, FakePage(s), t, "2000-01-01"))


def test_login_wall_and_challenge(store, monkeypatch):
    fake_nav(monkeypatch, D)
    c = crawler(store)
    t = c.target("SHOP1", "世纪游轮(合成店)", poi_category="旅游>游轮")
    page = FakePage(list_script(), redirect={"review-list": "https://mlogin.dianping.com/mlogin/smslogin?redir=x"})
    with pytest.raises(AuthExpired):
        list(c.fetch_reviews(None, page, t, "2000-01-01"))
    s = list_script()
    s[("goto", "review-list")] = [FakeResp("https://verify.meituan.com/v2/app/general_page?action=spiderindefence", "<html/>", rt="document")]
    with pytest.raises(Blocked):
        list(crawler(store).fetch_reviews(None, FakePage(s), t, "2000-01-01"))


def test_run_end_to_end(store, monkeypatch):
    """discover（种子 + 搜索页链接）→ 评价 → 入库/台账，登录检查打桩。"""
    import base
    fake_nav(monkeypatch, D)
    page = FakePage(list_script())
    page.links = [{"href": "https://m.dianping.com/shop/SHOP1", "text": "世纪游轮(合成店)\n旅行社"},
                  {"href": "https://m.dianping.com/shop/FOOD9", "text": "火锅(合成)"}]

    @contextlib.contextmanager
    def ctx(*a, **k):
        yield SimpleNamespace(pages=[page], new_page=lambda: page)

    class Login:
        def __init__(self, *a, **k):
            pass

        def ensure(self, page):
            return "ok"
    monkeypatch.setattr(base, "open_context", ctx)
    monkeypatch.setattr(base, "LoginManager", Login)
    c = crawler(store)
    c.since = "2000-01-01"
    c.targets_cfg = {"include_brands": ["世纪"], "discover": {"cities": {"重庆": 9}, "keywords": ["世纪游轮"], "scrolls": 0}, "seeds": []}
    res = c.run()
    # 合成第2页 isEnd=false 而后续滚动没有再返回数据：入库 7 条，但对象记“未读完”、台账部分覆盖，游标不前移（下次重读）
    assert res["status"] == "partial" and res["new"] == 7
    assert store.c.execute("select status from run_objects where object_key like '%SHOP1'").fetchone()[0] == "partial"
    assert store.cursor("大众点评", "大众点评:poi:SHOP1") == ""
    row = store.c.execute("select brand, source_channel, rating_5, raw from reviews where review_id='9102'").fetchone()
    assert row["brand"] == "世纪" and row["source_channel"] == "dianping" and row["rating_5"] == 2.0
    assert json.loads(row["raw"])["origin_platform"] == "meituan"
    tg = store.c.execute("select object_id, extra from targets").fetchall()
    assert [r["object_id"] for r in tg] == ["SHOP1"] and json.loads(tg[0]["extra"])["poi_category"].endswith("港口/码头")

