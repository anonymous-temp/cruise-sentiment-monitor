"""抖音指数扩展（关联词/人群画像/品牌库探测）：离线合成响应，字段名按 2026-12-15 实测。"""
import datetime as dt

import douyin_index_extras as X


def _resp(path, params):
    if path == X.REL:
        assert params["end_date"] == "20261213"                       # 结束日必须是周日
        return {"code": 200, "data": {"relation_word_list": [{"relation_word": "测试内容词", "relation_score": 0.05, "score_rank": "1",
                                                              "content_list": [{"title": "测试标题", "url": "https://x/1"}]}],
                                      "search_relation_word_list": [{"relation_word": "测试搜索词", "relation_score": 0.01, "score_rank": "2",
                                                                     "score_rate": "新", "query_list": ["测试搜索词 攻略"]}]}}
    if path == X.PORTRAIT:
        return {"code": 200, "data": {"data": [{"name_en": "age", "name_zh": "年龄", "label_list": [{"name_zh": "18-23", "value": 0.03, "tgi": 21.2}]},
                                               {"name_en": "province_city", "label_list": [{"name_zh": "测试市", "value": 0.1}]}]}}
    if path == X.BRAND:
        names = params["keyword_list"].split(",")
        return {"code": 200, "data": {"keyword_info": [{"keyword": n, "brand_info": [{"brand_name": n, "brand_id": "1", "category_name": "酒旅"}] if n == "世纪游轮" else [],
                                                        "brand_status": "1", "yuntu_status": "0"} for n in names]}}
    raise AssertionError(path)


def test_last_full_week():
    assert X.last_full_week(dt.date(2026, 12, 15)) == ("2026-12-07", "2026-12-13")
    assert X.last_full_week(dt.date(2026, 12, 13)) == ("2026-11-30", "2026-12-06")     # 周日当天取上一周
    assert X.last_full_week(dt.date(2026, 12, 14)) == ("2026-12-07", "2026-12-13")


def test_run_extras_store_and_ledger(idx):
    calls = []

    def call(path, params):
        calls.append(path)
        return _resp(path, params)
    r = X.run_extras(idx, call, ["三峡游轮"], {"世纪游轮": "世纪", "美维游轮": "美维"}, today=dt.date(2026, 12, 15), log=lambda m: None)
    assert r["status"] == "ok_new" and r["relation"] == 2 and r["portrait"] == 1        # province_city 明细不入库
    assert {b["keyword"]: b["in_library"] for b in r["brands"]} == {"世纪游轮": True, "美维游轮": False}
    words = X.load_relation_words(idx.c, "三峡游轮", kind="search")
    assert words[0]["word"] == "测试搜索词" and words[0]["is_new"] == 1 and words[0]["week_end"] == "2026-12-13"
    # 幂等：重跑不重复
    X.run_extras(idx, call, ["三峡游轮"], {"世纪游轮": "世纪"}, today=dt.date(2026, 12, 15), log=lambda m: None)
    assert idx.c.execute("select count(*) from douyin_relation_words").fetchone()[0] == 2
    assert idx.c.execute("select count(*) from douyin_brand_probe").fetchone()[0] == 2


def test_run_extras_budget_stop(idx):
    class Budget(Exception):
        pass

    def call(path, params):
        raise Budget("cap")
    r = X.run_extras(idx, call, ["三峡游轮"], {}, today=dt.date(2026, 12, 15), log=lambda m: None, budget_error=Budget)
    assert r["status"] == "partial"
