"""小红书蒲公英兜底与每日信号指标（signals）的解析、容错与集成测试。"""
import csv
import importlib.util
import json
import os
import sqlite3

import th_collect
import th_common as C
import th_platforms as PL
from th_testlib import (
    FakeHTTP,
    default_routes,
    douyin_item_sug_fixture,
    load_pgy_fixture,
    pgy_content_square_fixture,
    pgy_note_detail_fixture,
)


def _csv(path):
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


# ================================================================ 解析与容错
def test_pgy_parsers_with_anonymized_fixtures():
    sq = load_pgy_fixture("pgy_content_square.json")
    raw_list = sq["data"]["data"]["noteList"]
    posts = [PL.pgy_note_from_square(x) for x in raw_list]
    assert len(posts) == 4 and all(p["platform"] == "xhs" for p in posts)
    p0 = posts[0]
    assert p0["native_id"] == "6b0000000000000000010001"
    assert p0["url"] == "https://www.xiaohongshu.com/explore/6b0000000000000000010001"
    assert p0["likes"] == 1338 and p0["comments"] == 157 and p0["collects"] == 1189 and p0["views"] == 19883
    assert p0["author_name"] == "" and len(p0["author_hash"]) == 12
    assert p0["extra"]["xsec_token"] == "FAKE_XSEC_TOKEN_1" and p0["extra"]["fallback"] == "pgy"

    det = PL.parse_pgy_note_detail(load_pgy_fixture("pgy_note_detail.json"))
    assert det["native_id"] == "6b0000000000000000010001"
    assert "世纪远航号" in det["text"] and det["title"].startswith("合成笔记1")
    assert det["publish_time"].startswith("2026-12-16") and det["shares"] == 295

    cms = PL.parse_pgy_note_comments(load_pgy_fixture("pgy_note_comments.json"), det)
    assert len(cms) == 3
    assert cms[0]["native_id"] == "900000000000000001" and cms[0]["parent_item_id"] == det["item_id"]
    assert cms[0]["likes"] == 12 and cms[0]["comments"] == 2 and cms[0]["author_name"] == "" and len(cms[0]["author_hash"]) == 12
    assert "合成评论1" in cms[0]["text"]


def test_signals_parsers_with_fixtures_and_douyin_variants():
    stat_rows = PL.parse_pgy_keyword_stat(load_pgy_fixture("pgy_keyword_stat.json"), "世纪游轮", "世纪", date="2026-12-17")
    stat_map = {r["metric"]: r["value"] for r in stat_rows}
    assert stat_map["小红书搜索指数30日环比"] == -53.9
    assert stat_map["小红书笔记数30日环比"] == 6.4
    assert stat_map["小红书分享数"] == 70292.0 and stat_map["小红书关注数"] == 12443.0
    # 样本中 dateKey=null 且 searchScore="0"：避免用 0 覆盖真实日值
    assert "小红书搜索指数" not in stat_map

    daily_rows = PL.parse_pgy_keyword_daily(load_pgy_fixture("pgy_keyword_daily.json"), "世纪游轮", "世纪")
    assert len(daily_rows) == 7 * 6
    d16 = {r["metric"]: r["value"] for r in daily_rows if r["date"] == "2026-12-16"}
    assert d16["小红书搜索指数"] == 105.0 and d16["小红书笔记数"] == 676.0 and d16["小红书互动量"] == 1341.0

    xhs_sugs = PL.parse_xhs_search_suggest(load_pgy_fixture("xhs_search_suggest.json"))
    assert len(xhs_sugs) == 5 and xhs_sugs[0] == "世纪游轮宜昌到重庆"

    wb_topics = PL.parse_weibo_topic_search(load_pgy_fixture("weibo_topic_search.json"))
    assert len(wb_topics) == 4
    assert wb_topics[0]["topic"] == "世纪游轮" and wb_topics[0]["read_count"] == 51835000 and wb_topics[0]["discuss_count"] == 12000

    # 抖音联想词兼容多种响应格式
    assert PL.parse_douyin_item_sug(douyin_item_sug_fixture("世纪游轮")) == ["世纪游轮攻略", "世纪游轮价格", "世纪游轮船票预订"]
    assert PL.parse_douyin_item_sug({"data": {"sug_list": [{"content": "词A"}, {"word": "词B"}, {"content": "词A"}]}}) == ["词A", "词B"]
    assert PL.parse_douyin_item_sug({"data": {"data": {"word_list": ["词甲", "词乙"]}}}) == ["词甲", "词乙"]


