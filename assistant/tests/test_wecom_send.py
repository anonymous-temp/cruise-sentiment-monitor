"""wecom_send.py 对 wecom-cli 的调用序列（用一个假的 wecom-cli 记录参数并回放固定 JSON）。
运行：python3 -m unittest discover -s assistant/tests -v"""
import json, os, subprocess, sys, tempfile, textwrap, unittest

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "wecom_send.py")
FAKE = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, sys
    a = sys.argv[1:]
    open(os.environ["FAKE_LOG"], "a").write(json.dumps(a, ensure_ascii=False) + "\n")
    st = os.environ.get("FAKE_STATUS", "authorized")
    if a[:2] == ["auth", "show"]: print(st); sys.exit(0)
    if a[:4] == ["message", "aibot", "sessions", "list"]:
        print(json.dumps({"errcode": 0, "sessions": [{"chat_id": "wrG1", "chat_name": "舆情值班群", "chat_type": "group", "last_msg_time": "2026-12-15 09:00:00"},
                                                    {"chat_id": "u_zs", "chat_name": "张三", "chat_type": "single", "last_msg_time": "2026-12-14 09:00:00"}], "sessions_count": 2}, ensure_ascii=False)); sys.exit(0)
    if a[:2] == ["identity", "whoami"]: print(json.dumps({"errcode": 0, "userid": "owner1"})); sys.exit(0)
    if a[:2] == ["media", "upload"]: print(json.dumps({"errcode": 0, "type": "file", "media_id": "M1", "created_at": "x"})); sys.exit(0)
    if a[:3] == ["message", "aibot", "send"]:
        body = json.loads(a[4])
        if os.environ.get("FAKE_FAIL"): print(json.dumps({"errcode": 45009, "errmsg": "api freq out of limit"})); sys.exit(1)
        print(json.dumps({"errcode": 0, "errmsg": "ok"})); sys.exit(0)
    print("unknown", a, file=sys.stderr); sys.exit(9)
''').lstrip()


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.fake = os.path.join(self.d, "wecom-cli"); open(self.fake, "w").write(FAKE); os.chmod(self.fake, 0o755)
        self.log = os.path.join(self.d, "calls.jsonl")
        self.env = dict(os.environ, WECOM_CLI=self.fake, FAKE_LOG=self.log, DSH_HOME=self.d)

    def run_send(self, *args, **env):
        p = subprocess.run([sys.executable, BIN, *args], capture_output=True, text=True, env=dict(self.env, **env), timeout=30)
        return p.returncode, json.loads(p.stdout.strip().splitlines()[-1])

    def calls(self):
        return [json.loads(l) for l in open(self.log)] if os.path.exists(self.log) else []

    def test_markdown_by_name(self):
        rc, out = self.run_send("--to", "name:舆情值班群", "--markdown", "**晨报**")
        self.assertEqual((rc, out["ok"], out["target"]), (0, True, "舆情值班群"))
        send = [c for c in self.calls() if c[:3] == ["message", "aibot", "send"]][0]
        self.assertEqual(json.loads(send[4]), {"chat_id": "wrG1", "msg_type": "markdown", "markdown": {"content": "**晨报**"}})
        self.assertNotIn("wrG1", json.dumps(out))            # 输出不带内部 id

    def test_long_markdown_is_split(self):
        text = "\n\n".join(["段落" * 2000] * 4)                # 每段 12000 字节
        rc, out = self.run_send("--to", "me", "--markdown", text)
        self.assertEqual(rc, 0); self.assertEqual(out["sent"]["markdown_parts"], 4)

    def test_file(self):
        f = os.path.join(self.d, "周报.docx"); open(f, "wb").write(b"x" * 100)
        rc, out = self.run_send("--to", "chat:u_zs", "--file", f)
        self.assertEqual((rc, out["sent"]["file"]), (0, "file"))
        send = [c for c in self.calls() if c[:3] == ["message", "aibot", "send"]][0]
        self.assertEqual(json.loads(send[4]), {"chat_id": "u_zs", "msg_type": "file", "file": {"media_id": "M1"}})

    def test_errors(self):
        self.assertEqual(self.run_send("--to", "me", "--markdown", "x", FAKE_STATUS="unauthorized")[0], 2)
        self.assertEqual(self.run_send("--to", "name:不存在的群", "--markdown", "x")[0], 3)
        rc, out = self.run_send("--to", "me", "--markdown", "x", FAKE_FAIL="1")
        self.assertEqual(rc, 4); self.assertIn("freq", out["error"])
        rc, out = self.run_send("--list")
        self.assertEqual(rc, 0); self.assertEqual(out["sessions"][0], {"chat_name": "舆情值班群", "chat_type": "group", "last_msg_time": "2026-12-15 09:00:00"})


if __name__ == "__main__":
    unittest.main()
