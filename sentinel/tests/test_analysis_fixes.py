"""分析体系修复的回归测试（2026-12-15）。全部为合成数据，SQLite 写在临时目录，不发企业微信。
覆盖 monitor-review 第4节列出的问题：风险陈述漏报、预警失败不重试、事件暂缺被自动归档、已处理状态查错字段、
事件归并的“7天内N条”不是真实滚动窗口、“不推荐”双计、飞猪缺序号归到世纪、标志位评分混入星级均分。
"""
import os
import sqlite3
import sys
from unittest.mock import patch

import pandas as pd
import pytest

S = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, S)
import engine as E  # noqa: E402
import watch as W  # noqa: E402


# ---------------------------------------------------------------- 风险陈述与情感分开
@pytest.mark.parametrize("text,rating,want", [
    ("世纪游轮上我在浴室滑倒摔伤。", None, "安全隐患与人身伤害"),
    ("世纪游轮，服务好，但是母亲在甲板滑倒骨折。", 5, "游轮安全"),
    ("世纪游轮晚餐后全家上吐下泻，五星还是给吧。", 5, "食品安全"),
    ("世纪游轮停在宜昌不开，一船游客都在投诉，没人出来解释。", None, "群体性投诉"),
    ("我们几户人家准备联名投诉世纪游轮。", None, "群体性投诉"),
])
def test_risk_statement_not_missed(text, rating, want):
    s = E.sentiment(text, rating)
    c = E.classify(text, s, "内容" if rating is None else "商品评价", rating)
    assert c and c["category"] == "重大风险" and want in c["subtypes"].split("|")


@pytest.mark.parametrize("text", [
    "世纪游轮今天组织消防演练，模拟有人落水救援。",          # 演练
    "世纪游轮带老人出行，全程没有摔倒，服务很周到。",          # 否定
    "甲板下雨湿滑，大家小心别滑倒，世纪游轮整体不错。",        # 提醒/假设
    "世纪游轮船上有急救箱和医务室，带父母很放心。",            # 设备介绍
    "世纪游轮的食品安全很放心，餐厅很干净。",                  # 放心类表述
    "春节家庭游选世纪游轮更省心，一船人数有限，不挤不排队。",  # “一船人”不是群体投诉（12-16 实跑误报）
    "世纪游轮×故宫文创联名款周边上船啦，好看！",              # 联名款不是联名投诉
])
def test_risk_counterexamples(text):
    s = E.sentiment(text, 5)
    assert E.risk_signals(text) == []
    c = E.classify(text, s, "商品评价", 5)
    assert not c or c["category"] != "重大风险"


def test_same_name_sea_cruise_not_century():
    b, _, implicit = E.detect_brands("梦想号邮轮日韩航线，有游客在甲板摔伤")
    assert "世纪" not in b and not implicit


# ---------------------------------------------------------------- 事件归并：真实滚动窗口、重复不计数、平台数
def _items(rows):
    base = dict(risk_item=3, category="产品体验", primary_brand="世纪", subtype="餐饮品质", ships="世纪绿洲号", platform="携程",
                sentiment="负面", risk_reasons_item="负面内容", engagement=0, dept="船上服务", problem_type="产品", route="", url="", title="",
                source_type="商品评价", likes=0, comments=0, shares=0, collects=0, views=0, rating=2, account_type="已购用户",
                ai_verification="待核实", verification_note="", native_link_id="")
    return pd.DataFrame([{**base, "item_id": f"i{i}", "text": f"第{i}条：晚餐菜品重复{i * 7}次，味道一般，编号{i}", **r} for i, r in enumerate(rows)])


def test_rolling_window_not_chain():
    it, ev = E.merge_events(_items([dict(date="2026-12-01"), dict(date="2026-12-07"), dict(date="2026-12-13")]), "2026-12-13")
    assert len(ev) == 1 and ev.risk_level.iloc[0] == 3 and ev.max_in_window.iloc[0] == 2
    it, ev = E.merge_events(_items([dict(date="2026-12-08"), dict(date="2026-12-10"), dict(date="2026-12-13")]), "2026-12-13")
    assert ev.risk_level.iloc[0] == 2 and "最多3条" in ev.risk_reasons.iloc[0]


