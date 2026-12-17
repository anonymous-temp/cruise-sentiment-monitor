#!/usr/bin/env bash
# 把 deploy/crontab.txt 中 BEGIN/END cruise-monitor 段写入当前用户 crontab（幂等：先删旧段再加新段；其他任务不动）。
# 用法: deploy/install_cron.sh [--remove]
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
cur="$(crontab -l 2>/dev/null | sed '/# BEGIN cruise-monitor/,/# END cruise-monitor/d' || true)"
if [ "${1:-}" = "--remove" ]; then printf '%s\n' "$cur" | crontab -; echo "removed"; exit 0; fi
block="$(sed -n '/# BEGIN cruise-monitor/,/# END cruise-monitor/p' "$HERE/crontab.txt")"
printf '%s\n%s\n' "$cur" "$block" | sed '/^$/N;/^\n$/D' | crontab -
crontab -l | sed -n '/# BEGIN cruise-monitor/,/# END cruise-monitor/p'
