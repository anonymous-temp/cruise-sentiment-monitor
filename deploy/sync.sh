#!/usr/bin/env bash
# 在开发机上运行：把代码同步到服务器（不带数据、日志、会话）。--secrets 时另外同步本机私密配置（600 权限）。
# 用法: deploy/sync.sh [--secrets] [host]     host 缺省取环境变量 CRUISE_HOST（ssh 主机名或别名）。assistant/（dsh 助手）由 assistant/ 下自己的脚本部署，这里不动它
set -euo pipefail
SECRETS=0; [ "${1:-}" = "--secrets" ] && { SECRETS=1; shift; }
HOST="${1:-${CRUISE_HOST:?请给出服务器（参数或环境变量 CRUISE_HOST）}}"; DEST=/srv/cruise-monitor/app
cd "$(dirname "$0")/.."
rsync -az --delete \
  --exclude .git --exclude '__pycache__' --exclude '.pytest_cache' \
  --exclude 'sentinel/data/' --exclude 'sentinel/outbox/' --exclude 'sentinel/reports/' --exclude 'sentinel/logs/' \
  --exclude 'collectors/ota/data/' --exclude 'collectors/ota/outbox/' --exclude 'collectors/index/data/' --exclude 'collectors/tikhub/data/' \
  --exclude 'collectors/ext/data/' --exclude '*.local.json' --exclude 'assistant/' \
  ./ "$HOST:$DEST/"
if [ "$SECRETS" = 1 ]; then
  for f in monitor/api_docs/api_config.local.json sentinel/config/wecom.local.json collectors/ota/config/ota.local.json collectors/index/config/index.local.json; do
    [ -f "$f" ] && rsync -a --chmod=F600 "$f" "$HOST:$DEST/$f" && echo "secret synced: $f"
  done
fi
echo "synced to $HOST:$DEST"
