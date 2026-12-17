#!/usr/bin/env bash
# 不经过 IM，直接用助手预设问一个问题（headless：一次性运行、不开端口），用于部署后自测。
# 用法：ask.sh [--json] "最近7天世纪游轮有几条负面？"
#   CRUISE_ROOT=/path/to/test-root ask.sh ...   用测试数据（见 mcp/fixture.py）
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/env.sh"
ASSISTANT="$(cd "$HERE/.." && pwd)"
cm_load_secrets
: "${DEEPSEEK_API_KEY:?assistant.env 里没有 DEEPSEEK_API_KEY}"
export CRUISE_ASSISTANT="$ASSISTANT" CM_ROOT
export CRUISE_PYTHON="${CRUISE_PYTHON:-$( [ -x "$CM_ROOT/venv/bin/python" ] && echo "$CM_ROOT/venv/bin/python" || echo /usr/bin/python3 )}"
export NODE_OPTIONS="${NODE_OPTIONS:---max-old-space-size=1024}"
P="$DSH_PROFILE-ask"
[ -f "$DSH_HOME/profiles/$P/package.json" ] || dsh --profile "$P" --from-default-profile headless --dump-default-config > /dev/null
mkdir -p "$DSH_HOME/workdir"; cd "$DSH_HOME/workdir"
exec dsh --profile "$P" --patch "$ASSISTANT/dsh/cruise.patch.yml" --patch "$ASSISTANT/dsh/ask.patch.yml" \
  --permission-mode read-only --approval-policy never "$@"
