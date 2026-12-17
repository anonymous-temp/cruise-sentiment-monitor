# 舆情助手公共环境（被其他脚本 source；不含任何密钥）。
# 路径都可用环境变量覆盖，便于在测试机上换目录。
: "${CM_ROOT:=/srv/cruise-monitor}"
: "${NODE_VERSION:=v24.24.0}"                 # dsh 0.3 要求 Node ^24.22.3 || >=26.13.1
: "${DSH_VERSION:=0.3.0-rc.2}"                # npm dist-tag latest（0.3.0 正式版未发布）
: "${PNPM_VERSION:=10.33.0}"
: "${NPM_REGISTRY:=https://registry.npmmirror.com}"
: "${DSH_PROFILE:=cruise}"
: "${DSH_PORT:=18920}"
: "${CRUISE_ROOT:=$CM_ROOT/app}"

CM_NODE_DIR="$CM_ROOT/node"
CM_DSH_PREFIX="$CM_ROOT/dsh"
CM_LOGS="$CM_ROOT/logs"

CM_ASSISTANT="$CM_ROOT/app/assistant"
CM_ENV_FILE="$CM_ROOT/assistant.env"
export DSH_HOME="${DSH_HOME:-$CM_ROOT/dsh-home}"
CM_RUN="$DSH_HOME/run"
export CRUISE_ROOT
export PATH="$CM_DSH_PREFIX/bin:$CM_NODE_DIR/bin:$PATH"
# wecom-cli（dsh-wecom 插件带的官方 CLI）的配置与加密凭据放在私有目录，不碰 ubuntu 用户自己的 ~/.config/wecom
export WECOM_CLI_CONFIG_DIR="${WECOM_CLI_CONFIG_DIR:-$DSH_HOME/wecom-cli}"

cm_load_secrets() {
  # assistant.env：KEY=VALUE 行（DEEPSEEK_API_KEY、可选 WECOM_BOT_ID/WECOM_BOT_SECRET）。只导出，不回显。
  if [ -f "$CM_ENV_FILE" ]; then
    set -a; . "$CM_ENV_FILE"; set +a
  fi
}
