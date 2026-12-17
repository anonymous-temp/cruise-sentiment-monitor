#!/usr/bin/env bash
# 在服务器上把一次性长任务挂到后台（setsid，脱离 ssh 会话），日志写 $CRUISE_LOGS/<name>.log。
# 用法: deploy/bg.sh <name> <命令…>      例: deploy/bg.sh ota_first python3 collectors/ota/run_ota.py crawl --platforms tongcheng
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; source "$HERE/env.sh"
name="$1"; shift
cd "$CRUISE_ROOT"; mkdir -p "$CRUISE_LOGS"
setsid nohup "$@" </dev/null >"$CRUISE_LOGS/$name.log" 2>&1 &
echo "started $name pid=$! log=$CRUISE_LOGS/$name.log"
