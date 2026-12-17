#!/usr/bin/env python3
"""不经过大模型、确定性地把 markdown 或文件发到企业微信（给定时推送用；sentinel/push.py 可把它当一个渠道）。

走官方 dsh-wecom 插件带的 wecom-cli（与 dsh 里的企业微信智能机器人是同一个机器人），HTTPS 接口，不占用长连接，
所以助手在线时也能发。前提：wecom-cli 已绑定机器人（dsh 插件页扫码，或 bin/wecom_bind_cli.sh 用 BotID/Secret 绑定），
且目标会话最近和机器人说过话（官方限制：只能发给授权人本人，或机器人最近有消息往来的单聊/群聊）。

用法：
  wecom_send.py --to me                 --markdown-file brief.md
  wecom_send.py --to "name:舆情值班群"    --markdown "**晨报**已生成"
  wecom_send.py --to "chat:<chat_id>"    --file /path/周报.docx
  wecom_send.py --list                   # 列出当前可发送的会话（名称、类型、最后消息时间；不打印 id）
退出码：0 成功；2 wecom-cli 不可用或未授权；3 找不到目标会话；4 发送失败；5 参数错误。
输出：一行 JSON（ok/target/sent），不含 chat_id、media_id 等内部 id。
"""
import argparse
import glob
import json
import os
import subprocess
import sys

MAX_BYTES = 20000


def cli_path():
    if os.environ.get("WECOM_CLI"):
        return os.environ["WECOM_CLI"]
    home = os.environ.get("DSH_HOME", "/srv/cruise-monitor/dsh-home")
    hits = glob.glob(os.path.join(home, "profiles", "*", "node_modules", "@wecom", "cli-linux-*", "bin", "wecom-cli"))
    return hits[0] if hits else "wecom-cli"


def env():
    e = dict(os.environ)
    e.setdefault("WECOM_CLI_CONFIG_DIR", os.path.join(os.environ.get("DSH_HOME", "/srv/cruise-monitor/dsh-home"), "wecom-cli"))
    return e


class SendError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


def run(args, timeout=60):
    try:
        p = subprocess.run([cli_path()] + args, capture_output=True, text=True, timeout=timeout, env=env())
    except OSError as e:
        raise SendError(2, f"wecom-cli 不能运行（{e.strerror}）：先装 dsh-wecom 插件，或设置 WECOM_CLI")
    except subprocess.TimeoutExpired:
        raise SendError(4, f"wecom-cli {' '.join(args[:3])} 超时")
    return p


def run_json(args, timeout=60):
    p = run(args, timeout)
    out = p.stdout.strip()
    start = min([i for i in (out.find("{"), out.find("[")) if i >= 0], default=-1)
    data = None
    if start >= 0:
        try:
            data = json.loads(out[start:])
        except ValueError:
            data = None
    if p.returncode != 0 or data is None or (isinstance(data, dict) and data.get("errcode") not in (None, 0)):
        msg = (data or {}).get("errmsg") if isinstance(data, dict) else None
        raise SendError(4, f"wecom-cli {' '.join(args[:3])} 失败：{msg or (p.stderr.strip().splitlines() or [out or 'exit %d' % p.returncode])[-1][:200]}")
    return data


def ensure_authorized():
    p = run(["auth", "show", "--status"], timeout=30)
    if p.stdout.strip() != "authorized":
        raise SendError(2, "wecom-cli 未授权：在 dsh 插件页“企业微信”扫码绑定机器人，或运行 bin/wecom_bind_cli.sh")


def sessions():
    d = run_json(["message", "aibot", "sessions", "list"])
    return d.get("sessions") or []


def resolve(to):
    if to == "me":
        d = run_json(["identity", "whoami"])
        for k in ("userid", "user_id", "chat_id"):
            v = d.get(k) or (d.get("user") or {}).get(k) if isinstance(d, dict) else None
            if v:
                return v, "授权人本人"
        raise SendError(3, "identity whoami 没有返回授权人 userid")
    if to.startswith("chat:"):
        return to[5:], "指定会话"
    name = to[5:] if to.startswith("name:") else to
    hits = [s for s in sessions() if s.get("chat_name") == name]
    if len(hits) != 1:
        raise SendError(3, f"在最近会话里{'没有' if not hits else '有多个'}叫“{name}”的会话（机器人只能发给最近有往来的会话）")
    return hits[0]["chat_id"], name


def split_md(text):
    parts, cur = [], ""
    for para in text.split("\n\n"):
        cand = (cur + "\n\n" + para) if cur else para
        if len(cand.encode("utf-8")) <= MAX_BYTES:
            cur = cand
            continue
        if cur:
            parts.append(cur)
        while len(para.encode("utf-8")) > MAX_BYTES:
            cut = len(para)
            while len(para[:cut].encode("utf-8")) > MAX_BYTES:
                cut = int(cut * 0.9)
            parts.append(para[:cut]); para = para[cut:]
        cur = para
    if cur.strip():
        parts.append(cur)
    return parts


def send_markdown(chat_id, text):
    n = 0
    for piece in split_md(text):
        run_json(["message", "aibot", "send", "--json", json.dumps({"chat_id": chat_id, "msg_type": "markdown", "markdown": {"content": piece}}, ensure_ascii=False)])
        n += 1
    return n


def send_file(chat_id, path):
    if not os.path.isfile(path):
        raise SendError(5, f"文件不存在：{path}")
    up = run_json(["media", "upload", "--json", json.dumps({"file_path": os.path.abspath(path)}, ensure_ascii=False)], timeout=300)
    mtype, media_id = up.get("type") or "file", up.get("media_id")
    if not media_id:
        raise SendError(4, "上传没有返回 media_id")
    run_json(["message", "aibot", "send", "--json", json.dumps({"chat_id": chat_id, "msg_type": mtype, mtype: {"media_id": media_id}})])
    return mtype


def main(argv=None):
    ap = argparse.ArgumentParser(description="把 markdown / 文件发到企业微信（wecom-cli，智能机器人）")
    ap.add_argument("--to", help="me | name:<会话名> | chat:<chat_id>")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--markdown"); g.add_argument("--markdown-file"); g.add_argument("--file")
    ap.add_argument("--list", action="store_true", help="列出可发送的会话")
    ap.add_argument("--dry-run", action="store_true", help="只解析目标，不发送")
    a = ap.parse_args(argv)
    try:
        ensure_authorized()
        if a.list:
            print(json.dumps({"ok": True, "sessions": [{k: s.get(k) for k in ("chat_name", "chat_type", "last_msg_time")} for s in sessions()]}, ensure_ascii=False))
            return 0
        if not a.to or not (a.markdown or a.markdown_file or a.file):
            raise SendError(5, "需要 --to 和 --markdown / --markdown-file / --file 之一")
        chat_id, label = resolve(a.to)
        if a.dry_run:
            print(json.dumps({"ok": True, "target": label, "dry_run": True}, ensure_ascii=False)); return 0
        if a.file:
            sent = {"file": send_file(chat_id, a.file)}
        else:
            text = a.markdown if a.markdown is not None else open(a.markdown_file, encoding="utf-8").read()
            sent = {"markdown_parts": send_markdown(chat_id, text)}
        print(json.dumps({"ok": True, "target": label, "sent": sent}, ensure_ascii=False))
        return 0
    except SendError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return e.code


if __name__ == "__main__":
    sys.exit(main())
