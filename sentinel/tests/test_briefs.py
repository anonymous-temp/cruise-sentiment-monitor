"""晨报 / 每日动态 / 周报 与企业微信推送（合成数据、临时库，不发网络请求）。"""
import json
import os
import sqlite3
import sys

import pandas as pd
import pytest

S = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, S)
import briefs as B  # noqa: E402
import push as P  # noqa: E402


def _row(i, date, brand, platform="抖音", sentiment="正面", category="", subtype="", risk=0, eng=10, source="内容", **kw):
    return dict(item_id=f"i{i}", platform=platform, source_type=source, brands=brand, primary_brand=brand, date=date, title=f"标题{i}",
                text=f"合成内容{i}", url=f"https://example.invalid/{i}", sentiment=sentiment, category=category, subtype=subtype,
                risk_level=risk, engagement=eng, ships=kw.pop("ships", ""), needs_review=kw.pop("needs_review", 0), promo=kw.pop("promo", 0),
                brand_event=0, rating_star=kw.pop("rating_star", None), dup_of="", **kw)


@pytest.fixture
def dbs(tmp_path, monkeypatch):
    s, c = tmp_path / "sentinel.db", tmp_path / "collect.db"
    rows = [
        _row(1, "2026-12-15", "世纪", sentiment="负面", category="产品体验", subtype="餐饮品质", risk=3, eng=50, ships="世纪梦想号"),
        _row(2, "2026-12-16", "世纪", sentiment="负面", category="重大风险", subtype="安全隐患与人身伤害", risk=2, eng=5, needs_review=1),
        _row(3, "2026-12-16", "世纪", eng=900),
        _row(4, "2026-12-16", "美维", platform="小红书", eng=300, promo=1, author="美维游轮（官方）", account_type="官方"),
        _row(8, "2026-12-16", "重轮", platform="微信公众号", eng=0, promo=1, author="某某游轮订票中心", account_type="普通用户"),
        _row(9, "2026-12-16", "世纪", platform="视频号", eng=0, author="某某国旅", account_type="普通用户"),
        _row(5, "2026-12-16", "黄金", platform="同程", source="商品评价", sentiment="负面", rating_star=None),
        _row(6, "2026-12-10", "世纪", platform="携程", source="商品评价", rating_star=4.5),
        _row(7, "2026-12-03", "世纪", sentiment="负面", category="服务投诉", subtype="工作人员服务态度", risk=3),
    ] + [_row(100 + k, "2026-12-12", "美维", platform="携程", source="商品评价", rating_star=4.0) for k in range(6)]
    con = sqlite3.connect(s)
    pd.DataFrame(rows).to_sql("items", con, index=False)
    pd.DataFrame([dict(event_id="E1", brand="世纪", category="重大风险", subtype="安全隐患与人身伤害", ship="", platforms="抖音", n_items=1,
                       risk_level=2, risk_reasons="敏感类型", last_date="2026-12-16")]).to_sql("events", con, index=False)
    pd.DataFrame([dict(case_id="C1", event_id="E1", created_at="2026-12-10T08:00:00+08:00", risk_level=2, progress="待分配", subtype="安全隐患与人身伤害")]).to_sql("cases", con, index=False)
    con.close()
    con = sqlite3.connect(c)
    con.execute("create table runs(run_id text, platform text, started_at text, finished_at text, status text, error text)")
    con.execute("insert into runs values('r1','美团','2026-12-16T08:00','2026-12-16T08:01','auth_expired','二维码超时')")
    con.execute("insert into runs values('r2','同程','2026-12-16T08:00','2026-12-16T08:05','ok_new','')")
    con.execute("create table hotlist_snapshots(ts text, platform text, board text, rank int, word text, hot_value real, url text, matched_brand text, matched_term text)")
    con.execute("insert into hotlist_snapshots values('2026-12-16T10:00','微博','热搜',7,'三峡游轮冬季停航','1','', '行业','三峡游轮')")
    con.commit(); con.close()
    monkeypatch.setenv("CRUISE_SENTINEL_DB", str(s)); monkeypatch.setenv("CRUISE_COLLECT_DB", str(c))
    monkeypatch.setattr(P, "OUTBOX", str(tmp_path / "outbox")); monkeypatch.setattr(P, "cfg", lambda: {})
    return tmp_path