def test_parsers_fault_tolerant_on_missing_or_malformed_fields():
    bad_inputs = [None, {}, {"data": None}, {"data": {"data": None}}, {"data": "oops"}, {"data": {"data": []}}, {"data": {"data": {}}}]
    dummy_post = dict(platform="xhs", native_id="6b0000000000000000010001", item_id="abc", title="t", text="x", url="u")
    for bad in bad_inputs:
        assert PL.pgy_note_from_square(bad) is None
        assert PL.parse_pgy_note_detail(bad) is None
        assert PL.parse_pgy_note_comments(bad, dummy_post) == []
        assert PL.parse_pgy_keyword_stat(bad, "世纪游轮") == []
        assert PL.parse_pgy_keyword_daily(bad, "世纪游轮") == []
        assert PL.parse_xhs_search_suggest(bad) == []
        assert PL.parse_douyin_item_sug(bad) == []
        assert PL.parse_weibo_topic_search(bad) == []

    # 半残缺嵌套结构不崩
    assert PL.pgy_note_from_square({"noteInfo": {"noteLink": "https://www.xiaohongshu.com/explore/6b0000000000000000099999", "title": "仅有标题"}})["native_id"] == "6b0000000000000000099999"
    assert PL.parse_pgy_note_comments({"data": {"data": [None, {}, {"comment": {"id": 1, "content": ""}}]}}, dummy_post) == []
    assert PL.parse_pgy_keyword_daily({"data": {"data": {"dailyData": [None, {}, {"dateKey": "bad", "searchScore": "x"}]}}}, "k") == []
    assert PL.parse_weibo_topic_search({"data": {"parsed_data": {"items": [None, {}, {"topic": {"name": "#话题A#"}, "read_count": "1.2万"}]}}})[0]["read_count"] == 12000