def test_duplicates_not_counted():
    rows = _items([dict(date="2026-12-10"), dict(date="2026-12-11"), dict(date="2026-12-12")])
    rows.loc[2, "text"] = rows.loc[1, "text"]          # 第3条是第2条的转载（完全相同）
    _, ev = E.merge_events(rows, "2026-12-13")
    assert ev.n_independent.iloc[0] == 2 and ev.risk_level.iloc[0] == 3


def test_native_link_dual_display_counts_once():
    rows = _items([dict(date="2026-12-10", platform="美团", native_link_id="X1"), dict(date="2026-12-10", platform="大众点评", native_link_id="X1"),
                   dict(date="2026-12-11", platform="携程")])
    rows.loc[1, "text"] = "点评端展示的同一条评价，平台改写了标点"
    it, ev = E.merge_events(rows, "2026-12-13")
    assert it.loc[it.item_id == "i1", "dup_of"].iloc[0] == "i0"
    assert ev.n_independent.iloc[0] == 2 and ev.risk_level.iloc[0] == 3     # 2条独立，不到二级，也不算3个平台


def test_platform_rule_uses_calendar_days():
    near = _items([dict(date="2026-12-10", platform="携程"), dict(date="2026-12-11", platform="小红书"), dict(date="2026-12-12", platform="抖音")])
    far = _items([dict(date="2026-12-08", platform="携程"), dict(date="2026-12-10", platform="小红书"), dict(date="2026-12-12", platform="抖音")])
    for df in (near, far):
        df["risk_item"] = 3
    _, ev = E.merge_events(near, "2026-12-13"); assert ev.risk_level.iloc[0] == 1 and "3个自然日内" in ev.risk_reasons.iloc[0]
    _, ev = E.merge_events(far, "2026-12-13"); assert "个平台出现" not in ev.risk_reasons.iloc[0]


# ---------------------------------------------------------------- 预警送达、工单对账、已处理状态
@pytest.fixture
def db(tmp_path, monkeypatch):
    import workflow as WF
    p = str(tmp_path / "sentinel.db")
    monkeypatch.setattr(WF, "DB", p); monkeypatch.setattr(E, "DB", p)
    monkeypatch.setattr(WF, "OUTBOX", str(tmp_path)); monkeypatch.setattr(WF, "wecom_cfg", lambda: {"webhook_url": "x"})
    items, events = E.merge_events(_items([dict(date="2026-12-11"), dict(date="2026-12-12"), dict(date="2026-12-13")]), "2026-12-13")
    c = sqlite3.connect(p); items.to_sql("items", c, index=False); events.to_sql("events", c, index=False); c.close()
    return WF, p, items, events


def test_failed_alert_is_retried_then_escalated(db):
    WF, p, items, events = db
    assert events.risk_level.iloc[0] == 2
    with patch.object(WF, "send_wecom", return_value=("failed", "errcode 45009")) as send:
        WF.sync("2026-12-13"); WF.sync("2026-12-13")
        assert send.call_count == 2                     # 第二次 sync 重试，而不是当成已预警
        WF.sync("2026-12-13")                           # 第3次之后进入退避等待
    c = sqlite3.connect(p)
    att, st = c.execute("select attempts, send_status from alerts").fetchone()
    assert st == "failed" and att == 2
    c.execute("update alerts set next_retry_at='', attempts=3"); c.commit()
    with patch.object(WF, "send_wecom", return_value=("failed", "x")):
        WF.sync("2026-12-13")
    assert c.execute("select escalated from alerts").fetchone()[0] == 1
    assert any(f.startswith("ESCALATE_") for f in os.listdir(os.path.dirname(p)))
    with patch.object(WF, "send_wecom", return_value=("sent", "ok")) as send:
        WF.sync("2026-12-13")
        assert send.call_count == 0                    # 已到上限且已升级：不再重复发送


def test_delivered_alert_not_resent(db):
    WF, p, *_ = db
    with patch.object(WF, "send_wecom", return_value=("sent", "ok")) as send:
        WF.sync("2026-12-13"); WF.sync("2026-12-13")
        assert send.call_count == 1


