"""去哪儿列表解析与经营快照的离线测试（fixtures 为真实字段结构 + 合成数据）。不访问网络、不启动浏览器。"""
import contextlib
import json
import os
import urllib.parse

import pytest

import base
from common import BudgetExhausted, LayoutChanged
from notify import Notifier
from platforms import qunar as qn

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def load(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return json.load(f)


def test_parse_list_and_fields():
    rows, n = qn.parse_list(load("qunar_list.json"))
    assert n == 3 and len(rows) == 3
    assert [qn.is_cruise(r) for r in rows] == [True, True, False]
    f = qn.product_fields(rows[0])
    assert f["object_id"] == "8000000001" and f["list_id"] == "900000001"
    assert (f["price"], f["original_price"], f["sold_total"], f["sold_90d"], f["sold_15d"]) == (3800.0, 4900.0, 60, 9, 1)
    assert f["score"] is None                                   # productScore "0.0" = 无评分
    assert f["vendor"] == "测试旅行社甲" and f["board_city"] == "重庆"
    assert f["url"] == "https://touch.dujia.qunar.com/pg/cruise/detail_ticket/index?id=8000000001"
    g = qn.product_fields(rows[1])
    assert g["score"] == 4.7 and g["original_price"] is None


def test_layout_changed():
    with pytest.raises(LayoutChanged):
        qn.parse_list(load("qunar_list_error.json"))
    with pytest.raises(LayoutChanged):
        qn.parse_list({"ret": True, "data": {"list": {"numFound": 1}}})
    with pytest.raises(LayoutChanged):
        qn.parse_list(None)
    with pytest.raises(LayoutChanged):
        qn.product_fields({"title": "无ID"})


def test_urls():
    u = urllib.parse.urlparse(qn.list_api_url("重庆", "三峡游轮", 60, 60))
    q = dict(urllib.parse.parse_qsl(u.query))
    assert u.path == "/list" and q["dep"] == "重庆" and q["query"] == "三峡游轮" and q["limit"] == "60,60" and q["category"] == "邮轮"
    assert "category" not in qn.list_api_url("上海", "x", 0, 10, category="")
    assert qn.list_page_url("上海", "三峡游轮").startswith("https://touch.dujia.qunar.com/p/list?dep=")


def test_to_snapshot():
    f = qn.product_fields(qn.parse_list(load("qunar_list.json"))[0][0])
    s = qn.to_snapshot(f, "上海", "三峡游轮", "世纪", "世纪荣耀号", rank=1, num_found=3, date="2026-12-15")
    assert (s.platform, s.object_id, s.dep_city, s.query, s.snapshot_date) == ("去哪儿", "8000000001", "上海", "三峡游轮", "2026-12-15")
    assert (s.sold_total, s.sold_90d, s.sold_15d, s.price) == (60, 9, 1, 3800.0)
    assert s.extra["list_id"] == "900000001" and s.extra["rank"] == 1 and s.review_count is None


# ---------------------------------------------------------------- 采集流程（假页面）
class FakePage:
    url = "about:blank"


class FakeCtx:
    def __init__(self):
        self.pages = [FakePage()]


@pytest.fixture
def fake_site(monkeypatch):
    calls = []

    def goto(page, url, pacer, platform, wait_ms=0):
        pacer.wait()
        calls.append(("goto", url))
        page.url = url

    def page_fetch(page, url, method="GET", body=None, headers=None, pacer=None):
        assert pacer is not None
        pacer.wait()
        assert page.url.startswith(qn.ORIGIN)
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        calls.append(("list", q["dep"], q["query"], q["limit"]))
        return load("qunar_list.json")

    monkeypatch.setattr(qn, "goto", goto)
    monkeypatch.setattr(qn, "page_fetch", page_fetch)
    return calls


def crawler(store, **kw):
    c = qn.Crawler(store=store, notifier=Notifier(dry_run=True), **kw)
    c.pacer.lo = c.pacer.hi = 0
    c.deps, c.queries = ["上海", "重庆"], ["三峡游轮", "世纪游轮"]
    return c


def test_run_snapshots_per_dep_city(store, fake_site, monkeypatch):
    @contextlib.contextmanager
    def fake_ctx(*a, **k):
        yield FakeCtx()
    monkeypatch.setattr(base, "open_context", fake_ctx)
    c = crawler(store)
    r = c.run()
    assert r["status"] == "ok_new" and r["expected"] == 0 and r["rows"] == 0        # 无点评：不进入逐对象采集；存了经营快照算“有新增”
    assert [x for x in fake_site if x[0] == "list"] == [("list", d, q, "0,60") for d in ("上海", "重庆") for q in ("三峡游轮", "世纪游轮")]
    snaps = store.c.execute("select object_id, dep_city, queries, brand, sold_15d from product_snapshots order by dep_city, object_id").fetchall()
    # 2 个邮轮商品 × 2 个出发城市；同城两个关键词命中同一商品只存一份并合并关键词；跟团游商品被 category 过滤
    assert [(s["object_id"], s["dep_city"]) for s in snaps] == [("8000000001", "上海"), ("8000000002", "上海"), ("8000000001", "重庆"), ("8000000002", "重庆")]
    assert {s["queries"] for s in snaps} == {"三峡游轮|世纪游轮"}
    assert {s["object_id"]: s["brand"] for s in snaps} == {"8000000001": "世纪", "8000000002": "黄金"}
    tg = store.c.execute("select object_id, object_type, brand, shop_name, extra from targets where platform='去哪儿' order by object_id").fetchall()
    assert [(t["object_id"], t["object_type"], t["brand"]) for t in tg] == [("8000000001", "product", "世纪"), ("8000000002", "product", "黄金")]
    assert json.loads(tg[0]["extra"])["dep_cities"] == ["上海", "重庆"] and tg[0]["shop_name"] == "测试旅行社甲"
    assert list(c.fetch_reviews(None, None, None, "2026-01-01")) == []


def test_budget_keeps_partial_snapshots(store, fake_site):
    c = crawler(store, budget=3)          # 1 次 goto + 2 次列表请求后预算耗尽
    ts = c.discover(FakeCtx(), FakeCtx().pages[0])
    assert len(ts) == 2 and c.partial
    snaps = c.snapshots(None, None, ts)
    assert {s.dep_city for s in snaps} == {"上海"} and all(s.extra.get("partial_run") for s in snaps)
    with pytest.raises(BudgetExhausted):
        c.pacer.wait()


def test_paging_stops_at_num_found(store, monkeypatch):
    page_calls = []
    big = load("qunar_list.json")
    big["data"]["list"]["numFound"] = 5

    def page_fetch(page, url, method="GET", body=None, headers=None, pacer=None):
        pacer.wait()
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        page_calls.append(q["limit"])
        return big if q["limit"] == "0,3" else {"ret": True, "data": {"list": {"numFound": 5, "results": []}}}
    monkeypatch.setattr(qn, "page_fetch", page_fetch)
    c = crawler(store)
    c.page_size = 3
    c._search(FakePage(), "上海", "三峡游轮")
    assert page_calls == ["0,3", "3,3"] and len(c.rows) == 2
