#!/usr/bin/env bash
# 后台启动助手（setsid nohup，脱离会话，日志追加到 $CM_LOGS/assistant.log）。已在运行则什么也不做。
# 若已安装 systemd --user 单元（install_service.sh），本脚本改为 systemctl --user start，避免两套管理同时起进程。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/env.sh"
mkdir -p "$CM_LOGS" "$CM_RUN"; chmod 700 "$CM_LOGS"
if [ -f "$CM_RUN/assistant.pid" ] && kill -0 "$(cat "$CM_RUN/assistant.pid")" 2>/dev/null; then
  echo "已在运行：pid $(cat "$CM_RUN/assistant.pid")"; exit 0
fi
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
if [ -z "${CM_NO_SYSTEMD:-}" ] && command -v systemctl >/dev/null && systemctl --user is-enabled --quiet cruise-assistant.service 2>/dev/null; then
  systemctl --user start cruise-assistant.service
  echo "已通过 systemd --user 启动 cruise-assistant.service（日志 $CM_LOGS/assistant.log）"; exit 0
fi
setsid nohup "$HERE/run.sh" </dev/null >> "$CM_LOGS/assistant.log" 2>&1 &
for _ in $(seq 1 60); do
  sleep 1
  code="$(curl -s -o /dev/null -m 2 -w '%{http_code}' "http://127.0.0.1:$DSH_PORT/" 2>/dev/null || true)"
  if [ -n "$code" ] && [ "$code" != "000" ]; then
    echo "助手已启动：pid $(cat "$CM_RUN/assistant.pid" 2>/dev/null)，http://127.0.0.1:$DSH_PORT/ ；日志 $CM_LOGS/assistant.log"; exit 0
  fi
done
echo "60 秒内没有起来，看日志（已去掉 Token）："; tail -30 "$CM_LOGS/assistant.log" | sed -E 's/token=[A-Za-z0-9_-]+/token=<redacted>/g'; exit 1
