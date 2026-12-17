#!/usr/bin/env bash
# 打印本次进程的 Web 登录网址（含 Token，只给管理员本人用；不要贴到聊天里）。配合 ssh -L 18920:127.0.0.1:18920 使用。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/env.sh"
f="$CM_RUN/web-url"
[ -s "$f" ] || { echo "还没有登录网址：助手没在运行，或刚启动还没打印（稍等几秒再试）" >&2; exit 1; }
tail -1 "$f" | sed -E 's/^.*(https?:\/\/[^ ]+).*$/\1/'
