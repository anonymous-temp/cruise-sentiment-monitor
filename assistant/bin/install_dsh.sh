#!/usr/bin/env bash
# 安装固定版本的 dsh 与 pnpm 到私有前缀 $CM_ROOT/dsh（不碰系统 npm 全局目录），再初始化 cruise profile。
# 幂等：版本已对就跳过安装；profile 初始化由 setup_profile.sh 负责（同样幂等）。
# 用法：install_dsh.sh [--skip-profile]
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/env.sh"

"$HERE/install_node.sh"
mkdir -p "$CM_DSH_PREFIX" "$DSH_HOME" "$CM_LOGS" "$CM_RUN"
chmod 700 "$DSH_HOME"

# npm 11 默认不跑依赖的安装脚本；这几个是 dsh 运行需要的原生模块（终端 pty、子进程、FFI、protobuf）。
ALLOW_SCRIPTS="@deepseek-ai/dsh-subprocess-local,koffi,node-pty,protobufjs"
STAMP="$CM_DSH_PREFIX/.cm-install-stamp"
WANT="dsh=$DSH_VERSION pnpm=$PNPM_VERSION node=$NODE_VERSION scripts=$ALLOW_SCRIPTS"
if [ "$(cat "$STAMP" 2>/dev/null)" != "$WANT" ] || [ ! -x "$CM_DSH_PREFIX/bin/dsh" ]; then
  echo "安装 @deepseek-ai/dsh@$DSH_VERSION pnpm@$PNPM_VERSION → $CM_DSH_PREFIX（registry $NPM_REGISTRY）"
  npm install -g --prefix "$CM_DSH_PREFIX" --registry "$NPM_REGISTRY" --no-fund --no-audit \
    --allow-scripts="$ALLOW_SCRIPTS" "@deepseek-ai/dsh@$DSH_VERSION" "pnpm@$PNPM_VERSION"
  echo "$WANT" > "$STAMP"
fi
echo "dsh $("$CM_DSH_PREFIX/bin/dsh" --version)  pnpm $("$CM_DSH_PREFIX/bin/pnpm" --version)  node $(node -v)"

[ "${1:-}" = "--skip-profile" ] || "$HERE/setup_profile.sh"