def test_morning(dbs):
    out = B.build("morning", "2026-12-16")
    F, md = out["facts"], out["md"]
    assert F["self"]["n"] == 4 and F["self"]["neg"] == 2
    assert F["risks"][0]["level"] == 2 and F["risks"][0]["id"] == "r1"
    assert any(g["channel"] == "美团" for g in F["gaps"]) and not any(g["channel"] == "同程" for g in F["gaps"])
    assert "今日要点" in md and "重点舆情" in md and "热榜" in md and "负面 2" in md
    # 业务版不写内部表述（2026-12-16 业主要求）
    for bad in ("未归档工单", "待人工复核", "数据完整性", "内部资料", "系统初判", "DeepSeek", "仅供参考", "本期未采到", "一级/二级"):
        assert bad not in md, bad
    assert "美团" in B.gap_notice("morning", "2026-12-16", F)        # 缺口改发运维群


def test_daily(dbs):
    out = B.build("daily", "2026-12-16")
    F, md = out["facts"], out["md"]
    assert F["window"] == ["2026-12-15", "2026-12-16"]        # 2026-12-18 起晨报并入每日动态：09:00 发，覆盖昨天以来
    assert F["self"]["n"] == 4 and F["self_items"][0]["engagement"] == 900
    mw = next(c for c in F["comp_items"] if c["brand"].startswith("美维"))
    assert mw["promo"] == 1 and mw["poster"] == "品牌官方"
    assert {o["platform"] for o in F["ota"]} == {"同程"}
    assert "世纪游轮每日动态" in md and "晨报" not in md
    for sec in ("今日要点", "重点舆情", "竞品动态", "交易平台新评价", "热榜"):
        assert sec in md, sec


def test_writer_validates_model_output(dbs):
    import brief_writer as W
    F = B.morning("2026-12-16")
    mw = next(c["id"] for c in F["comp_items"] if c["brand"] == "美维")
    fake = {"要点": ["世纪昨日负面2条，涉及船上安全隐患", "持续关注竞品动态", "世纪互动达到99999次", "安全隐患需当天核实"],
            "重点舆情": [{"id": "r1", "事件": "抖音用户称船上安全隐患", "传播": "互动5次", "研判": "首发阶段，暂无扩散", "建议": "船上服务部今天核实并回复"},
                         {"id": "r9", "事件": "不存在的条目", "传播": "", "研判": "", "建议": ""}],
            "竞品动态": [{"品牌": "美维", "动态": "美维小红书推广合成内容4", "启示": "", "来源": [mw]},
                         {"品牌": "重轮", "动态": "重轮降价到1999元", "启示": "", "来源": [mw]}],
            "世纪动态": [], "AI解读": "世纪口碑整体平稳，但出现安全隐患类负面。建议船上服务部今天核实。"}
    out = W.compose({"self": F["self"]}, F["risks"], F["comp_items"], [], [], {"美维", "重轮"}, chat=lambda *a, **k: fake)
    assert out["要点"] == ["世纪昨日负面2条，涉及船上安全隐患"]          # 空话、编造数字、建议被丢弃
    assert [r["id"] for r in out["重点舆情"]] == ["r1"]                  # 不存在的条目被丢弃
    assert [c["品牌"] for c in out["竞品动态"]] == ["美维"]               # 来源不是该品牌的原帖被丢弃
    assert out["AI解读"] == "世纪口碑整体平稳，但出现安全隐患类负面。"       # 含建议的那一句被删掉
    assert out["重点舆情"][0]["研判"] == "首发阶段，暂无扩散" and "建议" not in out["重点舆情"][0]
    md = B.render_morning(F, out)
    assert "**美维**：美维小红书推广合成内容4" in md and "研判：首发阶段，暂无扩散" in md and "**AI 解读**：" in md
    assert "建议" not in md and "→" not in md and "核实" not in md      # 2026-12-16 业主：简报不写建议


def test_weekly(dbs):
    con = sqlite3.connect(dbs / "collect.db")        # 采集早于上周开始，环比有效
    con.execute("insert into runs values('r0','同程','2026-11-01T08:00','2026-11-01T08:05','ok_new','')")
    con.commit(); con.close()
    out = B.build("weekly", "2026-12-16")
    F = out["facts"]
    assert F["window"] == ["2026-12-10", "2026-12-16"] and F["self"]["n"] == 5 and F["self_prev"]["n"] == 1
    mv = next(c for c in F["competitors"] if c["brand"] == "美维")
    assert mv["ota_star"] == 4.0 and mv["ota_star_n"] == 6
    sj = next(c for c in F["competitors"] if c["brand"] == "世纪")
    assert sj["ota_star"] is None          # 星级样本不足 5 条不给均分
    assert "竞品对比" in out["md"]


