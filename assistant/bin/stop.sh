#!/usr/bin/env bash
# 停止助手：systemd 单元在跑就 systemctl --user stop；否则对 start.sh 起的进程先 TERM（dsh 会有序关闭 IM 连接与会话），20 秒后仍在则 KILL。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/env.sh"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
if [ -z "${CM_NO_SYSTEMD:-}" ] && command -v systemctl >/dev/null && systemctl --user is-active --quiet cruise-assistant.service 2>/dev/null; then
  systemctl --user stop cruise-assistant.service; echo "已停止 systemd --user 单元 cruise-assistant.service"; exit 0
fi
PIDF="$CM_RUN/assistant.pid"
if [ ! -f "$PIDF" ] || ! kill -0 "$(cat "$PIDF")" 2>/dev/null; then
  echo "没有在运行"; rm -f "$PIDF"; exit 0
fi
PID="$(cat "$PIDF")"
kill -TERM "$PID"
for _ in $(seq 1 20); do
  sleep 1
  kill -0 "$PID" 2>/dev/null || { echo "已停止（pid $PID）"; rm -f "$PIDF"; exit 0; }
done
echo "20 秒未退出，强制结束"; kill -KILL "$PID" 2>/dev/null || true; rm -f "$PIDF"
