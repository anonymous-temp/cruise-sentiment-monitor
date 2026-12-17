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
                         "hotlist_hits", "index_trend", "ota_snapshot", "brief"} <= names)
        data = json.loads(out[3]["result"]["content"][0]["text"])
        self.assertEqual(data["sentiment"]["负面"], 3)
        self.assertTrue(out[4]["result"]["isError"])
        self.assertEqual(out[5]["error"]["code"], -32602)
        self.assertEqual(out[6]["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