def test_ai_number_guard():
    facts = json.dumps({"neg": 3, "n": 120, "rate": 2.5}, ensure_ascii=False)
    assert B.numbers_ok("本周负面 3 条，共 120 条，负面率 2.5%", facts)
    assert not B.numbers_ok("负面增长 40%", facts)


def test_push_split_and_dry_run(dbs):
    md = "\n\n".join(f"段落{i} " + "字" * 600 for i in range(12))
    parts = P.split_md(md)
    assert len(parts) > 1 and all(len(p.encode()) <= P.LIMIT for p in parts)
    res = P.send_markdown(md, "business", "t")
    assert all(r[0] == "dry_run" for r in res) and len(os.listdir(dbs / "outbox")) == len(parts)


def test_aibot_channel(dbs, monkeypatch):
    """配置了智能机器人目标时：整条 markdown（去掉 <font> 标签）经 wecom_send.py 发送；webhook 未配置也不写 outbox。"""
    calls = []
    monkeypatch.setattr(P, "cfg", lambda: {"aibot": {"business": "name:舆情值班群"}})
    monkeypatch.setattr(P, "_aibot", lambda tgt, *a: calls.append((tgt, a)) or ("sent", "{}"))
    res = P.send_markdown('<font color="warning">负面 2</font> 条', "business", "t")
    assert res == [("sent", "{}")] and calls == [("name:舆情值班群", ("--markdown", "负面 2 条"))]
    assert not os.path.exists(dbs / "outbox")


def test_gap_respects_successful_crawl(dbs):
    """同程今天采集成功、只是近期没有新点评：不算“未采到”。携程没有台账且数据陈旧：算缺口。"""
    c = sqlite3.connect(dbs / "collect.db")
    c.execute("insert into runs values('r3','同程','2026-12-20T08:00','2026-12-20T08:05','ok_no_new','')"); c.commit(); c.close()
    F = B.build("morning", "2026-12-20")["facts"]          # 同程最新点评 12-16，但 12-20 采集成功
    ch = {g["channel"] for g in F["gaps"]}
    assert "美团" in ch and "同程" not in ch


def test_short_wechat_url():
    u = "https://mp.weixin.qq.com/s?__biz=MzA5&mid=2450&idx=1&sn=0bdd&chksm=8674875d1208#rd"
    assert B.short_url(u) == "https://mp.weixin.qq.com/s?__biz=MzA5&mid=2450&idx=1&sn=0bdd"


def test_index_trailing_zero_and_metric_name(dbs):
    """抖音第三方热度最近一天返回 0（未出数）：不报“跌到 0、-100%”；同一关键词两个指标要写清是哪个。"""
    con = sqlite3.connect(dbs / "collect.db")
    con.execute("create table index_daily(date text, provider text, platform text, metric text, keyword text, brand text, region text, device text, value real, status text)")
    for m, vals in (("multi_keyword_hot_trend.hot_list", [173, 167, 110, 0]), ("multi_keyword_hot_trend.search_hot_list", [258, 277, 255, 308])):
        for i, v in enumerate(vals):
            con.execute("insert into index_daily values(?,?,?,?,?,?,?,?,?,?)", (f"2026-12-1{2 + i}", "tikhub", "抖音", m, "世纪游轮", "世纪", "全国", "all", v, "ok"))
    con.commit(); con.close()
    import analytics
    analytics_kw = getattr(analytics, "primary_keywords")
    B_ = B
    try:
        analytics.primary_keywords = lambda: {"世纪": "世纪游轮"}
        moves = B_.index_moves(B_.ro(str(dbs / "collect.db")), "2026-12-16")
    finally:
        analytics.primary_keywords = analytics_kw
    hot = next(x for x in moves if x["metric_name"] == "综合热度")
    assert hot["date"] == "2026-12-14" and hot["value"] == 110          # 12-15 的 0 视为未出数
    md = "\n".join(B_._index_md({"index": moves}))
    assert "抖音综合热度（第三方）·世纪游轮" in md and "抖音搜索热度（第三方）·世纪游轮" in md and "-100%" not in md


def test_weekly_no_wow_before_collection_started(dbs):
    con = sqlite3.connect(dbs / "collect.db")
    con.execute("update runs set started_at='2026-12-15T08:00'")
    con.commit(); con.close()
    out = B.build("weekly", "2026-12-16")
    assert out["facts"]["self_prev"] is None and "上周" not in out["md"].split("系统")[0] and "本期不做环比" in out["md"]


