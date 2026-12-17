"""同程解析与采集流程的离线测试（fixtures 为真实字段结构 + 合成数据）。不访问网络、不启动浏览器。"""
import contextlib
import csv
import json
import os

import pytest

import base
import common
from common import LayoutChanged
from notify import Notifier
from platforms import tongcheng as tc

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def load(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- 纯解析
def test_parse_list_and_group_ships():
    J = load("tongcheng_list.json")
    prods, total = tc.parse_list(J)
    assert total == 4 and [p["product_id"] for p in prods] == ["9101", "9102", "9103", "9104"]
    assert prods[0]["ship_id"] == "9001" and prods[0]["company"] == "世纪游轮" and prods[0]["price"] == 5000.0
    cfg = tc.parse_ship_config(J, 8)
    assert [c["ship_id"] for c in cfg] == ["9001", "9004"]
    ships = {s["ship_id"]: s for s in tc.group_ships(prods, cfg)}
    assert set(ships) == {"9001", "9002", "9003", "9004"}
    assert ships["9001"]["product_ids"] == ["9101", "9102"] and ships["9001"]["min_price"] == 4200.0
    assert ships["9004"]["source"] == "config" and ships["9004"]["product_ids"] == []
    assert ships["9003"]["list_score"] is None          # totalScore "0.0" 视为无评分
    assert "config_name" not in ships["9001"]


def test_group_ships_flags_config_name_conflict():
    """实测船ID 182：快捷筛选写“世纪游轮/世纪神话号”，在售商品写“楚天轮船/长江神话号” → 以在售商品为准并留痕。"""
    J = load("tongcheng_list.json")
    prods, _ = tc.parse_list(J)
    cfg = [dict(c, ship_name="世纪旧名号") if c["ship_id"] == "9001" else c for c in tc.parse_ship_config(J, 8)]
    s = {x["ship_id"]: x for x in tc.group_ships(prods, cfg)}["9001"]
    assert s["ship_name"] == "世纪凯歌号" and s["config_name"] == "世纪旧名号" and s["config_company"] == "世纪游轮"


def test_list_form_matches_page_request():
    body = tc.list_form(8, 2, 60)
    assert "isInit=false" in body and "crsARId=8" in body and "page=2" in body and "pagesize=60" in body
    assert body.count("gd%5B%5D=") == 2 and "sort=appLocationNew%3Aasc" in body


def test_parse_list_layout_changed():
    with pytest.raises(LayoutChanged):
        tc.parse_list({"totalCount": 3})
    with pytest.raises(LayoutChanged):
        tc.parse_comments({"totalCount": 3})
    with pytest.raises(LayoutChanged):
        tc.parse_comments({"comments": [{"dpGuid": "x"}]})


def test_parse_comments_and_review_fields():
    rows, summary = tc.parse_comments(load("tongcheng_comments_p1.json"))
    assert len(rows) == 10
    assert summary["total"] == 13 and summary["score"] == 4.8 and summary["bad"] == 1 and summary["labs"]["差评"] == 1
    r0 = tc.review_fields(rows[0], "9001")
    assert r0["review_id"] == "aaaaaaaa-0000-0000-0000-000000000001"
    assert r0["content"] == "测试好评内容一 第二段文字"                  # &lt;br&gt; 反转义后去掉
    assert r0["publish_time"] == "2026-12-12T09:10:11"
    assert (r0["rating_raw"], r0["rating_scale"], r0["rating_5"]) == (1, "tc_flag", None)
    assert r0["has_media"] is True and r0["raw"]["images"] == 2 and r0["raw"]["location"] == "重庆"
    assert r0["author_hash"] and r0["author_hash"] != "测试用户甲"
    assert "userName" not in r0["raw"] and "userAvatar" not in r0["raw"]
    assert "测试用户甲" not in json.dumps(r0, ensure_ascii=False)
    r1 = tc.review_fields(rows[1], "9001")
    assert r1["rating_raw"] == 3 and r1["raw"]["rating_label"] == "差评"
    assert r1["reply_text"] == "测试商家回复" and r1["reply_time"] == "2026-12-09T10:00:00"
    assert tc.review_fields(rows[2], "9001")["raw"]["rating_label"] == "中评"
    r4 = tc.review_fields(rows[4], "9001")                              # 无 dpGuid → 指纹
    assert r4["review_id"].startswith("fp_")
    assert r4["review_id"] == tc.review_fields(rows[4], "9001")["review_id"]
    rows2, s2 = tc.parse_comments(load("tongcheng_comments_p2.json"))
    assert len(rows2) == 3 and s2 is None                               # 第 2 页起只有 comments


def test_reply_list_variants():
    c = load("tongcheng_comments_p1.json")["comments"][0]
    c = dict(c, replyList=[{"content": "列表回复", "replyTime": "2026-12-13 08:00:00"}, "纯文本回复"])
    f = tc.review_fields(c, "9001")
    assert f["reply_text"] == "列表回复 / 纯文本回复" and f["reply_time"] == "2026-12-13T08:00:00"


# ---------------------------------------------------------------- 采集流程（假页面）
class FakePage:
    def __init__(self, url="about:blank"):
        self.url = url
        self.listeners = []

    def on(self, ev, f):
        self.listeners.append(f)

    def remove_listener(self, ev, f):
        self.listeners = [x for x in self.listeners if x != f]


class FakeCtx:
    def __init__(self):
        self.pages = [FakePage()]

    def new_page(self):
        return self.pages[0]


@pytest.fixture
def fake_site(monkeypatch):
    """假同程站点：goto 只改 URL；page_fetch 按接口返回 fixtures。记录每次调用以检查节奏与翻页。"""
    calls = []
    pages = {1: load("tongcheng_comments_p1.json"), 2: load("tongcheng_comments_p2.json")}

    def goto(page, url, pacer, platform, wait_ms=0):
        pacer.wait()
        calls.append(("goto", url))
        page.url = url

    def page_fetch(page, url, method="GET", body=None, headers=None, pacer=None):
        assert pacer is not None, "每次接口请求前必须走 pacer"
        pacer.wait()
        assert page.url.startswith("https://m.ly.com/"), "只在同源页面里调用接口"
        if url == tc.LIST_API:
            calls.append(("list", body))
            return load("tongcheng_list.json")
        if url == tc.COMMENT_API:
            b = json.loads(body)
            calls.append(("comment", b["lineId"], b["pageIndex"], b["orderType"]))
            return pages.get(b["pageIndex"], {"comments": []}) if b["lineId"] == "9001" else {"comments": [], "totalCount": 0, "labs": []}
        raise AssertionError(url)

    monkeypatch.setattr(tc, "goto", goto)
    monkeypatch.setattr(tc, "page_fetch", page_fetch)
    return calls


def crawler(store, **kw):
    c = tc.Crawler(store=store, notifier=Notifier(dry_run=True), **kw)
    c.pacer.lo = c.pacer.hi = 0
    return c


def test_fetch_reviews_newest_first_stops_at_since(store, fake_site):
    c = crawler(store)
    t = c.mapped("ship", "9001", title="世纪凯歌号", ship_text="世纪凯歌号", company="世纪游轮", url=tc.COMMENT_PAGE.format(sid="9001"))
    page = FakePage("https://m.ly.com/tourism/comment/list?lineId=9001")
    revs = list(c.fetch_reviews(None, page, t, "2026-11-25"))
    assert [r.publish_time[:10] for r in revs] == ["2026-12-12", "2026-12-08", "2026-12-01", "2026-11-28"]
    assert [x for x in fake_site if x[0] == "comment"] == [("comment", "9001", 1, tc.ORDER_NEWEST)]   # 第 1 页已早于 since，不再翻页
    assert all(r.platform == "同程" and r.object_type == "ship" and r.brand == "世纪" and r.rating_scale == "tc_flag" for r in revs)
    assert c.summaries["9001"]["total"] == 13 and c.pacer.used == 1

    fake_site.clear()
    c2 = crawler(store, max_pages=5)
    revs = list(c2.fetch_reviews(None, page, t, "2026-01-01"))
    assert len(revs) == 12                                             # 两页，2025 年那条被 since 截掉
    assert [x[2] for x in fake_site if x[0] == "comment"] == [1, 2]

    fake_site.clear()
    c3 = crawler(store, max_pages=1)
    assert len(list(c3.fetch_reviews(None, page, t, "2000-01-01"))) == 10   # max_pages 生效
    assert len([x for x in fake_site if x[0] == "comment"]) == 1


def test_fetch_reviews_opens_page_when_not_same_origin(store, fake_site):
    c = crawler(store)
    t = c.mapped("ship", "9002", title="黄金5号")
    page = FakePage("about:blank")
    assert list(c.fetch_reviews(None, page, t, "2026-01-01")) == []
    assert fake_site[0] == ("goto", tc.COMMENT_PAGE.format(sid="9002"))


def test_discover_maps_ships(store, fake_site, monkeypatch):
    real = common.load_yaml

    def yml(name):
        d = real(name)
        if name == "targets.yaml":
            d = dict(d, tongcheng=dict(d.get("tongcheng") or {}, mapping=[
                {"object_id": "9004", "brand": "世纪", "ship": "世纪神话号", "valid_from": "2026-01-01", "note": "测试"}]))
        return d
    monkeypatch.setattr(common, "load_yaml", yml)
    monkeypatch.setattr(base, "load_yaml", yml)
    c = crawler(store)
    ts = {t.object_id: t for t in c.discover(FakeCtx(), FakePage())}
    assert fake_site[0] == ("goto", tc.LIST_PAGE.format(area=8)) and fake_site[1][0] == "list"
    assert len([x for x in fake_site if x[0] == "list"]) == 1                 # totalCount=4 已取全
    assert ts["9001"].brand == "世纪" and ts["9001"].ship == "世纪凯歌号" and ts["9001"].mapping_status == "自动识别"
    assert ts["9001"].extra["product_ids"] == ["9101", "9102"] and ts["9001"].url.endswith("lineId=9001&labId=0&project=youlun")
    assert ts["9002"].brand == "黄金"
    assert ts["9003"].brand == "" and not c.wanted(ts["9003"])                # 识别不出品牌：只入 targets 表，不采评价
    assert ts["9004"].mapping_status == "已核验" and ts["9004"].extra["source"] == "config"


def test_run_end_to_end(store, fake_site, monkeypatch):
    @contextlib.contextmanager
    def fake_ctx(*a, **k):
        yield FakeCtx()
    monkeypatch.setattr(base, "open_context", fake_ctx)
    c = crawler(store)
    c.since = "2026-11-25"
    r = c.run()
    assert r["status"] == "ok_new" and r["rows"] == 4 and r["new"] == 4
    assert r["expected"] == 3                       # 9001/9002/9004（世纪、黄金），9003 未识别品牌不采
    rows = list(csv.DictReader(open(r["export"], encoding="utf-8-sig")))
    assert {x["rating_scale"] for x in rows} == {"tc_flag"} and {x["rating"] for x in rows} == {""}
    assert {x["rating_raw"] for x in rows} == {"1", "2", "3"}
    snap = {s["object_id"]: s for s in store.c.execute(
        "select object_id, score, review_count, extra from product_snapshots where platform='同程'").fetchall()}
    assert set(snap) == {"ship:9001", "ship:9002", "ship:9004"}           # 船级点评汇总（无点评的船记 0）
    assert (snap["ship:9001"]["score"], snap["ship:9001"]["review_count"]) == (4.8, 13)
    assert json.loads(snap["ship:9001"]["extra"])["bad_count"] == 1 and snap["ship:9002"]["review_count"] == 0
    tgt = store.c.execute("select count(*) from targets where platform='同程'").fetchone()[0]
    assert tgt == 4


def test_visible_captcha_js_is_a_function():
    assert tc.VISIBLE_CAPTCHA_JS.strip().startswith("() =>") and "elementFromPoint" in tc.VISIBLE_CAPTCHA_JS