# ================================================================ 小红书蒲公英兜底
def test_xhs_all_400_falls_back_to_pgy_and_merges(make_runner, env, monkeypatch):
    routes = default_routes()
    routes[("GET", "/api/v1/xiaohongshu/app_v2/search_notes")] = (400, {"detail": {"message_zh": "请求失败，请重试"}})
    r, http, s = make_runner(routes=routes)

    res = r.run_tier("1", ["xhs"], force=True, limit_queries=4)
    xhs = res["platforms"]["xhs"]
    assert xhs["fallback"] == "pgy"
    assert xhs["status"] == "ok_new"
    # 4 条样本中第 4 条（周末宅家）无关被过滤，留 3 条有效笔记
    assert xhs["posts"] == 3 and xhs["fallback_posts"] == 3
    assert xhs["detail_fetched"] == 3
    # 只有笔记 1（本品牌）与笔记 2（风险词+游轮）拉评论；笔记 3（美维竞品无风险）不拉
    assert xhs["comment_posts"] == 2 and xhs["comments"] == 6

    sq_calls = [c for c in http.calls if c["path"] == "/api/v1/xiaohongshu/pgy/get_content_square"]
    assert len(sq_calls) >= 1
    assert all(len(c["body"]["search_word"].split(",")) <= 5 for c in sq_calls)
    assert http.paths().count("/api/v1/xiaohongshu/pgy/get_note_detail") == 3
    assert http.paths().count("/api/v1/xiaohongshu/pgy/get_note_comments") == 2

    # 入库 social_items 与导出 CSV 与现有结构一致，merge_ext 无需改动即可读入
    row1 = s.get("xhs", C.item_id("xhs", "6b0000000000000000010001"))
    assert row1 is not None and "世纪远航号" in row1["text"] and row1["publish_time"]
    csv_rows = _csv(env / "ext" / "tikhub_xhs.csv")
    assert len([x for x in csv_rows if x["source_type"] == "内容"]) == 3
    assert len([x for x in csv_rows if x["source_type"] == "评论区"]) == 6
    assert all(x["platform"] == "小红书" and x["platform_key"] == "xhs" for x in csv_rows)

    spec = importlib.util.spec_from_file_location("merge_ext_pgy", os.path.join(C.ROOT, "collectors", "ext", "merge_ext.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    monkeypatch.setattr(m, "EXT", str(env / "ext"))
    monkeypatch.setattr(m, "OUT", str(env / "ext_items.csv"))
    monkeypatch.setattr(m, "STATUS", str(env / "ext_merge_status.json"))
    m.main(strict=True)
    merged = _csv(env / "ext_items.csv")
    assert len(merged) == 9 and {x["platform"] for x in merged} == {"小红书"}

    # 台账 detail 记录 fallback="pgy"
    c = sqlite3.connect(str(env / "collect.db"))
    det = json.loads(c.execute("select detail from runs where platform='TikHub·小红书' order by started_at desc limit 1").fetchone()[0])
    c.close()
    assert det["fallback"] == "pgy" and det["fallback_posts"] == 3

    # 二次运行：老笔记不再重复调 get_note_detail，24 小时内不重复调 get_note_comments
    res2 = r.run_tier("1", ["xhs"], force=True, limit_queries=4)
    assert res2["platforms"]["xhs"]["fallback"] == "pgy"
    assert res2["platforms"]["xhs"]["detail_fetched"] == 0
    assert http.paths().count("/api/v1/xiaohongshu/pgy/get_note_detail") == 3
    assert http.paths().count("/api/v1/xiaohongshu/pgy/get_note_comments") == 2


def test_xhs_pgy_fallback_respects_toggle_pagination_and_budget(make_runner, env):
    routes = default_routes()
    routes[("GET", "/api/v1/xiaohongshu/app_v2/search_notes")] = (400, {"detail": {"message_zh": "失败"}})
    # 开关关闭时不触发兜底
    r, http, _ = make_runner(routes=routes)
    r.st = {**r.st, "xhs_pgy_fallback": {**(r.st.get("xhs_pgy_fallback") or {}), "enabled": False}}
    res = r.run_tier("1", ["xhs"], force=True, limit_queries=3)
    assert "fallback" not in res["platforms"]["xhs"]
    assert "/api/v1/xiaohongshu/pgy/get_content_square" not in http.paths()

    # 多页翻页受 max_pages=3 限制
    def multi_page(p, b):
        j = pgy_content_square_fixture()
        j["data"]["data"]["total"] = 100
        j["data"]["data"]["pageInfoDto"]["pageNum"] = b.get("page_num", 1)
        return j
    routes2 = dict(routes)
    routes2[("POST", "/api/v1/xiaohongshu/pgy/get_content_square")] = multi_page
    r2, http2, _ = make_runner(routes=routes2)
    r2.run_tier("1", ["xhs"], force=True, limit_queries=3)
    assert http2.paths().count("/api/v1/xiaohongshu/pgy/get_content_square") == 3


def test_xhs_pgy_fallback_respects_budget_cap(make_runner, env):
    routes = default_routes()
    routes[("GET", "/api/v1/xiaohongshu/app_v2/search_notes")] = (400, {"detail": {"message_zh": "失败"}})
    # 预算上限约束：仅够 1 次 square（0.02），后续 detail 触发 BudgetExhausted 干净停下
    r3, http3, _ = make_runner(run_cap=0.025, routes=routes)
    res3 = r3.run_tier("1", ["xhs"], force=True, limit_queries=3)
    assert res3["budget_stopped"] and res3["platforms"]["xhs"]["fallback"] == "pgy"
    assert res3["platforms"]["xhs"]["status"] == "partial"
    assert r3.client.spent <= 0.025 + 1e-9


# ================================================================ 每日信号指标（signals）
def test_signals_default_keywords_include_10_competitors():
    kws = th_collect.signals_keywords()
    names = [k for k, _ in kws]
    brands = {b for _, b in kws}
    assert {"世纪游轮", "三峡游轮", "长江游轮"} <= set(names)
    assert len(kws) == 13
    assert {"世纪", "行业", "美维", "黄金", "华夏", "楚天", "星际", "长航", "重轮", "长江探索", "长江行", "总统"} <= brands


def test_signals_writes_three_tables_and_rerun_idempotent(make_runner, env):
    r, http, s = make_runner()
    res1 = r.signals(keywords=["世纪游轮", "美维游轮"], date="2026-12-17")
    assert res1["status"] == "ok_new"
    assert res1["index_rows"] > 0 and res1["suggest_rows"] > 0 and res1["topic_rows"] > 0

    # 验证抖音联想词为 POST + query 参数 + {} body
    dy_calls = [c for c in http.calls if c["path"] == "/api/v1/douyin/index/fetch_item_sug"]
    assert len(dy_calls) == 2
    assert all(c["method"] == "POST" and c["params"].get("query") in ("世纪游轮", "美维游轮") and c["body"] == {} for c in dy_calls)

    c = sqlite3.connect(str(env / "collect.db"))
    n_idx_1 = c.execute("select count(*) from index_daily where provider='xhs_pgy'").fetchone()[0]
    n_sug_1 = c.execute("select count(*) from search_suggest").fetchone()[0]
    n_top_1 = c.execute("select count(*) from topic_stats").fetchone()[0]
    metrics = {row[0] for row in c.execute("select distinct metric from index_daily where provider='xhs_pgy'")}
    sug_plats = {row[0] for row in c.execute("select distinct platform from search_suggest")}
    top_row = c.execute("select platform, topic, read_count, discuss_count from topic_stats where topic='世纪游轮'").fetchone()

    assert n_idx_1 > 0 and {"小红书搜索指数", "小红书笔记数", "小红书搜索指数30日环比"} <= metrics
    assert n_sug_1 == (5 + 3) * 2 and sug_plats == {"xhs", "douyin"}
    assert n_top_1 == 4 and top_row == ("weibo", "世纪游轮", 51835000, 12000)

    # 同日重复运行：三张表行数完全不变（幂等无重复）
    res2 = r.signals(keywords=["世纪游轮", "美维游轮"], date="2026-12-17")
    assert res2["index_new"] == 0
    assert c.execute("select count(*) from index_daily where provider='xhs_pgy'").fetchone()[0] == n_idx_1
    assert c.execute("select count(*) from search_suggest").fetchone()[0] == n_sug_1
    assert c.execute("select count(*) from topic_stats").fetchone()[0] == n_top_1
    c.close()


def test_signals_budget_stop_and_cli_dry_run(make_runner, env, capsys):
    r, _, _ = make_runner(run_cap=0.03)
    res = r.signals(keywords=["世纪游轮", "美维游轮"], date="2026-12-17")
    assert res["budget_stopped"] and res["status"] == "partial"
    assert r.client.spent <= 0.03 + 1e-9

    import run_tikhub
    run_tikhub.main(["signals", "--keywords", "世纪游轮", "--dry-run"])
    out = capsys.readouterr().out
    assert "dry-run" in out and "世纪游轮" in out