def test_missing_event_not_auto_archived_and_relinked(db):
    WF, p, items, events = db
    with patch.object(WF, "send_wecom", return_value=("sent", "ok")):
        WF.sync("2026-12-13")
        c = sqlite3.connect(p)
        c.execute("update cases set progress='处理中'"); c.commit()
        events.iloc[:0].to_sql("events", c, if_exists="replace", index=False)
        WF.sync("2026-12-13")
        prog, ms = c.execute("select progress, missing_since from cases").fetchone()
        assert prog == "处理中" and ms                    # 没有被自动归档，只标待核对
        ev2 = events.copy(); ev2["event_id"] = "Enewid000001"
        ev2.to_sql("events", c, if_exists="replace", index=False)
        WF.sync("2026-12-13")
        eid, ms, n = c.execute("select event_id, missing_since, (select count(*) from cases) from cases").fetchone()
        assert eid == "Enewid000001" and not ms and n == 1   # 同一批原文换了事件编号：接回原工单


def test_archived_case_marks_items_processed(db):
    WF, p, items, events = db
    with patch.object(WF, "send_wecom", return_value=("sent", "ok")):
        WF.sync("2026-12-13")
    c = sqlite3.connect(p); c.execute("update cases set progress='已归档', result='已回访处理'"); c.commit()
    st = E.info_status(items.copy(), "2026-12-13").info_status.tolist()
    assert st == ["已处理"] * 3


# ---------------------------------------------------------------- 品牌力、飞猪映射、评分口径、专项盯防
def test_brandpower_negation():
    import analytics as A
    assert A.rec_stance("不推荐") == "反对"
    assert A.rec_stance("强烈推荐，值得") == "推荐"
    assert A.rec_stance("不太推荐，但风景值得一看") == "混合"
    d = pd.DataFrame([dict(d=pd.Timestamp("2026-12-01"), brands="世纪", text="不推荐", source_type="内容", engagement=0, account_type="普通用户", sentiment="负面")])
    with patch.object(A, "attach_search_index", lambda df, per: df):
        r = A.brandpower(d, {})["月"].iloc[0]
    assert r["反对条数"] == 1 and r["推荐条数"] == 0 and r["推荐倾向"] is None and "样本不足" in r["推荐倾向说明"]


def test_fliggy_brand_no_seq_guess(monkeypatch):
    monkeypatch.setattr(E, "_TARGETS", [{"object_id": "778", "brand": "黄金", "valid_from": "2026-01-01"}])
    assert E.fliggy_brand("", "长江三峡游轮4天3晚", []) == ("", "未核验")
    assert E.fliggy_brand("778", "长江三峡游轮", [], "2026-12-01") == ("黄金", "已核验")
    assert E.fliggy_brand("1", "美维凯珍号 宜昌—重庆", [])[0] == "美维"


def test_rating_scale_kept_out_of_star_average():
    assert E.rating_fields(dict(platform="同程", rating=5.0)) == (5.0, None, "tc_flag_mapped")
    assert E.rating_fields(dict(platform="同程", rating=None, rating_scale="tc_flag", rating_raw="3")) == (1.0, None, "tc_flag")
    assert E.rating_fields(dict(platform="携程", rating=4.5)) == (4.5, 4.5, "5star")


def test_case_watch_match():
    """个案盯防机制（配置里现在没有个案，2026-12-16 业主要求移除；这里用合成规则测机制）。"""
    w = dict(id="TEST", ship_terms=["世纪示例", "示例号"], brand_terms=["世纪游轮"], injury_terms=["摔伤", "受伤", "骨折"],
             claim_terms=["赔偿", "索赔"], legal_terms=["法院", "立案", "起诉"], l1_terms=["骨折", "法院", "立案"], baseline_level=2, owner="测试")
    m = W.match("世纪示例号上摔伤了，正在和公司谈赔偿", w, E.neutralize)
    assert m and m["level"] == 2 and "船名:世纪示例" in m["basis"] and "伤害:摔伤" in m["basis"]
    assert W.match("世纪示例号骨折索赔，已经去法院立案", w, E.neutralize)["level"] == 1
    assert W.match("世纪示例号很好，没有受伤的风险", w, E.neutralize) is None
    assert W.match("世纪游轮服务很好，推荐", w, E.neutralize) is None


