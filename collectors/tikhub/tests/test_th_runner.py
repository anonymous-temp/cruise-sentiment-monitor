"""编排：分层运行、评论策略、入库幂等/版本、CSV 导出、台账、预算、429 退避、热榜、传播追踪、官方账号、merge_ext 兼容。"""
import csv
import json
import os
import sqlite3

import th_fixtures as F
import th_common as C
import th_plan
from th_testlib import FakeHTTP, default_routes


def _csv(path):
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def _runs(db, platform):
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    rows = [dict(r) for r in c.execute("select * from runs where platform=? order by started_at", (platform,))]
    c.close()
    return rows


def test_tier1_run_all_platforms(make_runner, env):
    r, http, s = make_runner()
    res = r.run_tier("1", list(C.PLATFORMS), force=True, limit_queries=1)
    for pf in C.PLATFORMS:
        assert res["platforms"][pf]["status"] == "ok_new", (pf, res["platforms"][pf])
    # 抖音：两条帖子，只有提到世纪游轮的那条拉评论
    rows = _csv(env / "ext" / "tikhub_douyin.csv")
    posts = [x for x in rows if x["source_type"] == "内容"]
    comments = [x for x in rows if x["source_type"] == "评论区"]
    assert len(posts) == 2 and len(comments) == 2
    assert {x["parent_id"] for x in comments} == {C.item_id("douyin", "7000000000000000001")}
    assert all(x["parent_text"] for x in comments)
    assert http.paths().count("/api/v1/douyin/web/fetch_video_comments") == 1
    # merge_ext 需要的列都在，且没有 engine 自己计算的同名列
    import th_store
    assert set(th_store.EXPORT_COLS[:23]) >= {"item_id", "source_type", "platform", "platform_key", "text", "parent_id", "parent_text", "collected_at"}
    assert not {"first_seen", "last_seen", "n_obs", "eng_min", "eng_max", "queries"} & set(rows[0])
    assert posts[0]["platform"] == "抖音" and posts[0]["platform_key"] == "douyin" and posts[0]["query"] == "世纪游轮"
    # 隐私：普通用户只有摘要
    assert all(len(x["author"]) in (0, 12) for x in rows)
    assert "测试用户0" not in open(env / "ext" / "tikhub_douyin.csv", encoding="utf-8-sig").read()
    # 小红书笔记含“避雷/退款”+游轮语境 → 拉评论；无关笔记不拉
    assert http.paths().count("/api/v1/xiaohongshu/app_v2/get_note_comments") == 1
    # 快手：2017 年的老视频在时间窗外 → 不入库
    ks = _csv(env / "ext" / "tikhub_kuaishou.csv")
    assert {x["native_id"] for x in ks if x["source_type"] == "内容"} == {"5200000000000000001"}
    # 视频号：详情 + 评论；公众号：命中品牌的文章补查阅读数
    ch = _csv(env / "ext" / "tikhub_wechat_channels.csv")
    assert any(x["source_type"] == "评论区" for x in ch) and ch[0]["likes"] in ("12", "1")
    mp = _csv(env / "ext" / "tikhub_wechat_mp.csv")
    assert mp[0]["views"] == "1234" and mp[0]["platform"] == "微信公众号"
    # 台账：每平台一条，detail 含花费
    led = _runs(str(env / "collect.db"), "TikHub·抖音")
    assert led[-1]["status"] == "ok_new" and json.loads(led[-1]["detail"])["spend_usd"] > 0
    assert res["spend"]["spent_usd"] > 0


def test_rerun_idempotent_and_versioning(make_runner, env):
    r, http, s = make_runner()
    r.run_tier("1", ["douyin"], force=True, limit_queries=1)
    first = _csv(env / "ext" / "tikhub_douyin.csv")
    r.run_tier("1", ["douyin"], force=True, limit_queries=1)
    second = _csv(env / "ext" / "tikhub_douyin.csv")
    assert [x["item_id"] for x in first] == [x["item_id"] for x in second]
    led = _runs(str(env / "collect.db"), "TikHub·抖音")
    assert led[-1]["status"] == "ok_no_new"
    # 评论 24 小时内不重拉
    assert http.paths().count("/api/v1/douyin/web/fetch_video_comments") == 1
    # 正文变化 → version+1，互动数取较大值并留历史
    http.routes[("POST", "/api/v1/douyin/search/fetch_video_search_v2")] = F.douyin_search(texts=["测试视频甲 坐世纪游轮游三峡 服务很周到（已编辑）", "测试视频乙 与游轮无关的日常记录"])
    r.run_tier("1", ["douyin"], force=True, limit_queries=1)
    row = s.get("douyin", C.item_id("douyin", "7000000000000000001"))
    assert row["version"] == 2 and row["text"].endswith("（已编辑）")
    third = {x["item_id"]: x for x in _csv(env / "ext" / "tikhub_douyin.csv")}
    assert third[row["item_id"]]["version"] == "2"


