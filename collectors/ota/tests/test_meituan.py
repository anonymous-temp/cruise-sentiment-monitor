"""美团 H5 解析与采集流程的离线测试。评论/搜索 fixtures 按美团公开文档化的结构构造（i.meituan.com 匿名即验证页，未能实测），取值全部合成。"""
import json
import os

import pytest

import platforms.meituan as M
from common import AuthExpired, Blocked, LayoutChanged, load_yaml
from notify import Notifier
from test_dianping import FakePage, FakeResp, fake_nav

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def fx(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return json.load(f)


def crawler(store, **kw):
    c = M.Crawler(store=store, notifier=Notifier(dry_run=True), since_days=30, **kw)
    c.pacer.lo = c.pacer.hi = 0
    return c


def test_search_json_poi_and_deal():
    rows = {(r["object_type"], r["object_id"]): r for r in M.parse_search_json(fx("meituan_search.json"))}
    assert rows[("poi", "66601")]["category"] == "游船" and rows[("poi", "66602")]["title"] == "朝天门码头（合成）"
    assert rows[("deal", "77701")]["poi_id"] == "66601"
    alt = {"data": {"list": [{"poiId": 5, "name": "长江游轮码头"}, {"dealId": 9, "title": "三峡游轮票", "poiId": 5}]}}
    assert {(r["object_type"], r["object_id"], r["poi_id"]) for r in M.parse_search_json(alt)} == {("poi", "5", ""), ("deal", "9", "5")}


def test_search_links():
    links = [{"href": "https://i.meituan.com/poi/123?ct=1", "text": "世纪游轮(合成)\n4.6分"},
             {"href": "https://i.meituan.com/deal/456.html", "text": "三峡游轮4天3晚\n¥1999"},
             {"href": "https://i.meituan.com/awp/x?poiId=789", "text": "码头(合成)"},
             {"href": "https://i.meituan.com/help", "text": "帮助"}]
    assert [(r["object_type"], r["object_id"]) for r in M.parse_search_links(links)] == [("poi", "123"), ("deal", "456"), ("poi", "789")]


def test_comment_fields():
    items, meta = M.parse_comments(fx("meituan_comments.json"))
    assert meta["total"] == 4 and len(items) == 4
    a, b, c, d = [M.review_fields(x) for x in items]
    assert a["review_id"] == "801" and a["publish_time"].startswith("2025-12-13") and a["rating_raw"] == 50 and a["rating_5"] == 5.0
    assert a["reply_text"] == "合成样例：感谢您的认可" and a["likes"] == 3 and a["has_media"] and a["rating_scale"] == "5star"
    assert b["reply_text"] == "" and b["rating_5"] == 3.0 and b["raw"]["deal_id"] == "55501"
    assert c["native_link_id"] == "dp:123456789" and a["native_link_id"] == ""
    # 隐私：昵称、用户ID 不进记录
    dump = json.dumps(a, ensure_ascii=False)
    assert "合成用户801" not in dump and "7801" not in dump and len(a["author_hash"]) == 12


def test_comment_errors():
    with pytest.raises(LayoutChanged):
        M.parse_comments({"data": {"items": []}})
    with pytest.raises(LayoutChanged):
        M.review_fields({"star": 50})
    with pytest.raises(LayoutChanged, match="字体混淆"):
        M.review_fields({"reviewId": 1, "comment": "很好"})


def test_config_login_block():
    p = load_yaml("platforms.yaml")["platforms"]["meituan"]
    lg = p["login"]
    assert p["mobile"] is True and "token" in lg["cookies_any"] and "qr" not in lg     # 美团网页登录没有扫码方式
    assert lg["sms"]["phone_selector"] == "#phoneNumInput" and lg["sms"]["send_click"] == "#sendCodeBtn"
    d = load_yaml("targets.yaml")["meituan"]["discover"]
    assert "{kw}" in d["search_url"] and "{id}" in d["review_urls"]["poi"]


URL = "https://i.meituan.com/poi/66601/feedbacks"
API = "https://i.meituan.com/api/poi/comments?id=66601&offset=0"


def script():
    newer = fx("meituan_comments.json")
    default = {"data": {"comments": [newer["data"]["comments"][3]], "total": 4}}
    return {("goto", "/poi/66601/feedbacks"): [FakeResp("https://s0.meituan.net/mxx/yoda/yoda.seed.js", "x", rt="script"), FakeResp(API, default)],
            "click:最新": [FakeResp(API + "&sortType=1", newer)]}


def test_fetch_reviews_flow(store, monkeypatch):
    fake_nav(monkeypatch, M)
    c = crawler(store)
    t = c.target("poi", "66601", "世纪游轮（合成门店）", poi_category="游船")
    revs = list(c.fetch_reviews(None, FakePage(script()), t, "2025-12-01"))
    assert [r.review_id for r in revs] == ["801", "802"]          # 803/804 早于 since，按“最新”排序后停止
    assert revs[0].source_channel == "meituan" and revs[0].platform == "美团" and revs[0].brand == "世纪"
    assert revs[0].raw["poi_kind"] == "cruise" and revs[0].raw["sorted_newest"] is True


def test_fetch_reviews_stops_on_verify_and_login(store, monkeypatch):
    fake_nav(monkeypatch, M)
    t = crawler(store).target("poi", "66601", "世纪游轮（合成门店）")
    s = script()
    s[("goto", "/poi/66601/feedbacks")] = [FakeResp("https://verify.meituan.com/v2/app/general_page?action=spiderindefence", "<html/>", rt="document")]
    with pytest.raises(Blocked):
        list(crawler(store).fetch_reviews(None, FakePage(s), t, "2000-01-01"))
    page = FakePage(script(), redirect={"feedbacks": "https://passport.meituan.com/useraccount/ilogin?backurl=x"})
    with pytest.raises(AuthExpired):
        list(crawler(store).fetch_reviews(None, page, t, "2000-01-01"))
    s = script()
    s[("goto", "/poi/66601/feedbacks")] = [FakeResp(API, {"code": 0, "data": {"unexpected": []}})]
    s.pop("click:最新")
    with pytest.raises(LayoutChanged):
        list(crawler(store).fetch_reviews(None, FakePage(s), t, "2000-01-01"))


def test_discover_seed_and_search(store, monkeypatch):
    fake_nav(monkeypatch, M)
    c = crawler(store)
    c.targets_cfg = {"seeds": [{"object_type": "poi", "object_id": "1", "title": "宜昌茅坪港（合成）", "poi_category": "港口/码头"}],
                     "discover": {"keywords": ["世纪游轮"], "scrolls": 0}}
    page = FakePage({("goto", "i.meituan.com/s/"): [FakeResp("https://i.meituan.com/s/api/search?q=x", fx("meituan_search.json"))]})
    page.links = [{"href": "https://i.meituan.com/poi/888", "text": "麻辣烫(合成)"}]
    ts = {t.key: t for t in c.discover(None, page)}
    assert set(ts) == {"美团:poi:1", "美团:poi:66601", "美团:poi:66602", "美团:deal:77701"}       # 无关门店被过滤
    assert ts["美团:poi:1"].extra["poi_kind"] == "pier" and ts["美团:deal:77701"].shop_id == "66601"
    assert ts["美团:deal:77701"].brand == "世纪" and ts["美团:deal:77701"].ship == "世纪传奇号"
