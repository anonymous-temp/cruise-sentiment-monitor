#!/usr/bin/env bash
# 服务器首次部署（幂等）：独立 venv、目录、权限。只动 $CRUISE_BASE 下的内容。
set -euo pipefail
cd "$(dirname "$0")"; source ./env.sh
mkdir -p "$CRUISE_LOGS" "$CRUISE_SESSION_DIR" "$CRUISE_ROOT/sentinel/data/ext"
chmod 700 "$CRUISE_SESSION_DIR"
[ -x "$PY" ] || python3 -m venv "$CRUISE_VENV"
"$PY" -m pip install -q --upgrade pip
"$PY" -m pip install -q -r "$CRUISE_ROOT/deploy/requirements.txt"
# playwright 只用系统 Chrome（$CRUISE_CHROME），不下载浏览器
"$PY" -c "import pandas, yaml, requests, docx, openpyxl, playwright; print('venv ok')"
chmod 600 "$CRUISE_ROOT"/monitor/api_docs/api_config.local.json "$CRUISE_ROOT"/sentinel/config/wecom.local.json 2>/dev/null || true
echo "setup done: $CRUISE_BASE"