def test_cadence_skips_when_not_due(make_runner, env):
    r, http, s = make_runner()
    r.run_tier("1", ["douyin"])
    for _ in range(3):                       # 本品牌 11 个船名每次轮 4 个：三次跑完
        r.run_tier("1", ["douyin"])
    n = len(http.calls)
    res = r.run_tier("1", ["douyin"])
    assert res["platforms"]["douyin"]["status"] == "skipped" and len(http.calls) == n
    n_search = http.paths().count("/api/v1/douyin/search/fetch_video_search_v2")
    assert n_search == 20                    # 20 个 tier1 查询各一次，没有重复花钱


def test_budget_stop_marks_partial(make_runner, env):
    r, http, s = make_runner(run_cap=0.025)       # 抖音搜索 0.01/次：两次后到顶
    res = r.run_tier("1", ["douyin", "xhs"], force=True)
    assert res["budget_stopped"]
    assert res["platforms"]["douyin"]["status"] == "partial"
    assert _runs(str(env / "collect.db"), "TikHub·小红书")[-1]["status"] == "partial"
    assert r.client.spent <= 0.025 + 1e-9


def test_daily_cap(make_runner, env):
    r, http, s = make_runner(run_cap=5, daily_cap=0.015)
    s.log_call("earlier", "/x", 0.01, 200, True)
    res = r.run_tier("1", ["douyin"], force=True)
    assert res["budget_stopped"] and r.client.spent == 0


def test_429_backoff_then_success(make_runner, env):
    state = {"n": 0}

    def flaky(p, b):
        state["n"] += 1
        return (429, {"detail": "rate"}) if state["n"] < 3 else F.weibo_search()
    routes = default_routes()
    routes[("GET", "/api/v1/weibo/web_v2/fetch_advanced_search")] = flaky
    r, http, s = make_runner(routes=routes)
    slept = []
    r.client.sleep = slept.append
    res = r.run_tier("1", ["weibo"], force=True, limit_queries=1)
    assert res["platforms"]["weibo"]["status"] == "ok_new" and state["n"] == 3
    assert slept[:2] == [2.0, 4.0] or [x for x in slept if x >= 2][:2] == [2.0, 4.0]
    calls = sqlite3.connect(str(env / "collect.db")).execute("select count(*), sum(cost) from tikhub_calls where endpoint like '%advanced_search%'").fetchone()
    assert calls[0] == 3 and abs(calls[1] - 0.001) < 1e-9          # 429 不计费，只记流水
    # 令牌只在请求头里
    assert all("TEST-TOKEN" not in json.dumps(c["params"]) for c in http.calls)
    assert all(c["headers"]["User-Agent"] == "cruise-monitor/1.0" for c in http.calls)


def test_query_failure_isolated(make_runner, env):
    routes = default_routes()
    routes[("POST", "/api/v1/douyin/search/fetch_video_search_v2")] = lambda p, b: (400, {"detail": {"message_zh": "参数错误"}}) if b["keyword"] == "世纪游轮" else F.douyin_search()
    r, http, s = make_runner(routes=routes)
    res = r.run_tier("1", ["douyin"], force=True, limit_queries=2)
    assert res["platforms"]["douyin"]["status"] == "partial"
    assert res["platforms"]["douyin"]["posts"] == 2


def test_failed_queries_retried_once_later(make_runner, env):
    """小红书搜索整段 HTTP 400（2026-12-16 实跑约一半轮次）：前三个查询全失败停平台；等待后只重跑失败的查询，成功的平台不重跑。"""
    state = {"down": True}
    routes = default_routes()
    routes[("GET", "/api/v1/xiaohongshu/app_v2/search_notes")] = lambda p, b: (400, {"detail": {"message_zh": "请求失败，请重试"}}) if state["down"] else F.xhs_search()
    r, http, s = make_runner(routes=routes)
    slept = []

    def sleep(x):
        slept.append(x)
        if x == 600:
            state["down"] = False      # 10 分钟后上游恢复
    r.client.sleep = sleep
    res = r.run_tier("1", ["xhs", "weibo"], force=True, limit_queries=4, retry_failed_after=600)
    xhs = res["platforms"]["xhs"]
    assert len(xhs["failed_queries"]) == 4 and xhs["retry"]["status"] == "ok_new" and xhs["retry"]["failed_queries"] == []
    assert 600 in slept and "retry" not in res["platforms"]["weibo"]
    n_search = http.paths().count("/api/v1/xiaohongshu/app_v2/search_notes")
    assert n_search == 3 * 2 + 4 * 2      # 首轮 3 个查询各重试 1 次后停平台；补跑 4 个（本品牌查询每个最多翻 2 页）
    # 不传 retry_failed_after 时不补跑
    state["down"] = True
    res2 = r.run_tier("1", ["xhs"], force=True, limit_queries=4)
    assert "retry" not in res2["platforms"]["xhs"]


