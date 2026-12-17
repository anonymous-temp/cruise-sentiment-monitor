#!/usr/bin/env python3
"""汇总 dsh 会话日志里的模型用量：python3 usage.py <sessions 目录或某个 session.v4.jsonl.zstd> [--since ISO时间]
dsh 0.3 的会话日志是 zstd 压缩的 JSONL；每次模型调用落一条 assistant/message 事件，用量在其中的 usage 对象
（data.usage：inputTokens / cacheReadTokens / outputTokens），模型在 data.message.source.model。"""
import glob, json, os, re, subprocess, sys

def files(p):
    return [p] if os.path.isfile(p) else glob.glob(os.path.join(p, "**", "session.v4.jsonl.zstd"), recursive=True)

def find_usage(obj):
    """第一个带 inputTokens 的 usage 对象（同一条消息里 usage 可能出现两次，只取一次）。"""
    stack = [obj]
    while stack:
        x = stack.pop(0)
        if isinstance(x, dict):
            u = x.get("usage")
            if isinstance(u, dict) and "inputTokens" in u:
                return u
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)
    return None


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.environ.get("DSH_HOME", "/srv/cruise-monitor/dsh-home"), "sessions")
    tot = dict(calls=0, inputTokens=0, cacheReadTokens=0, outputTokens=0)
    models = {}
    for f in files(root):
        raw = subprocess.run(["zstd", "-dc", f], capture_output=True).stdout.decode("utf-8", "replace")
        for line in raw.splitlines():
            if '"usage"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("type") != "assistant/message":
                continue
            data = e.get("data") or {}
            msg = data.get("message") or {}
            u = data.get("usage") if isinstance(data.get("usage"), dict) else find_usage(data)
            if not u:
                continue
            tot["calls"] += 1
            for k in ("inputTokens", "cacheReadTokens", "outputTokens"):
                tot[k] += int(u.get(k) or 0)
            m = (msg.get("source") or {}).get("model") or "?"
            models[m] = models.get(m, 0) + 1
    print("usage " + json.dumps(dict(tot, sessions=len(files(root)), models=models), ensure_ascii=False))

if __name__ == "__main__":
    main()