def test_ai_gets_precomputed_comparisons():
    F = dict(self=dict(n=29, eng=306), competitors=[dict(brand="重轮", name="重轮", n=26, eng=150), dict(brand="长航", name="长航", n=7, eng=400)])
    c = B.comparisons(F)
    assert c[0] == {"竞品": "重轮", "声量": "世纪更多", "互动": "世纪更高"} and c[1]["互动"] == "世纪更低"


def test_word_report_gap_respects_successful_crawl():
    """周报 Word 与晨报同一口径：同程本期采集成功、只是没有新评价，不写成“未采到”。"""
    import analytics as A
    it = pd.DataFrame(dict(platform=["同程", "飞猪"], d=pd.to_datetime(["2026-12-08", "2026-12-01"])))
    status = [dict(渠道="同程", 本期已采=True, 最近状态="ok_no_new")]
    gaps = A.data_gaps(it, "2026-12-16", status)
    assert [g["渠道"] for g in gaps] == ["飞猪"]


def test_daily_no_repeated_engagement(dbs):
    F = B.daily("2026-12-16")
    x = F["self_items"][0]
    W = dict(B.EMPTY_W, 世纪动态=[{"动态": f"用户分享船上生日会，互动{x['engagement']}", "来源": [x["id"]]}])
    md = B.render_daily(F, W)
    assert f"互动{x['engagement']}（{x['platform']}）。" in md


def test_poster_kind():
    import poster as PO
    assert PO.kind("三峡游轮预订中心官网", "普通用户", "") == "分销商"        # 账号名像订票中心
    assert PO.kind("某地航旅", "普通用户", "") == "分销商"
    assert PO.kind("某某游轮（官方）", "官方", "会员价3999元/人起") == "品牌官方"
    assert PO.kind("某某带你玩游轮", "达人", "") == "达人"
    assert PO.kind("路人甲", "普通用户", "会员价3999元/人起，私信咨询") == "分销商"   # 正文在卖货
    assert PO.kind("路人甲", "普通用户", "早上在甲板看日出") == "网友"
    assert PO.kind("路人乙", "普通用户", "八点半办理离船，预定的包车准时到了") == "网友"     # 游记里的“预定”不算在卖


def test_morning_poster_and_self_section(dbs):
    F = B.morning("2026-12-16")
    byb = {c["brand"]: c for c in F["comp_items"]}
    assert byb["美维"]["poster"] == "品牌官方" and byb["重轮"]["poster"] == "分销商"
    assert F["self_mix"].get("分销商") == 1 and F["self_items"]                    # 晨报也带世纪动态候选
    s_ids = [x["id"] for x in F["self_items"][:2]]
    W = dict(B.EMPTY_W, 世纪动态=[{"动态": "游客分享船上日出与红叶", "来源": s_ids}])
    md = B.render_morning(F, W)
    assert "**世纪动态**" in md and "共 2 条" in md
    assert "**世纪动态**" not in B.render_morning(F, dict(B.EMPTY_W))             # 模型不可用时晨报不硬列标题


def test_writer_distributor_not_brand_action(dbs):
    """分销商报价不能写成品牌动作（2026-12-18 晨报）；校对稿替换初稿，也要过同样的校验。"""
    import brief_writer as W
    F = B.morning("2026-12-16")
    c = {x["brand"]: x["id"] for x in F["comp_items"]}
    draft = {"要点": ["世纪当日口碑平稳，抢占总价市场"], "重点舆情": [], "世纪动态": [], "AI解读": "",
             "竞品动态": [{"品牌": "重轮", "动态": "重轮推出冬季航次，抢占市场", "来源": [c["重轮"]]},
                          {"品牌": "美维", "动态": "美维小红书推广合成内容4", "来源": [c["美维"]]}]}
    out = W.compose({"self": F["self"]}, F["risks"], F["comp_items"], F["self_items"], [], {"美维", "重轮"}, chat=lambda *a, **k: None if a[0] == W.PROOF else draft)
    assert [x["品牌"] for x in out["竞品动态"]] == ["美维"]                     # 分销商帖写成“重轮推出”被丢弃
    fixed = dict(draft, 要点=["世纪昨日以来口碑平稳"], 竞品动态=[{"品牌": "重轮", "动态": "分销商挂出重轮冬季航次", "来源": [c["重轮"]]}])
    calls = []
    out = W.compose({"self": F["self"]}, F["risks"], F["comp_items"], F["self_items"], [], {"美维", "重轮"},
                    chat=lambda system, user, **k: calls.append(system) or (fixed if system == W.PROOF else draft))
    assert calls == [W.SYSTEM, W.PROOF]
    out = W.compose({"self": F["self"]}, F["risks"], F["comp_items"], F["self_items"], [], {"美维", "重轮"},
                    chat=lambda system, user, **k: {"草稿": fixed} if system == W.PROOF else draft)       # 校对稿多包了一层也能用
    assert out["要点"] == ["世纪昨日以来口碑平稳"]
    assert out["要点"] == ["世纪昨日以来口碑平稳"] and out["竞品动态"][0]["动态"] == "分销商挂出重轮冬季航次"


