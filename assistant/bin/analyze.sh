#!/usr/bin/env bash
# 舆情监测服务的分析引擎入口：把一个分析任务（stdin）交给 dsh headless 的 cruise-writer 预设，最终答案写到 stdout，诊断写 stderr。
# 由 sentinel/brief_writer.py 调用（晨报、每日动态、周报的全部分析与写作步骤）；也可手动：echo "任务" | analyze.sh
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/env.sh"
ASSISTANT="$(cd "$HERE/.." && pwd)"
cm_load_secrets
: "${DEEPSEEK_API_KEY:?assistant.env 里没有 DEEPSEEK_API_KEY}"
export CRUISE_ASSISTANT="$ASSISTANT" CM_ROOT
export CRUISE_PYTHON="${CRUISE_PYTHON:-$( [ -x "$CM_ROOT/venv/bin/python" ] && echo "$CM_ROOT/venv/bin/python" || echo /usr/bin/python3 )}"
export NODE_OPTIONS="${NODE_OPTIONS:---max-old-space-size=1024}"
P="$DSH_PROFILE-report"
[ -f "$DSH_HOME/profiles/$P/package.json" ] || dsh --profile "$P" --from-default-profile headless --dump-default-config > /dev/null
mkdir -p "$DSH_HOME/workdir-report"; cd "$DSH_HOME/workdir-report"
exec dsh --profile "$P" --patch "$ASSISTANT/dsh/cruise.patch.yml" --patch "$ASSISTANT/dsh/report.patch.yml" \
  --permission-mode read-only --approval-policy never -
