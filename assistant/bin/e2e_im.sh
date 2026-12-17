#!/usr/bin/env bash
# IM 端到端自测（不需要企业微信凭据）：另起一个临时 dsh 实例（独立 DSH_HOME、端口 18921），
# 它的 wecom 机器人连到本机的企业微信长连接模拟服务；模拟服务推三条消息（放行单聊 / 未放行 / 群 @），
# 真实的 Agent（cruise-analyst 预设 + MCP 只读工具 + DeepSeek）经 IM 宿主 → 本插件把答案回到模拟服务。
# 数据用合成夹具（mcp/fixture.py）。结束后删除临时目录（KEEP=1 保留）。会消耗少量 DeepSeek token。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/env.sh"
ASSISTANT="$(cd "$HERE/.." && pwd)"
E2E="$CM_ROOT/dsh-home/e2e"; MOCK_PORT=18929
rm -rf "$E2E"; mkdir -p "$E2E"
python3 "$ASSISTANT/mcp/fixture.py" "$E2E/fixture" > /dev/null
printf '{"users":["zhangsan"],"chats":["wrGROUP1"]}\n' > "$E2E/access.json"
printf -- "- insert:\n    - id: e2e-probe\n      name: '%s'\n" "$ASSISTANT/wecom-im/test/e2e-probe.js" > "$E2E/e2e.patch.yml"
export DSH_HOME="$E2E/home" DSH_PORT=18921
mkdir -p "$DSH_HOME"
"$HERE/setup_profile.sh" > "$E2E/setup.log" 2>&1 || { tail -20 "$E2E/setup.log"; exit 1; }
node "$ASSISTANT/wecom-im/test/e2e-mock.js" "$MOCK_PORT" > "$E2E/mock.log" 2>&1 &
MOCK=$!
sleep 1
WECOM_WS_URL="ws://127.0.0.1:$MOCK_PORT" WECOM_BOT_ID=bot-test WECOM_BOT_SECRET=secret-test WECOM_BOT_NAME=舆情助手 \
CRUISE_ACCESS_FILE="$E2E/access.json" CRUISE_ROOT="$E2E/fixture" CM_EXTRA_PATCH="$E2E/e2e.patch.yml" \
  setsid "$HERE/run.sh" > "$E2E/dsh.log" 2>&1 < /dev/null &
DSH=$!
rc=0; wait "$MOCK" || rc=$?
kill -TERM -- -"$DSH" 2>/dev/null || kill -TERM "$DSH" 2>/dev/null || true
sleep 3
OUT="$CM_LOGS/e2e-im-$(date +%Y%m%d-%H%M%S).log"
{ grep -m1 "\[e2e-probe\]" "$E2E/dsh.log" || true; cat "$E2E/mock.log"; } | sed -E 's/token=[A-Za-z0-9_-]+/token=<redacted>/g' > "$OUT"
# 本次 Agent 的 token 用量（会话日志里的 usage 求和）
python3 "$HERE/usage.py" "$DSH_HOME/sessions" >> "$OUT" 2>/dev/null || true
grep -m1 "\[e2e-probe\]" "$OUT" || true
grep "\[mock\] RESULT\|^usage" "$OUT" || tail -20 "$OUT"
echo "mock exit=$rc；完整记录 $OUT"
[ "${KEEP:-0}" = 1 ] || rm -rf "$E2E"
exit $rc
