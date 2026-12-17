#!/usr/bin/env bash
# 不扫码，用 assistant.env 里的 WECOM_BOT_ID / WECOM_BOT_SECRET 给 wecom-cli 绑定“同一个”企业微信智能机器人，
# 供 wecom_send.py 和 dsh 里的 wecom 技能发消息。也可以改在 dsh 插件页“企业微信”里扫码绑定（二选一）。
# 注意：wecom-cli 只能用命令行参数接收 Secret（隐藏参数 --bot-id/--secret，要求 stderr 不是终端），
# 命令运行的一两秒内，本机其他用户可能在 ps 里看到它；介意就用扫码方式。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/env.sh"
cm_load_secrets
: "${WECOM_BOT_ID:?assistant.env 里没有 WECOM_BOT_ID}"; : "${WECOM_BOT_SECRET:?assistant.env 里没有 WECOM_BOT_SECRET}"
W="$(ls "$DSH_HOME"/profiles/"$DSH_PROFILE"/node_modules/@wecom/cli-linux-*/bin/wecom-cli 2>/dev/null | head -1)"
[ -x "$W" ] || { echo "找不到 wecom-cli：先运行 setup_profile.sh"; exit 2; }
mkdir -p "$WECOM_CLI_CONFIG_DIR"; chmod 700 "$WECOM_CLI_CONFIG_DIR"
if "$W" auth init --bot-id "$WECOM_BOT_ID" --secret "$WECOM_BOT_SECRET" > /dev/null 2> "$CM_RUN/wecom-bind.err" < /dev/null; then
  "$W" auth show | sed -n '1,2p'
else
  echo "绑定失败（退出码 $?）："; sed -E 's/[A-Za-z0-9_-]{24,}/<redacted>/g' "$CM_RUN/wecom-bind.err" | tail -5; exit 1
fi