def test_search_index_join(tmp_path, monkeypatch):
    """搜索指数：代表词、接口优先于网页、第三方分列、设备合计口径、不相加、缺数留空。"""
    import analytics as A
    db = tmp_path / "c.db"
    c = sqlite3.connect(db)
    c.execute("create table index_daily(date text, provider text, platform text, metric text, keyword text, brand text, region text, device text,"
              " value real, status text, method_version text, collected_at text)")
    rows = [("2026-12-01", "baidu_api", "百度", "search_index", "世纪游轮", "世纪", "全国", "all", 100, "ok"),
            ("2026-12-01", "baidu_web", "百度", "search_index", "世纪游轮", "世纪", "全国", "all", 90, "ok"),
            ("2026-12-02", "baidu_web", "百度", "search_index", "世纪游轮", "世纪", "全国", "all", 120, "ok"),
            ("2026-12-02", "baidu_web", "百度", "search_index", "世纪游轮", "世纪", "全国", "pc", 999, "ok"),
            ("2026-12-02", "baidu_web", "百度", "search_index", "世纪邮轮", "世纪", "全国", "all", 50, "ok"),
            ("2026-12-01", "tikhub", "抖音", "multi_keyword_hot_trend", "世纪游轮", "世纪", "全国", "all", 7, "ok"),
            ("2026-12-01", "baidu_web", "百度", "search_index", "美维游轮", "美维", "全国", "all", None, "not_indexed")]
    c.executemany("insert into index_daily values(?,?,?,?,?,?,?,?,?,?,'v1','')", rows); c.commit(); c.close()
    monkeypatch.setattr(A, "COLLECT_DB", str(db))
    monkeypatch.setattr(A, "primary_keywords", lambda: {"世纪": "世纪游轮", "美维": "美维游轮"})
    df = A.attach_search_index(pd.DataFrame([dict(品牌="世纪", 周期="2026-12"), dict(品牌="美维", 周期="2026-12")]), "月")
    assert df.loc[0, "搜索指数"] == 110.0 and df.loc[0, "百度·search_index日均·有效天数"] == 2     # (100 接口 + 120 网页)/2；pc 与 世纪邮轮 不混入
    assert df.loc[0, "抖音·multi_keyword_hot_trend日均（第三方）"] == 7.0
    assert pd.isna(df.loc[1, "搜索指数"])                                                     # 未收录：留空，不是 0


def test_hotlist_hit_alert_once(db, tmp_path, monkeypatch):
    """世纪上热榜：推送一次；同一词同一天不重复；竞品上榜不推送。"""
    import datetime as _dt
    WF, p, *_ = db
    cdb = tmp_path / "collect.db"
    c = sqlite3.connect(cdb)
    c.execute("create table hotlist_snapshots(ts text, platform text, board text, rank int, word text, hot_value real, url text, matched_brand text, matched_term text)")
    now = _dt.datetime.now().isoformat(timespec="seconds")
    c.executemany("insert into hotlist_snapshots values(?,?,?,?,?,?,?,?,?)", [
        (now, "微博", "热搜", 12, "世纪游轮游客落水获救", 100000, "", "世纪", "世纪游轮"),
        (now, "抖音", "热搜", 30, "长江黄金游轮春节特价", 5000, "", "黄金", "长江黄金")])
    c.commit(); c.close()
    monkeypatch.setenv("CRUISE_COLLECT_DB", str(cdb))
    with patch.object(WF, "send_wecom", return_value=("sent", "ok")) as send:
        WF.sync("2026-12-13"); WF.sync("2026-12-13")
    con = sqlite3.connect(p)
    rows = con.execute("select level, kind from alerts where kind='热榜命中'").fetchall()
    assert rows == [(1, "热榜命中")]          # 含“落水”按一级；只推一次；竞品不推


@pytest.mark.parametrize("text,want", [
    ("27年重庆上海线，船票一万多值不值？这艘游轮就是世纪传奇号，凭什么他这么贵？一两万的船票到底值不值", "中性"),   # 12-16 实跑误判负面
    ("世纪游轮值不值得坐？看完这篇就懂了", "中性"),
    ("世纪游轮真不值这个价，后悔了", "负面"),
])
def test_worth_it_question_not_negative(text, want):
    assert E.sentiment(text) == want


def test_bare_ship_needs_yangtze_context():
    """裸船名只在长江语境下推断为世纪（2026-12-17：海上邮轮“梦想号”停航被算成世纪梦想号）。"""
    import engine as E
    f, _, imp = E.detect_brands("12.15梦想号取消！！开开心心买了尾单，意外险买了，流量卡到了，日元韩元换了，邮轮取消")
    assert "世纪" not in f
    f, _, imp = E.detect_brands("1215梦想号停航（天气原因） 成真邮轮实惨，前有理想号反复改线，船上的乘客下不来")
    assert "世纪" not in f
    f, _, imp = E.detect_brands("坐梦想号游轮游三峡，阳台房太舒服了")
    assert "世纪" in f and imp
