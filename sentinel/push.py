#!/usr/bin/env python3
"""企业微信群机器人推送（晨报 / 每日动态 / 周报 / 重大舆情）。

配置 sentinel/config/wecom.local.json（不入库）：
  {
    "webhook_url": "...",                 # 兼容旧配置：默认群（预警）
    "groups": {                            # 按用途分群；缺省时都发 webhook_url
      "alert":    "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…",   # 重大舆情（L1/L2、专项盯防、热榜命中）
      "business": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…",   # 晨报、每日动态、周报
      "ops":      "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…"    # 采集运维（登录二维码、断采）
    },
    "aibot": {"business": "name:舆情值班群", "alert": "name:舆情预警群"},   # 可选：同时经 dsh 助手绑定的企业微信智能机器人发送
    "mention_by_level": {"L1": ["@all"], "L2": []},
    "dry_run": false
  }
没有配置时不发送，消息写入 sentinel/outbox/（便于联调和留档）。
智能机器人渠道走 assistant/bin/wecom_send.py（官方 wecom-cli，与助手同一个机器人）；目标会话需最近和机器人说过话。
企业微信 markdown 单条上限 4096 字节；超长内容按段落拆成多条依次发送。
用法: python3 sentinel/push.py test --group business
"""
import argparse, datetime as dt, hashlib, json, os, re, sys

S = os.path.dirname(os.path.abspath(__file__))
OUTBOX = os.path.join(S, "outbox")
LIMIT = 3900          # 留出余量（企业微信按字节计 4096）


def cfg():
    p = os.environ.get("CRUISE_WECOM_CONFIG", os.path.join(S, "config", "wecom.local.json"))
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}


def webhook(group):
    c = cfg()
    if c.get("dry_run"):
        return ""
    return (c.get("groups") or {}).get(group) or c.get("webhook_url") or ""


def aibot_target(group):
    c = cfg()
    return "" if c.get("dry_run") else ((c.get("aibot") or {}).get(group) or "")


def plain_md(md):
    """智能机器人 markdown 不支持群机器人的 <font color> 标签：去掉标签保留文字。"""
    return re.sub(r"</?font[^>]*>", "", md)


def _aibot(target, *args):
    import subprocess
    script = os.path.join(os.path.dirname(S), "assistant", "bin", "wecom_send.py")
    if not os.path.exists(script):
        return "failed", "assistant/bin/wecom_send.py 不存在"
    try:
        r = subprocess.run([sys.executable, script, "--to", target, *args], capture_output=True, text=True, timeout=90)
    except Exception as e:
        return "failed", f"{type(e).__name__}: {e}"[:200]
    return ("sent" if r.returncode == 0 else "failed"), (r.stdout or r.stderr).strip()[-200:]


def split_md(md, limit=LIMIT):
    """按段落（空行）拆分；单段超长时按行再拆。每段都不超过 limit 字节。"""
    parts, cur = [], ""
    for block in re.split(r"\n{2,}", md.strip()):
        pieces = [block] if len(block.encode()) <= limit else block.split("\n")
        for p in pieces:
            while len(p.encode()) > limit:            # 极端长行：按字符截断
                cut = p.encode()[:limit].decode("utf-8", "ignore"); parts.append(cut); p = p[len(cut):]
            cand = (cur + "\n\n" + p) if cur else p
            if len(cand.encode()) > limit:
                parts.append(cur); cur = p
            else:
                cur = cand
    if cur: parts.append(cur)
    return parts


def _outbox(name, payload):
    os.makedirs(OUTBOX, exist_ok=True)
    p = os.path.join(OUTBOX, f"{dt.datetime.now():%Y%m%d_%H%M%S_%f}_{name}")
    if isinstance(payload, bytes):
        open(p, "wb").write(payload)
    else:
        open(p, "w", encoding="utf-8").write(payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=1))
    return p


def _post(url, payload):
    import requests
    try:
        r = requests.post(url, json=payload, timeout=20)
        j = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        ok = r.status_code == 200 and j.get("errcode") == 0
        return ("sent" if ok else "failed"), (r.text[:200] if not ok else "")
    except Exception as e:
        return "failed", f"{type(e).__name__}: {e}"[:200]


def send_markdown(md, group="business", tag="brief"):
    """发送 markdown（群机器人自动拆分；智能机器人整条发送）。返回 [(status, info)]。都未配置时写 outbox，状态 dry_run。"""
    url, tgt = webhook(group), aibot_target(group); res = []
    if url:
        res += [_post(url, {"msgtype": "markdown", "markdown": {"content": part}}) for part in split_md(md)]
    if tgt:
        res.append(_aibot(tgt, "--markdown", plain_md(md)))
    if not url and not tgt:
        res += [("dry_run", _outbox(f"{group}_{tag}_{i}.md", part)) for i, part in enumerate(split_md(md))]
    return res


def send_text(text, group="alert", mention=None):
    url, tgt = webhook(group), aibot_target(group); res = []
    if url:
        res.append(_post(url, {"msgtype": "text", "text": {"content": text[:2000], "mentioned_list": mention or []}}))
    if tgt:
        res.append(_aibot(tgt, "--markdown", text))
    return res or [("dry_run", _outbox(f"{group}_text.txt", text))]


def send_file(path, group="business"):
    """发文件：群机器人先 upload_media 拿 media_id 再发 file 消息（≤20MB）；智能机器人经 wecom_send.py --file。"""
    url, tgt = webhook(group), aibot_target(group)
    res = [_aibot(tgt, "--file", path)] if tgt else []
    if not url:
        return res or [("dry_run", _outbox("file_" + os.path.basename(path), open(path, "rb").read()))]
    m = re.search(r"key=([\w-]+)", url)
    if not m:
        return res + [("failed", "webhook 地址里没有 key")]
    import requests
    try:
        up = requests.post(f"https://qyapi.weixin.qq.com/cgi-bin/webhook/upload_media?key={m.group(1)}&type=file",
                           files={"media": (os.path.basename(path), open(path, "rb"))}, timeout=60).json()
        if up.get("errcode") != 0:
            return res + [("failed", json.dumps(up, ensure_ascii=False)[:200])]
        return res + [_post(url, {"msgtype": "file", "file": {"media_id": up["media_id"]}})]
    except Exception as e:
        return res + [("failed", f"{type(e).__name__}: {e}"[:200])]


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); sp = ap.add_subparsers(dest="cmd", required=True)
    x = sp.add_parser("test"); x.add_argument("--group", default="business")
    x = sp.add_parser("md"); x.add_argument("file"); x.add_argument("--group", default="business")
    a = ap.parse_args()
    if a.cmd == "test":
        print(send_markdown(f"**世纪游轮舆情监测**：推送测试（{a.group}，{dt.datetime.now():%Y-%m-%d %H:%M}）", a.group, "test"))
    else:
        print(send_markdown(open(a.file, encoding="utf-8").read(), a.group, "manual"))