def test_hotlist_and_hits(make_runner, env):
    from th_store import hotlist_hits
    r, http, s = make_runner()
    res = r.hotlist()
    assert res["status"] == "ok_new" and res["rows"] >= 10
    hits = hotlist_hits("2000-01-01T00:00:00+08:00", str(env / "collect.db"))
    words = {(h["platform"], h["word"]): h for h in hits}
    assert words[("douyin", "世纪游轮测试热词")]["matched_brand"] == "世纪" and words[("douyin", "世纪游轮测试热词")]["is_self"]
    assert words[("douyin", "美维凯悦测试")]["matched_brand"] == "美维"
    assert words[("zhihu", "测试问题：三峡游轮怎么选？")]["matched_brand"] == "行业"
    assert ("weibo", "凯悦酒店测试") not in words
    assert hits[0]["is_self"]
    r.hotlist()
    h2 = hotlist_hits("2000-01-01T00:00:00+08:00", str(env / "collect.db"))
    assert len(h2) == len(hits) and max(h["n_snapshots"] for h in h2) >= 1


def test_track_refresh_and_reexport(make_runner, env):
    r, http, s = make_runner()
    r.run_tier("1", ["douyin", "weibo"], force=True, limit_queries=1)
    iid = C.item_id("douyin", "7000000000000000001")
    wid = C.item_id("weibo", "5376000000000001")
    res = r.track([iid, "weibo:5376000000000001", "unknown_item"])
    assert res["refreshed"] == 2
    rows = {x["item_id"]: x for x in _csv(env / "ext" / "tikhub_douyin.csv")}
    assert rows[iid]["likes"] == "999" and rows[iid]["views"] == "50000" and rows[iid]["comments"] == "3"
    hist = sqlite3.connect(str(env / "collect.db")).execute("select count(*) from social_engagement where post_id=?", (iid,)).fetchone()[0]
    assert hist >= 2
    assert {x["item_id"]: x for x in _csv(env / "ext" / "tikhub_weibo.csv")}[wid]["shares"] == "40"


def test_track_from_sentinel_db(make_runner, env, tmp_path):
    r, http, s = make_runner()
    r.run_tier("1", ["douyin"], force=True, limit_queries=1)
    db = tmp_path / "sentinel.db"
    c = sqlite3.connect(str(db))
    c.execute("create table items(item_id text, platform_key text, url text, risk_level int, source_type text, parent_id text, date text)")
    today = C.today()
    c.execute("insert into items values(?,?,?,?,?,?,?)", (C.item_id("douyin", "7000000000000000001", "7100000000000000001"), "douyin", "", 2, "评论区",
                                                          C.item_id("douyin", "7000000000000000001"), today))
    c.execute("insert into items values(?,?,?,?,?,?,?)", ("zzz", "douyin", "", 3, "内容", "", today))
    c.commit(); c.close()
    res = r.track(None, str(db))
    assert res["targets"] == 1 and res["refreshed"] == 0          # 搜索刚观测过互动数（1.5 小时内）→ 不重复花钱
    s.c.execute("update social_items set last_engagement_at='2000-01-01T00:00:00+08:00'"); s.c.commit()
    res = r.track(None, str(db))
    assert res["targets"] == 1 and res["refreshed"] == 1


def _wx_routes():
    routes = default_routes()

    def wx(p, b):
        if b.get("business_type") == "account":
            return F.wrap({"items": [{"accTypeName": "服务号", "title": "美维游轮", "jumpInfo": {"userName": "gh_test1", "nickName": "美维游轮",
                                     "externalInfo": "{\"VerifySource\":{\"Description\":\"重庆美维游轮有限公司\"}}"}},
                                     {"accTypeName": "小程序", "title": "x", "jumpInfo": {"userName": "gh_x@app"}}]})
        return F.wxmp_search()
    routes[("POST", "/api/v1/wechat_search/v2/fetch_search")] = wx
    return routes


