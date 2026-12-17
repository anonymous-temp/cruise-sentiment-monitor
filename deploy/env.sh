# 部署环境（服务器上由 jobs.sh 引用）。路径可用环境变量覆盖。
export CRUISE_BASE="${CRUISE_BASE:-/srv/cruise-monitor}"
export CRUISE_ROOT="${CRUISE_ROOT:-$CRUISE_BASE/app}"
export CRUISE_VENV="${CRUISE_VENV:-$CRUISE_BASE/venv}"
export CRUISE_LOGS="${CRUISE_LOGS:-$CRUISE_BASE/logs}"
export CRUISE_SESSION_DIR="${CRUISE_SESSION_DIR:-$CRUISE_BASE/sessions}"     # OTA 登录态（持久化浏览器配置）
export CRUISE_CHROME="${CRUISE_CHROME:-/usr/bin/google-chrome}"
export CRUISE_DEEPSEEK_ENV="${CRUISE_DEEPSEEK_ENV:-$CRUISE_BASE/assistant.env}" # 晨报/周报 AI 解读用的 DeepSeek 密钥（与 dsh 助手共用，600 权限）
export PY="$CRUISE_VENV/bin/python"
# 启用的采集源：需要登录的平台在企业采集账号扫码登录后再加进来（否则每天都会推二维码并等待扫码）
#   OTA：tongcheng,qunar 不需登录；登录后可加 fliggy,dianping,meituan     指数：douyin（TikHub）；百度账号或接口凭证到位后加 baidu
export CRUISE_OTA_PLATFORMS="${CRUISE_OTA_PLATFORMS:-tongcheng,qunar}"
export CRUISE_INDEX_PROVIDERS="${CRUISE_INDEX_PROVIDERS:-douyin}"
[ -f "$CRUISE_BASE/sources.env" ] && source "$CRUISE_BASE/sources.env"   # 服务器上覆盖上面两项，不改代码
export TZ=Asia/Shanghai
