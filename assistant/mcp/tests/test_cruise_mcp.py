"""cruise_mcp 的离线测试：合成 sqlite 夹具 + 直接调用工具 + 通过 stdio 走一遍 MCP 握手。
运行：python3 -m unittest discover -s assistant/mcp/tests -v
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
MCP = os.path.dirname(HERE)
sys.path.insert(0, MCP)

import fixture  # noqa: E402


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix="cruise-mcp-")
        fixture.build(cls.root)
        os.environ["CRUISE_ROOT"] = cls.root
        for k in ("CRUISE_SENTINEL_DB", "CRUISE_COLLECT_DB"):
            os.environ.pop(k, None)
        import cruise_mcp
        cls.m = cruise_mcp

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)


class ToolTests(Base):
    def test_brand_overview_counts(self):
        r = self.m.t_brand_overview("世纪游轮", 7)
        self.assertEqual(r["brand"], "世纪游轮")
        self.assertEqual(r["sentiment"].get("负面"), fixture.EXPECT["self_negative_7d"])
        self.assertEqual(r["sentiment"].get("正面"), fixture.EXPECT["self_positive_7d"])
        self.assertEqual(r["total"], fixture.EXPECT["self_total_7d"])
        self.assertEqual(len(r["top_negative"]), 3)
        self.assertEqual(r["top_negative"][0]["risk_level"], 1)        # 一级风险排最前
        self.assertTrue(all(x["url"].startswith("https://") for x in r["top_negative"]))
        self.assertEqual(r["events_active"].get("L1"), 1)

    def test_brand_alias_and_unknown(self):
        self.assertEqual(self.m.resolve_brand("冠达"), "世纪")
        self.assertEqual(self.m.resolve_brand("长江探索号"), "长江探索")
        with self.assertRaises(self.m.ToolError):
            self.m.t_brand_overview("不存在的船", 7)

    def test_window_excludes_old(self):
        r = self.m.t_brand_overview("世纪", 14)
        self.assertEqual(r["sentiment"].get("负面"), 4)

    def test_search_items(self):
        r = self.m.t_search_items(keyword="退款", brand="世纪")
        self.assertEqual(r["total_matched"], 1)
        self.assertEqual(r["items"][0]["id"], "i02")
        r = self.m.t_search_items(sentiment="负面", platform="小红书", limit=1)
        self.assertEqual(r["returned"], 1)
        self.assertGreaterEqual(r["total_matched"], 2)
        r = self.m.t_search_items(limit=999)
        self.assertLessEqual(r["returned"], self.m.MAX_ROWS)

    def test_item_detail(self):
        r = self.m.t_item_detail("i03")
        self.assertIn("强制购物", r["text"])
        self.assertFalse(self.m.t_item_detail("nope")["found"])

    def test_events_and_cases(self):
        r = self.m.t_list_events(max_level=2)
        self.assertEqual([e["event_id"] for e in r["events"]][0], "E1")
        e1 = r["events"][0]
        self.assertEqual(e1["progress"], "处理中")
        self.assertEqual(self.m.t_list_events(max_level=1, brand="长江探索")["returned"], 0)
        c = self.m.t_list_cases()
        self.assertEqual(c["returned"], 1)
        self.assertIn("安排退款", c["cases"][0]["last_action"])
        self.assertEqual(c["counts_by_progress"].get("已归档"), 1)

    def test_competitor_compare(self):
        r = self.m.t_competitor_compare(7)
        by = {b["brand"]: b for b in r["brands"]}
        self.assertEqual(by["世纪游轮"]["negative"], 3)
        self.assertEqual(by["长江探索"]["negative"], 2)
        self.assertEqual(by["长江探索"]["items"], 4)                  # i06 同时提及世纪与长江探索
        self.assertTrue(by["世纪游轮"]["is_self"])

    def test_collection_hotlist_index_ota(self):
        st = self.m.t_collection_status()
        plats = {r["platform"]: r for r in st["latest_runs"]}
        self.assertEqual(plats["飞猪"]["status"], "failed")
        self.assertEqual(plats["同程"]["new_rows"], 2)                # 只取最近一次
        hot = self.m.t_hotlist_hits(48)
        self.assertEqual(len(hot["hits"]), 1)
        self.assertEqual(hot["hits"][0]["best_rank"], 12)
        idx = self.m.t_index_trend("世纪游轮", 14)
        s = idx["series"][0]
        self.assertEqual(s["ok_points"], 13)
        self.assertEqual(len(s["missing_days"]), 1)
        ota = self.m.t_ota_snapshot("去哪儿")
        self.assertEqual(ota["platforms"][0]["products_in_snapshot"], 2)

    def test_missing_db(self):
        old = os.environ["CRUISE_ROOT"]
        os.environ["CRUISE_ROOT"] = tempfile.mkdtemp()
        try:
            self.assertIn("missing", self.m.t_brand_overview())
            self.assertIn("missing", self.m.t_hotlist_hits())
            self.assertIn("missing", self.m.t_brief("daily"))
        finally:
            os.environ["CRUISE_ROOT"] = old

    def test_report_files(self):
        self.assertIn("missing", self.m.t_report_files())
        d = os.path.join(self.root, "sentinel", "reports"); os.makedirs(d, exist_ok=True)
        open(os.path.join(d, "世纪游轮舆情与竞品监测周报_20261214.docx"), "wb").write(b"x" * 2048)
        open(os.path.join(d, "notes.txt"), "w").write("x")
        r = self.m.t_report_files(keyword="周报")
        self.assertEqual(len(r["files"]), 1)
        self.assertTrue(r["files"][0]["path"].endswith(".docx"))
        shutil.rmtree(d)

    def test_read_only(self):
        con = self.m.ro(self.m.sentinel_db())
        with self.assertRaises(sqlite3.OperationalError):
            con.execute("delete from items")

    def test_brief_shells_out(self):
        sd = os.path.join(self.root, "sentinel")
        with open(os.path.join(sd, "briefs.py"), "w") as f:
            f.write(textwrap.dedent("""
                import json, sys, os
                assert "DEEPSEEK_API_KEY" not in os.environ
                print(json.dumps({"md": "# 动态 " + sys.argv[1], "facts": {"asof": sys.argv[sys.argv.index("--asof")+1] if "--asof" in sys.argv else "x"}}, ensure_ascii=False))
            """))
        try:
            os.environ["DEEPSEEK_API_KEY"] = "should-not-leak"
            r = self.m.t_brief("daily", "2026-12-14")
            self.assertEqual(r["md"], "# 动态 daily")
            self.assertEqual(r["asof"], "2026-12-14")
            with self.assertRaises(self.m.ToolError):
                self.m.t_brief("monthly")
        finally:
            os.environ.pop("DEEPSEEK_API_KEY", None)
            os.remove(os.path.join(sd, "briefs.py"))


class StdioTests(Base):
    def test_protocol(self):
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "brand_overview", "arguments": {"brand": "世纪", "days": 7}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "brand_overview", "arguments": {"brand": "火星号"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "nope"}},
            {"jsonrpc": "2.0", "id": 6, "method": "bogus"},
        ]
        env = dict(os.environ, CRUISE_ROOT=self.root)
        p = subprocess.run([sys.executable, os.path.join(MCP, "cruise_mcp.py")], input="\n".join(json.dumps(m) for m in msgs) + "\n",
                           capture_output=True, text=True, env=env, timeout=30)
        out = {r["id"]: r for r in map(json.loads, p.stdout.strip().splitlines())}
        self.assertEqual(set(out), {1, 2, 3, 4, 5, 6})
        self.assertEqual(out[1]["result"]["protocolVersion"], "2025-06-18")
        names = {t["name"] for t in out[2]["result"]["tools"]}
        self.assertTrue({"brand_overview", "search_items", "list_events", "competitor_compare", "collection_status", "list_cases",
                         "hotlist_hits", "index_trend", "ota_snapshot", "brief", "weekly_detail"} <= names)
        data = json.loads(out[3]["result"]["content"][0]["text"])
        self.assertEqual(data["sentiment"]["负面"], 3)
        self.assertTrue(out[4]["result"]["isError"])
        self.assertEqual(out[5]["error"]["code"], -32602)
        self.assertEqual(out[6]["error"]["code"], -32601)


SAMPLE_WEEKLY = {
    "week": ["2026-12-14", "2026-12-20"],
    "generated_at": "2026-12-21T09:03:00+08:00",
    "docx": "/srv/cruise-monitor/app/sentinel/reports/世纪游轮舆情与竞品监测周报_20261214_20261220.docx",
    "total": 88,
    "L3": 2,
    "ctrip_avg": 4.67,
    "issues": [
        {"title": "远航、凯歌餐饮口味与食材反馈", "kind": "事件", "deduct": True},
    ],
    "abstract": [
        {"label": "总体判断", "text": "本周舆情整体平稳，综合评分 88 分，较上周回落 6 分。"},
        {"label": "舆情焦点", "text": "社媒围绕欧洲河轮产品与国内三峡线比价展开讨论。"},
        {"label": "问题与风险", "text": "凯歌与远航出现 2 条餐饮与登船体验相关的低分差评。"},
        {"label": "亮点", "text": "携程均分保持 4.67，服务态度好评居多。"},
        {"label": "竞品", "text": "长江探索本周无重大风险事件。"},
    ],
    "score": {
        "total": 88,
        "prev": 94,
        "rows": [["本周风险", "25%", "84.0", "100.0", "−4.0", "2 条餐饮低分差评扣分"]],
        "scenario": "总体可控，需关注餐饮口味稳定性。",
    },
    "complaints": [
        {
            "rid": "R1",
            "tier": "低分差评",
            "date": "2026-10-25",
            "platform": "携程",
            "ship": "凯歌",
            "rating": 2.5,
            "topic": "餐饮",
            "point": "餐食千篇一律，又咸又辣又油腻",
            "text": "完整原文：坐了凯歌号，四天餐食千篇一律，又咸又辣又油腻，老人孩子吃不惯。",
            "reply": "感谢您的反馈，我们已同步厨师团队调整清淡菜品比例。",
            "section": "3.1",
            "deduct": True,
        },
        {
            "rid": "R3",
            "tier": "社媒负面",
            "date": "2026-12-16",
            "platform": "小红书",
            "ship": "远航",
            "rating": None,
            "topic": "餐饮",
            "point": "自助餐补菜偏慢，晚餐排队久",
            "text": "完整原文：远航号晚上自助餐热门菜补得很慢，排了二十分钟队。",
            "reply": "",
            "section": "3.1",
            "deduct": False,
        },
    ],
    "topics": [
        {
            "name": "欧洲河轮与比价",
            "tendency": "分化",
            "count": 9,
            "platforms": {"微信公众号": 6, "视频号": 3},
            "summary": "游客将世纪欧洲河轮与维京游轮对比，关注含餐与岸上行程性价比。",
            "judgement": "价格敏感客群更看重透明报价，建议销售口径突出全包权益。",
            "quotes": [
                {"text": "同样十天莱茵河行程，世纪比某竞品便宜近三成，但岸上自费项目要提前问清。", "source": "微信公众号·普通用户，12-16"},
            ],
        },
    ],
    "questions": [
        {"label": "儿童登船", "text": "世纪游轮接待儿童吗？多大可以登船", "source": "微信公众号·普通用户，12-16"},
    ],
    "events": [
        {
            "section": "3.1",
            "title": "远航、凯歌餐饮口味与补菜节奏反馈",
            "kind": "事件",
            "rids": ["R1", "R3"],
            "deduct": True,
            "summary": "本周凯歌与远航分别在携程和小红书收到餐饮相关不满，涉及口味偏重与补菜慢。",
            "judge": "属于可立即整改的船上服务体验问题，建议餐饮部复核菜单与高峰补餐机制。",
        },
    ],
}

LEGACY_WEEKLY = {
    "week": ["2026-12-07", "2026-12-13"],
    "generated_at": "2026-12-14T09:01:00+08:00",
    "total": 94,
    "issues": [
        {"title": "码头接驳车候车指引不清", "kind": "提示", "deduct": False},
        {"title": "客房隔音个别反馈", "kind": "事件", "deduct": True},
    ],
}


class WeeklyArchiveTests(unittest.TestCase):
    def setUp(self):
        self.old_root = os.environ.get("CRUISE_ROOT")
        self.root = tempfile.mkdtemp(prefix="cruise-weekly-")
        os.environ["CRUISE_ROOT"] = self.root
        wdir = os.path.join(self.root, "sentinel", "data", "weekly")
        os.makedirs(wdir, exist_ok=True)
        with open(os.path.join(wdir, "2026-12-20.json"), "w", encoding="utf-8") as fh:
            json.dump(SAMPLE_WEEKLY, fh, ensure_ascii=False)
        with open(os.path.join(wdir, "2026-12-13.json"), "w", encoding="utf-8") as fh:
            json.dump(LEGACY_WEEKLY, fh, ensure_ascii=False)
        import cruise_mcp
        self.m = cruise_mcp

    def tearDown(self):
        if self.old_root is None:
            os.environ.pop("CRUISE_ROOT", None)
        else:
            os.environ["CRUISE_ROOT"] = self.old_root
        shutil.rmtree(self.root, ignore_errors=True)

    def test_brief_weekly_reads_latest_archive(self):
        # 没有 briefs.py 也能正常读存档，绝不触发重新生成
        r = self.m.t_brief("weekly")
        self.assertEqual(r["kind"], "weekly")
        self.assertEqual(r["week"], ["2026-12-14", "2026-12-20"])
        self.assertEqual(r["docx"], SAMPLE_WEEKLY["docx"])
        self.assertEqual(r["generated_at"], "2026-12-21T09:03:00+08:00")
        self.assertIn("**总体判断**：本周舆情整体平稳", r["md"])
        self.assertIn("**竞品**：长江探索本周无重大风险事件。", r["md"])
        self.assertIn("R1｜2026-10-25 携程·凯歌 2.5分｜餐饮：餐食千篇一律，又咸又辣又油腻", r["md"])
        self.assertIn("R3｜2026-12-16 小红书·远航｜餐饮：自助餐补菜偏慢，晚餐排队久", r["md"])

    def test_brief_weekly_asof_and_legacy_fallback(self):
        # 传周中日期也能命中对应周（2026-12-16 为周三 -> 2026-12-20.json）
        mid = self.m.t_brief("weekly", asof="2026-12-16")
        self.assertEqual(mid["week"], ["2026-12-14", "2026-12-20"])
        # 老格式无 abstract 时退回列出 issues 标题
        old = self.m.t_brief("weekly", asof="2026-12-13")
        self.assertEqual(old["week"], ["2026-12-07", "2026-12-13"])
        self.assertEqual(old["docx"], "")
        self.assertIn("码头接驳车候车指引不清", old["md"])
        self.assertIn("客房隔音个别反馈", old["md"])

    def test_brief_weekly_missing(self):
        r = self.m.t_brief("weekly", asof="2026-12-27")
        self.assertIn("missing", r)
        self.assertIn("该周周报尚未生成", r["note"])
        self.assertIn("2026-12-20", r.get("available_weeks", []))

        empty_root = tempfile.mkdtemp(prefix="cruise-empty-")
        try:
            os.environ["CRUISE_ROOT"] = empty_root
            r2 = self.m.t_brief("weekly")
            self.assertIn("missing", r2)
            self.assertIn("该周周报尚未生成", r2["note"])
        finally:
            os.environ["CRUISE_ROOT"] = self.root
            shutil.rmtree(empty_root, ignore_errors=True)

    def test_weekly_detail_by_rid(self):
        r = self.m.t_weekly_detail(rid="R1")
        self.assertTrue(r["found"])
        self.assertEqual(r["week"], ["2026-12-14", "2026-12-20"])
        self.assertEqual(r["complaint"]["rid"], "R1")
        self.assertIn("老人孩子吃不惯", r["complaint"]["text"])
        self.assertEqual(r["complaint"]["reply"], SAMPLE_WEEKLY["complaints"][0]["reply"])
        self.assertEqual(r["event"]["section"], "3.1")
        # 大小写不敏感
        r3 = self.m.t_weekly_detail(rid="r3")
        self.assertTrue(r3["found"])
        self.assertEqual(r3["complaint"]["ship"], "远航")
        # 不存在的编号
        miss = self.m.t_weekly_detail(rid="R99")
        self.assertFalse(miss["found"])
        self.assertEqual(miss["available_rids"], ["R1", "R3"])

    def test_weekly_detail_by_topic(self):
        r = self.m.t_weekly_detail(topic="欧洲河轮")
        self.assertTrue(r["found"])
        self.assertEqual(r["matched"], 1)
        t = r["topics"][0]
        self.assertEqual(t["name"], "欧洲河轮与比价")
        self.assertIn("维京游轮", t["summary"])
        self.assertIn("全包权益", t["judgement"])
        self.assertEqual(len(t["quotes"]), 1)
        # 近似说法也能模糊匹配
        r2 = self.m.t_weekly_detail(topic="欧洲河轮价格")
        self.assertTrue(r2["found"])
        self.assertEqual(r2["topics"][0]["name"], "欧洲河轮与比价")
        # 匹配不到
        miss = self.m.t_weekly_detail(topic="南极探险")
        self.assertFalse(miss["found"])
        self.assertEqual(miss["available_topics"], ["欧洲河轮与比价"])

    def test_weekly_detail_by_section(self):
        r = self.m.t_weekly_detail(section="3.1")
        self.assertTrue(r["found"])
        self.assertEqual(r["event"]["section"], "3.1")
        self.assertIn("餐饮口味", r["event"]["title"])
        self.assertIn("复核菜单", r["event"]["judge"])
        self.assertEqual([c["rid"] for c in r["related_complaints"]], ["R1", "R3"])
        # 带中文后缀也能匹配
        r2 = self.m.t_weekly_detail(section="3.1节")
        self.assertTrue(r2["found"])
        self.assertEqual(r2["event"]["section"], "3.1")
        # 找不到
        miss = self.m.t_weekly_detail(section="9.9")
        self.assertFalse(miss["found"])
        self.assertEqual(miss["available_sections"][0]["section"], "3.1")

    def test_weekly_detail_toc_and_tolerance(self):
        r = self.m.t_weekly_detail()
        self.assertEqual(r["week"], ["2026-12-14", "2026-12-20"])
        self.assertEqual(r["score"]["total"], 88)
        self.assertEqual(r["score"]["prev"], 94)
        self.assertEqual([c["rid"] for c in r["complaints"]], ["R1", "R3"])
        self.assertNotIn("text", r["complaints"][0])
        self.assertEqual([t["name"] for t in r["topics"]], ["欧洲河轮与比价"])
        self.assertEqual([e["section"] for e in r["events"]], ["3.1"])
        self.assertEqual(len(r["questions"]), 1)

        # 指定不存在的周
        miss = self.m.t_weekly_detail(week="2026-12-27")
        self.assertIn("missing", miss)
        self.assertIn("该周周报尚未生成", miss["note"])

        # 极简/缺字段存档容错
        sparse_path = os.path.join(self.root, "sentinel", "data", "weekly", "2026-12-06.json")
        with open(sparse_path, "w", encoding="utf-8") as fh:
            json.dump({"total": 90}, fh)
        b = self.m.t_brief("weekly", asof="2026-12-06")
        self.assertEqual(b["week"], ["2026-11-30", "2026-12-06"])
        self.assertEqual(b["docx"], "")
        d = self.m.t_weekly_detail(week="2026-12-06")
        self.assertEqual(d["score"]["total"], 90)
        self.assertEqual(d["complaints"], [])
        self.assertEqual(d["topics"], [])
        self.assertEqual(d["events"], [])


if __name__ == "__main__":
    unittest.main()