def test_accounts_discover_and_fetch(make_runner, env):
    import th_collect
    r, http, s = make_runner(routes=_wx_routes())
    res = r.accounts_discover(["美维"], ["douyin", "weibo", "wechat"])
    accts = th_collect.load_accounts()
    assert all(a["verified"] is False for a in accts)
    dy = [a for a in accts if a["platform"] == "douyin"]
    assert dy[0]["id"] == "MS4wOFFICIAL" and dy[0]["auto"] and dy[0]["score"] >= 0.6 and dy[0]["verify_label"] == "重庆美维游轮有限公司"
    assert not dy[1]["auto"]
    assert any(a["platform"] == "wechat_mp" and a["id"] == "gh_test1" for a in accts)
    assert not any(a["id"].endswith("@app") for a in accts)
    # 人工核验：把第二个标 verified → 只抓核验过的；重跑发现保留人工字段
    raw = C.load_yaml(str(env / "accounts.yaml"))
    for a in raw["accounts"]:
        if a["id"] == "MS4wAGENCY":
            a["verified"] = True
            a["note"] = "人工确认"
    th_collect.write_accounts(raw["accounts"], str(env / "accounts.yaml"))
    r.accounts_discover(["美维"], ["douyin"])
    again = {a["id"]: a for a in th_collect.load_accounts()}
    assert again["MS4wAGENCY"]["verified"] is True and again["MS4wAGENCY"]["note"] == "人工确认"
    act = th_collect.active_accounts(th_collect.load_accounts())
    assert [a["id"] for a in act if a["platform"] == "douyin"] == ["MS4wAGENCY"]
    # 抓取：官方帖标“官方”、作者保留公开名并带“（官方）”
    res = r.accounts_fetch(["美维"], ["douyin"])
    assert res["new"] == 1
    rows = _csv(env / "ext" / "tikhub_douyin.csv")
    off = [x for x in rows if x["account_type"] == "官方"]
    assert off and off[0]["author"].endswith("（官方）") and off[0]["brand_hint"] == "美维"


def test_merge_ext_accepts_export(make_runner, env, monkeypatch):
    import importlib.util
    r, http, s = make_runner()
    r.run_tier("1", ["douyin", "xhs"], force=True, limit_queries=1)
    spec = importlib.util.spec_from_file_location("merge_ext_t", os.path.join(C.ROOT, "collectors", "ext", "merge_ext.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    monkeypatch.setattr(m, "EXT", str(env / "ext"))
    monkeypatch.setattr(m, "OUT", str(env / "ext_items.csv"))
    monkeypatch.setattr(m, "STATUS", str(env / "ext_merge_status.json"))
    m.main(strict=True)
    out = _csv(env / "ext_items.csv")
    assert {x["platform"] for x in out} == {"抖音", "小红书"}
    assert any(x["source_type"] == "评论区" and x["parent_text"] for x in out)


def test_dry_run_no_requests(env):
    import th_client
    from th_store import SocialStore
    import th_collect
    s = SocialStore(str(env / "dry.db"))
    h = FakeHTTP({})
    c = th_client.Client("", store=s, run_cap_usd=5, http=h, dry_run=True, sleep=lambda x: None)
    r = th_collect.Runner(c, s, log=lambda m: None, accounts=[])
    res = r.run_tier("1", ["douyin", "weibo"], force=True, export=False)
    assert h.calls == [] and res["spend"]["spent_usd"] > 0
    s.close()


def test_estimate_under_daily_cap():
    import th_client
    from th_collect import estimate
    st = C.settings()
    est = estimate(th_plan.build_plan(), st, th_client.load_prices(), list(C.PLATFORMS))
    assert est["daily_usd"]["total_typical"] <= st["budget"]["daily_cap_usd"]


def test_offtopic_results_dropped(make_runner, env):
    """微博高级搜索结果少时混入无关热门微博：不含查询词、无品牌、无游轮语境的丢弃。"""
    routes = default_routes()
    resp = F.weibo_search()
    resp["data"]["parsed_data"]["results"].append({"weibo_id": "5376000000000002", "user_nick": "无关博主", "user_url": "//weibo.com/1",
                                                   "publish_time": "今天 09:00", "post_url": "//weibo.com/1/x", "content": "测试：某明星超话打卡",
                                                   "interaction": {}})
    routes[("GET", "/api/v1/weibo/web_v2/fetch_advanced_search")] = resp
    r, http, s = make_runner(routes=routes)
    res = r.run_tier("1", ["weibo"], force=True, limit_queries=1)
    assert res["platforms"]["weibo"]["posts"] == 1 and res["platforms"]["weibo"]["irrelevant_dropped"] == 1
    # 微博搜索结果评论数恒为 0：命中品牌+风险的帖子照样拉评论
    assert "/api/v1/weibo/web_v2/fetch_post_comments" in http.paths()