def test_writer_wants_analysis_not_activity(dbs):
    """2026-12-18 业主：世纪动态要写“说了什么、说明什么”，不能写“网友分享了……”；同类竞品动作可以跨品牌合成一条。"""
    import brief_writer as W
    F = B.morning("2026-12-16")
    s1 = F["self_items"][0]["id"]
    c = {x["brand"]: x["id"] for x in F["comp_items"]}
    draft = {"要点": [], "重点舆情": [], "AI解读": "",
             "世纪动态": [{"动态": "网友分享船上日出与红叶内容", "来源": [s1]},
                          {"动态": "游客内容以风景旅拍为主，未涉及服务和餐饮评价", "来源": [s1]}],
             "竞品动态": [{"品牌": ["美维", "重轮"], "动态": "美维官方与重轮分销商同时推冬季航次", "来源": [c["美维"], c["重轮"]]}]}
    out = W.compose({"self": F["self"]}, F["risks"], F["comp_items"], F["self_items"], [], {"美维", "重轮"}, chat=lambda s, u, **k: None if s == W.PROOF else draft)
    assert [x["动态"] for x in out["世纪动态"]] == ["游客内容以风景旅拍为主，未涉及服务和餐饮评价"]
    assert out["竞品动态"][0]["品牌"] == "美维、重轮"
    md = B.render_morning(F, out)
    assert "**美维、重轮**：" in md and "共 2 条" in md


def test_self_items_carry_comments(dbs):
    con = sqlite3.connect(dbs / "sentinel.db")
    rows = [dict(_row(50, "2026-12-16", "", platform="抖音", source="评论区", eng=0, parent_id="i3", likes=5), text="票价多少？"),
            dict(_row(51, "2026-12-16", "世纪", platform="抖音", source="评论区", eng=0, parent_id="zz", likes=2), text="船上餐饮一般")]
    old = pd.read_sql("select * from items", con)
    pd.concat([old, pd.DataFrame(rows)]).to_sql("items", con, index=False, if_exists="replace")
    con.close()
    F = B.morning("2026-12-16")
    top = next(x for x in F["self_items"] if x["engagement"] == 900)
    assert any("票价多少" in t for t in top["评论区"])                     # 帖子下的评论（未写品牌名也算）
    assert any("船上餐饮一般" in x["text"] for x in F["self_comments"])     # 不挂在候选帖下的世纪评论


def test_writer_repairs_rejected_items(dbs):
    """没通过校验的条目带原因退回模型改一次（2026-12-18：超字数的分析句被整条丢掉）。"""
    import brief_writer as W
    F = B.morning("2026-12-16")
    s1 = F["self_items"][0]["id"]
    long = "游客内容以风景旅拍为主" + "，" .join(["未涉及服务和餐饮评价"] * 8)
    draft = {"要点": [], "重点舆情": [], "竞品动态": [], "AI解读": "", "世纪动态": [{"动态": long, "来源": [s1]}]}
    fixed = dict(draft, 世纪动态=[{"动态": "游客内容以风景旅拍为主，未涉及服务和餐饮评价", "来源": [s1]}])
    seen = []
    def chat(system, user, **k):
        if system == W.REPAIR:
            seen.append(json.loads(user)["未通过"])
            return fixed
        return None if system == W.PROOF else draft
    out = W.compose({"self": F["self"]}, F["risks"], F["comp_items"], F["self_items"], [], {"美维", "重轮"}, chat=chat)
    assert "超过70字" in seen[0][0]["原因"]
    assert [x["动态"] for x in out["世纪动态"]] == ["游客内容以风景旅拍为主，未涉及服务和餐饮评价"]
