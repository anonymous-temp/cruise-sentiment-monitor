#!/usr/bin/env bash
# 前台运行 dsh（cruise profile + 本仓库配置层），只监听 127.0.0.1:$DSH_PORT。
# systemd --user 单元直接用它；手工后台运行用 start.sh。持有 $CM_RUN/assistant.lock，保证单实例。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/env.sh"
ASSISTANT="$(cd "$HERE/.." && pwd)"
cm_load_secrets
: "${DEEPSEEK_API_KEY:?assistant.env 里没有 DEEPSEEK_API_KEY}"
export CRUISE_ASSISTANT="$ASSISTANT" CM_ROOT
export CRUISE_PYTHON="${CRUISE_PYTHON:-$( [ -x "$CM_ROOT/venv/bin/python" ] && echo "$CM_ROOT/venv/bin/python" || echo /usr/bin/python3 )}"
export NODE_OPTIONS="${NODE_OPTIONS:---max-old-space-size=1536}"
export DSH_TELEMETRY_MODE="${DSH_TELEMETRY_MODE:-FEEDBACK_ONLY}"
mkdir -p "$CM_RUN" "$CM_LOGS" "$DSH_HOME/workdir"
exec 9>"$CM_RUN/assistant.lock"
if ! flock -n 9; then
  echo "另一个助手实例正在运行（$CM_RUN/assistant.lock 被占用）" >&2
  exit 1
fi
echo $$ > "$CM_RUN/assistant.pid"
cd "$DSH_HOME/workdir"
# dsh 启动时打印带登录 Token 的网址：Token 只写进 $CM_RUN/web-url（600），日志里替换成 <redacted>
umask 077
exec > >(awk -v f="$CM_RUN/web-url" '/https?:\/\/[^ ]*[?&]token=/ { print > f; fflush(f); close(f); gsub(/token=[A-Za-z0-9_-]+/, "token=<redacted>") } { print; fflush() }') 2>&1
umask 022
exec dsh --profile "$DSH_PROFILE" --patch "$ASSISTANT/dsh/cruise.patch.yml" --patch "$ASSISTANT/dsh/cruise-im.patch.yml" \
  ${CM_EXTRA_PATCH:+--patch "$CM_EXTRA_PATCH"} --host 127.0.0.1 --port "$DSH_PORT" --no-open
