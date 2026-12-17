#!/usr/bin/env bash
# 助手运行状况：进程 / 端口 / systemd 单元 / 企业微信长连接与机器人（从日志看）/ wecom-cli 授权 / 白名单人数。不打印任何密钥。
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/env.sh"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
echo "systemd 单元：$(systemctl --user is-active cruise-assistant.service 2>/dev/null || echo 未安装)"
PID="$(cat "$CM_RUN/assistant.pid" 2>/dev/null || true)"
if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
  echo "进程：pid $PID，RSS $(($(ps -o rss= -p "$PID") / 1024)) MB，已运行 $(ps -o etime= -p "$PID" | tr -d ' ')"
else echo "进程：未运行"; fi
echo "端口：$(ss -ltn 2>/dev/null | grep -q "127.0.0.1:$DSH_PORT " && echo "127.0.0.1:$DSH_PORT 在监听" || echo "$DSH_PORT 未监听")"
echo "MCP 子进程：$(pgrep -f "assistant/mcp/cruise_mcp.py" | wc -l) 个"
W="$(ls "$DSH_HOME"/profiles/"$DSH_PROFILE"/node_modules/@wecom/cli-linux-*/bin/wecom-cli 2>/dev/null | head -1)"
[ -x "$W" ] && echo "wecom-cli（发消息通道）：$("$W" auth show --status 2>/dev/null)"
python3 - "$CM_ROOT/assistant-access.json" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1])); print(f"白名单：{len(d.get('users', []))} 人，{len(d.get('chats', []))} 个群")
except Exception as e: print("白名单：读取失败", e)
PY
echo "最近日志："; tail -5 "$CM_LOGS/assistant.log" 2>/dev/null | sed -E 's/token=[A-Za-z0-9_-]+/token=<redacted>/g'
