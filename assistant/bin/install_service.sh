#!/usr/bin/env bash
# 安装并启用 systemd --user 单元 cruise-assistant.service（以链接方式指向仓库里的单元文件，不复制）。
# 手工用 start.sh 起的实例会先被停掉，避免两份进程抢同一个企业微信长连接。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/env.sh"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
UNIT="$(cd "$HERE/.." && pwd)/systemd/cruise-assistant.service"
mkdir -p "$CM_LOGS"; chmod 700 "$CM_LOGS"
CM_NO_SYSTEMD=1 "$HERE/stop.sh" > /dev/null || true
systemctl --user link "$UNIT"
systemctl --user daemon-reload
systemctl --user enable --now cruise-assistant.service
sleep 3
systemctl --user --no-pager --lines=0 status cruise-assistant.service | head -6
