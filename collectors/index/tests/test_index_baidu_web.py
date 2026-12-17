"""百度指数网页：ptbk 还原、搜索/资讯指数解析、未收录、登录失效/异常访问判定。"""
import pytest

import baidu_index as B
from common import AuthExpired, Blocked, LayoutChanged
from idx_common import Keyword
from idx_testlib import fixture

F = fixture("baidu_web.json")


def test_ptbk_decrypt_roundtrip():
    assert B.decrypt_ptbk(F["ptbk_key"], F["search"]["data"]["userIndexes"][0]["all"]["data"]) == F["plain"]["all"]
    assert B.decrypt_ptbk("abc123", "cab") == "312"
    with pytest.raises(LayoutChanged):
        B.decrypt_ptbk("abc", "a")                 # 长度为奇数
    with pytest.raises(LayoutChanged):
        B.decrypt_ptbk("abc123", "z")              # 表里没有的字符


def test_series_values_blank_is_missing_not_zero():
    assert B.series_values("12,0,,35") == [12.0, 0.0, None, 35.0]
    assert B.series_values("") == []


def test_parse_search_index_from_captured_page_responses():
    items = F["captured"]
    pk = B.ptbk_map([i for i in items if "Interface/ptbk" in i["url"]])
    assert set(pk) == {"3f9a1c0e-search", "77b2e5d1-feed"}
    s = B.parse_search_index(items[1]["json"], pk)
    assert set(s) == {("世纪游轮", "all"), ("世纪游轮", "pc"), ("世纪游轮", "wise")}
    assert s[("世纪游轮", "all")] == [("2026-12-10", 1203.0), ("2026-12-11", 1188.0), ("2026-12-12", None), ("2026-12-13", 0.0), ("2026-12-14", 1410.0)]
    f = B.parse_feed_index(items[3]["json"], pk)
    assert f[("世纪游轮", "all")][3] == ("2026-12-13", None) and f[("世纪游轮", "all")][0][1] == 52000.0
    rows = B.rows_from_web(Keyword("世纪游轮", "世纪"), s, f, set())
    assert len(rows) == 20
    by = {(r.metric, r.device, r.date): r for r in rows}
    assert by[("search_index", "wise", "2026-12-14")].value == 1088.0
    assert by[("search_index", "all", "2026-12-12")].status == "missing" and by[("search_index", "all", "2026-12-12")].value is None
    assert by[("search_index", "pc", "2026-12-13")].value == 0.0 and by[("search_index", "pc", "2026-12-13")].status == "ok"
    assert {r.provider for r in rows} == {"baidu_web"} and {r.platform for r in rows} == {"百度"}


def test_missing_ptbk_and_week_granularity():
    with pytest.raises(LayoutChanged):
        B.parse_search_index(F["search"], {})
    j = {"status": 0, "data": {"uniqid": "u", "userIndexes": [dict(F["search"]["data"]["userIndexes"][0], type="week")]}}
    with pytest.raises(LayoutChanged):
        B.parse_search_index(j, {"u": F["ptbk_key"]})


def test_not_indexed_from_check_words():
    assert B.parse_not_exists(F["check_words_not_exist"]) == {"世纪绿洲"}
    assert B.parse_not_exists({"status": 0, "data": {"result": ["世纪绿洲", "x"]}}) == {"世纪绿洲", "x"}
    assert B.parse_not_exists(F["live_logged_out"]["checkWordsExists_logged_out"]) == set()
    assert B.rows_from_web(Keyword("世纪绿洲", "世纪"), {}, {}, {"世纪绿洲"}) == []


def test_status_codes_from_live_logged_out_responses():
    live = F["live_logged_out"]
    with pytest.raises(AuthExpired):
        B.api_status(live["ptbk_logged_out"], "ptbk")
    with pytest.raises(AuthExpired):
        B.api_status(live["checkWordsExists_logged_out"], "checkWordsExists")
    with pytest.raises(Blocked):
        B.api_status(live["searchapi_without_page_cipher"], "SearchApi/index")
    B.api_status(F["search"], "SearchApi/index")


def test_hooks_logged_out_cookie_fallback():
    h = B.BaiduHooks()
    assert h.is_logged_in(None, None) is None        # 扫码等待期间交给 BDUSS cookie 判断
