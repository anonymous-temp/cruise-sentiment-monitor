#!/usr/bin/env bash
# 初始化 / 更新 dsh 的 cruise profile（幂等）：
#   1) 没有就从 dsh 自带的 web 模板建 profile；
#   2) 装固定版本的官方插件：IM 组合包（飞书/Lark、QQ）与 dsh-wecom（官方 wecom-cli + 企业微信技能）；
#   3) 装 / 更新本仓库的企业微信平台插件 assistant/wecom-im（内容有变才重装）；
#   4) 建工作目录、白名单文件模板；5) 用 --dump-config 校验整套配置能组合起来。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/env.sh"
ASSISTANT="$(cd "$HERE/.." && pwd)"
PROFILE_DIR="$DSH_HOME/profiles/$DSH_PROFILE"
export npm_config_registry="$NPM_REGISTRY"
cd "$CM_ROOT"

if [ ! -f "$PROFILE_DIR/package.json" ]; then
  echo "建 profile $DSH_PROFILE（web 模板）"
  dsh --profile "$DSH_PROFILE" --from-default-profile web --dump-default-config > /dev/null
fi

want_pkg() {  # want_pkg <name> <version>
  python3 - "$PROFILE_DIR/package.json" "$1" "$2" <<'EOF'
import json, sys
d = json.load(open(sys.argv[1]))
sys.exit(0 if d.get("dependencies", {}).get(sys.argv[2]) == sys.argv[3] else 1)
EOF
}
for p in @deepseek-ai/dsh-im-bundle @deepseek-ai/dsh-wecom; do
  if ! want_pkg "$p" "$DSH_VERSION"; then
    echo "安装 $p@$DSH_VERSION"
    dsh plugin --profile "$DSH_PROFILE" add "$p@$DSH_VERSION"
  fi
done

# 本地企业微信平台插件：pnpm 对 file: 目录依赖不会自动刷新，内容变了就先删再装
SRC="$ASSISTANT/wecom-im"
HASH="$(cd "$SRC" && find package.json src -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -c1-16)"
STAMP="$PROFILE_DIR/.wecom-im.hash"
if [ "$(cat "$STAMP" 2>/dev/null)" != "$HASH" ] || [ ! -d "$PROFILE_DIR/node_modules/@cruise/dsh-im-connector-wecom" ]; then
  echo "安装 / 更新 @cruise/dsh-im-connector-wecom（$HASH）"
  dsh plugin --profile "$DSH_PROFILE" remove @cruise/dsh-im-connector-wecom > /dev/null 2>&1 || true
  dsh plugin --profile "$DSH_PROFILE" add "file:$SRC" 2>&1 | grep -v "declares no dsh.bundle" || true
  echo "$HASH" > "$STAMP"
fi

mkdir -p "$DSH_HOME/workdir" "$WECOM_CLI_CONFIG_DIR" "$CM_LOGS" "$CM_RUN"
chmod 700 "$WECOM_CLI_CONFIG_DIR" "$CM_LOGS"
ACCESS="$CM_ROOT/assistant-access.json"
if [ ! -f "$ACCESS" ]; then
  printf '{\n  "users": [],\n  "chats": []\n}\n' > "$ACCESS"
  chmod 640 "$ACCESS"
  echo "已建空白名单 $ACCESS（谁都不放行；把业务同事的 userid 加进 users、群的 chatid 加进 chats）"
fi

# 校验：整套配置能组合（不启动）
export CRUISE_ASSISTANT="$ASSISTANT" CM_ROOT
if dsh --profile "$DSH_PROFILE" --patch "$ASSISTANT/dsh/cruise.patch.yml" --patch "$ASSISTANT/dsh/cruise-im.patch.yml" --dump-config > "$CM_RUN/dump-config.yml" 2> "$CM_RUN/dump-config.err"; then
  for id in mcp-cruise preset-cruise-analyst im-connector-wecom im-connector-lark wecom; do
    grep -q "^- id: $id\$" "$CM_RUN/dump-config.yml" || { echo "配置里缺少 $id"; exit 1; }
  done
  echo "profile $DSH_PROFILE 就绪：$(grep -c '^- id:' "$CM_RUN/dump-config.yml") 个插件行"
else
  echo "dsh --dump-config 失败："; tail -20 "$CM_RUN/dump-config.err"; exit 1
fi

# headless 问答 profile（bin/ask.sh 用；不装 IM，不开端口）
if [ ! -f "$DSH_HOME/profiles/$DSH_PROFILE-ask/package.json" ]; then
  echo "建 profile $DSH_PROFILE-ask（headless 模板）"
  dsh --profile "$DSH_PROFILE-ask" --from-default-profile headless --dump-default-config > /dev/null
fi
