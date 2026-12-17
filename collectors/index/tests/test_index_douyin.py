"""抖音：TikHub 请求格式/预算上限/指标命名/未收录；抖音指数网页响应（明文解析、密文停止、登录失效）；方式选择。"""
import json

import pytest

import douyin_index as D
from common import AuthExpired
from idx_common import Keyword
from idx_testlib import FakeHttp, Resp, fixture

F = fixture("douyin.json")
KWS = [Keyword("世纪游轮", "世纪"), Keyword("世纪绿洲", "世纪"), Keyword("三峡游轮", "行业")]


def test_walk_series_finds_keyword_series():
    found = list(D.walk_series(F["tikhub_hot_trend"]["data"]))
    keys = {(k, f) for k, f, _ in found}
    assert ("世纪游轮", "hot_list") in keys and ("世纪游轮", "search_hot_list") in keys and ("世纪绿洲", "hot_list") in keys
    s = dict(((k, f), p) for k, f, p in found)
    assert s[("世纪游轮", "hot_list")] == [("2026-12-12", 8123.0), ("2026-12-13", 9001.0), ("2026-12-14", None)]
    assert s[("世纪绿洲", "hot_list")] == []


def test_tikhub_request_and_metric_labels(idx):
    http = FakeHttp({"fetch_multi_keyword_hot_trend": F["tikhub_hot_trend"]})
    r = D.crawl_tikhub(idx, KWS, "2026-12-12", "2026-12-14", "TOKEN", budget_usd=0.05, http=http, sleep=lambda s: None)
    c = http.calls[0]
    assert c["url"] == "https://api.tikhub.io/api/v1/douyin/index/fetch_multi_keyword_hot_trend"
    assert c["params"] == {"keyword_list": "世纪游轮,世纪绿洲,三峡游轮", "start_date": "20261212", "end_date": "20261214", "app_name": "aweme", "region": ""}
    assert c["headers"]["Authorization"] == "Bearer TOKEN"
    assert r["status"] == "ok_new" and r["done"] == 3
    rows = idx.c.execute("select metric, keyword, date, value, status, provider, platform, method_version from index_daily").fetchall()
    metrics = {x["metric"] for x in rows}
    assert metrics == {"multi_keyword_hot_trend.hot_list", "multi_keyword_hot_trend.search_hot_list", "multi_keyword_hot_trend"}
    assert {x["provider"] for x in rows} == {"tikhub"} and {x["platform"] for x in rows} == {"抖音"}
    assert all("第三方" in x["method_version"] for x in rows)
    ni = [x for x in rows if x["keyword"] == "世纪绿洲"]
    assert ni and all(x["status"] == "not_indexed" and x["value"] is None for x in ni)
    zero = [x for x in rows if x["keyword"] == "世纪游轮" and x["metric"].endswith("search_hot_list") and x["date"] == "2026-12-13"][0]
    assert zero["value"] == 0.0 and zero["status"] == "ok"
    run = idx.c.execute("select platform, detail from runs").fetchone()
    det = json.loads(run["detail"])
    assert run["platform"] == "抖音指数" and det["calls"] == 1 and det["spent_usd"] == pytest.approx(0.003)
    assert "不是抖音官方指数" in det["label"]


def test_tikhub_budget_cap(idx):
    many = [Keyword(f"测试词{i}", "行业") for i in range(12)]            # 3 批
    http = FakeHttp({"fetch_multi_keyword_hot_trend": {"code": 200, "data": {"hot_list": []}}})
    r = D.crawl_tikhub(idx, many, "2026-12-12", "2026-12-14", "TOKEN", budget_usd=0.0061, batch=5, http=http, sleep=lambda s: None)
    assert http.count("fetch_multi_keyword_hot_trend") == 2              # 0.003×2 ≤ 0.0061 < 0.003×3
    assert r["status"] == "partial"
    left = idx.c.execute("select count(*) from run_objects where status='partial'").fetchone()[0]
    assert left == 2
    assert D.tikhub_estimate(10) == dict(calls=2, price_per_call_usd=0.003, est_cost_usd=0.006)


def test_tikhub_auth_error(idx):
    http = FakeHttp({"fetch_multi_keyword_hot_trend": Resp({"detail": "bad token"}, 401)})
    r = D.crawl_tikhub(idx, KWS[:1], "2026-12-12", "2026-12-14", "BAD", http=http, sleep=lambda s: None)
    assert r["status"] == "auth_expired"


def test_juliang_plain_response_parsed():
    j = F["juliang_plain"]
    D.web_status(j, "x")
    D.check_encrypted(j, "x")
    found = list(D.walk_series(j["data"]))
    rows, empty = D.rows_from_series(found, [Keyword("世纪游轮", "世纪")], "juliang_web", D.web_metric, D.WEB_VERSION, "2026-12-01", "2026-12-14")
    assert {r.metric for r in rows} == {"douyin_composite", "douyin_search"} and not empty
    assert {r.provider for r in rows} == {"juliang_web"}


def test_juliang_encrypted_response_stops():
    with pytest.raises(D.EncryptedResponse) as e:
        D.check_encrypted(F["juliang_encrypted"], "get_multi_keyword_hot_trend")
    assert e.value.status == "parser_broken"


def test_juliang_login_status():
    with pytest.raises(AuthExpired):
        D.web_status({"status": 1, "msg": "用户未登录"}, "x")
    assert D.JuliangHooks().is_logged_in(None, None) is None
    assert F["creator_user_info_logged_out"]["status_code"] == 8          # 实测未登录返回


def test_pick_method(tmp_path, monkeypatch):
    import run_index as R
    cfg = tmp_path / "index.local.json"
    monkeypatch.setenv("CRUISE_INDEX_CONFIG", str(cfg))
    monkeypatch.setenv("CRUISE_API_CONFIG", str(tmp_path / "none.json"))
    monkeypatch.delenv("TIKHUB_API_TOKEN", raising=False)
    monkeypatch.delenv("BAIDU_INDEX_USERNAME", raising=False)
    monkeypatch.delenv("BAIDU_INDEX_ACCESS_TOKEN", raising=False)
    assert R.pick_method("baidu", "auto") == "web" and R.pick_method("douyin", "auto") == "web"
    cfg.write_text(json.dumps({"baidu_api": {"userName": "u", "accessToken": "t"}, "tikhub": {"token": "x"}}), encoding="utf-8")
    assert R.pick_method("baidu", "auto") == "api" and R.pick_method("douyin", "auto") == "api"
    cfg.write_text(json.dumps({"tikhub": {"token": "x"}, "douyin_method": "web"}), encoding="utf-8")
    assert R.pick_method("douyin", "auto") == "web"
    assert R.pick_method("baidu", "web") == "web"


def test_cli_not_configured_writes_ledger(idx, monkeypatch, capsys):
    import run_index as R
    import index_store
    monkeypatch.setattr(R, "IndexStore", lambda: index_store.IndexStore(idx.path))
    R.main(["crawl", "--provider", "douyin", "--method", "api", "--days", "3"])
    st = idx.c.execute("select platform, status, error from runs").fetchone()
    assert st["platform"] == "抖音指数" and st["status"] == "not_configured"
    assert "导出" in capsys.readouterr().out


def test_tikhub_absent_keyword_is_not_indexed_when_format_ok(idx):
    """实测返回：只列有数据的词，其余词直接不出现（StatusCode 0）。这些词记未收录，台账不再是 partial；结构不对时仍记解析失败。"""
    one = {"keyword": "世纪游轮", "hot_list": [{"datetime": "20261212", "index": "120"}], "search_hot_list": [{"datetime": "20261212", "index": "300"}]}
    ok = {"code": 200, "data": {"hot_list": [one], "BaseResp": {"StatusMessage": "", "StatusCode": 0}}}
    http = FakeHttp({"fetch_multi_keyword_hot_trend": ok})
    r = D.crawl_tikhub(idx, [Keyword("世纪游轮", "世纪"), Keyword("美维游轮", "美维")], "2026-12-12", "2026-12-12", "TOKEN", http=http, sleep=lambda s: None)
    assert r["status"] == "ok_new" and not r.get("error")
    st = idx.c.execute("select status from index_daily where keyword='美维游轮'").fetchall()
    assert st and all(x["status"] == "not_indexed" for x in st)
    bad = {"code": 200, "data": {"something_else": []}}
    http = FakeHttp({"fetch_multi_keyword_hot_trend": bad})
    r = D.crawl_tikhub(idx, [Keyword("长江黄金游轮", "黄金")], "2026-12-13", "2026-12-13", "TOKEN", http=http, sleep=lambda s: None)
    assert "响应里没有该关键词" in (r.get("error") or "")
