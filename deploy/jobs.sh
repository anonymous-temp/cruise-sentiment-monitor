#!/usr/bin/env bash
# 定时任务入口（crontab 调用）。每个任务独占锁、写日志；数据处理步骤共用一把数据锁，避免两个任务同时改库。
# 某一步失败：记日志、发运维群（push.py ops 组），继续后面能独立运行的步骤；最终退出码非零。
#
#   jobs.sh cycle      每天 07:00、17:00：TikHub 一档（本品牌+风险词+船名搜索）、热榜、传播追踪 → 合并 → 引擎 → 预警/工单
#   jobs.sh watch      每 2 小时：只看热榜 + 已有一/二级事件的传播追踪（无事件时追踪不花钱；热榜约 0.0055 美元/次）→ 合并 → 引擎 → 预警
#   jobs.sh daily      每天 07:30：携程公开点评、OTA 登录采集、TikHub 二三档（竞品/行业）、官方账号、指数 → 合并 → 引擎 → 预警 → 看板数据
#   jobs.sh morning    每天 08:30：晨报（推业务群）
#   jobs.sh dynamics   每天 18:00：每日动态（推业务群）
#   jobs.sh weekly     每周一 09:00：周报 markdown + Word 附件（推业务群）
#   jobs.sh retry      每 10 分钟：重试未送达的预警，超时升级
#   jobs.sh keepalive  每天 20:00：OTA 会话保活（快过期提前推二维码）
#   jobs.sh accounts   每周日 21:00：发现竞品官方账号候选（待人工核验）
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; source "$HERE/env.sh"
JOB="${1:?job}"; shift || true
mkdir -p "$CRUISE_LOGS"
LOG="$CRUISE_LOGS/${JOB}-$(date +%Y%m%d).log"
exec >>"$LOG" 2>&1
exec 9>"$CRUISE_LOGS/.${JOB}.lock"
flock -n 9 || { echo "$(date -Is) $JOB 上一次仍在运行，跳过"; exit 0; }
cd "$CRUISE_ROOT"
FAILED=()

step() {   # step <名称> <命令…>
  local name="$1"; shift
  echo "$(date -Is) >> $name: $*"
  if ! "$@"; then
    echo "$(date -Is) !! $name 失败"; FAILED+=("$name")
  fi
}

data_lock() { exec 8>"$CRUISE_LOGS/.data.lock"; flock -w 1800 8 || { echo "等待数据锁超时"; FAILED+=("data_lock"); return 1; }; }

pipeline() {   # 合并 → 引擎 → 预警/工单（每次有新数据后立即做风险判定）
  data_lock || return
  step merge "$PY" collectors/ext/merge_ext.py
  step engine "$PY" sentinel/engine.py run --asof "$(date +%F)"
  step workflow "$PY" sentinel/workflow.py sync --asof "$(date +%F)"
  flock -u 8
}

housekeep() {   # 过程文件保留期（2026-12-18）：任务日志与待发目录 30 天，dsh 写报告留下的过程会话 7 天；舆情助手的会话不动
  find "${CRUISE_LOGS:?}" -maxdepth 1 -type f -name '*-20[0-9][0-9]*.log' -mtime +30 -delete
  [ -d "${CRUISE_ROOT:?}/sentinel/outbox" ] && find "${CRUISE_ROOT:?}/sentinel/outbox" -maxdepth 1 -type f -mtime +30 -delete
  [ -d "${CRUISE_BASE:?}/dsh-home/sessions" ] && find "${CRUISE_BASE:?}/dsh-home/sessions" -mindepth 1 -path '*workdir-report*' \( -type f -mtime +7 -o -type d -empty \) -delete
  return 0
}

TIKHUB="collectors/tikhub/run_tikhub.py"
case "$JOB" in
  cycle)
    [ -f "$TIKHUB" ] && {
      step tikhub_t1 "$PY" "$TIKHUB" run --tier 1 --since-hours 168 --retry-failed-after 600   # 含热榜快照；失败的查询 10 分钟后补一次。时间窗 7 天（2026-12-17：26 小时窗把本周较早发布的内容都丢了）
      step track "$PY" "$TIKHUB" track
    }
    pipeline ;;
  watch)   # 2026-12-16：搜索轮询降为每天两次以控制费用；热榜与已有事件追踪仍每 2 小时，便宜，且是突发舆情最早的信号
    [ -f "$TIKHUB" ] && {
      step hotlist "$PY" "$TIKHUB" hotlist
      step track "$PY" "$TIKHUB" track
    }
    pipeline ;;
  daily)
    days=7; [ "$(date +%u)" = 1 ] && days=30          # 周一回看 30 天：追评、修改与商家回复
    step ota "$PY" collectors/ota/run_ota.py crawl --platforms "$CRUISE_OTA_PLATFORMS" --since-days "$days"
    step ctrip "$PY" collectors/ota/ctrip_api.py crawl --since-days "$days"          # 携程公开点评（不登录），周报的主对标口径
    [ -f "$TIKHUB" ] && {
      step tikhub_t2 "$PY" "$TIKHUB" run --tier 2 --since-hours 168 --no-hotlist
      step tikhub_t3 "$PY" "$TIKHUB" run --tier 3 --since-hours 168 --no-hotlist
      step accounts_fetch "$PY" "$TIKHUB" accounts fetch
      [ "$(date +%u)" = 1 ] && step index_extras "$PY" "$TIKHUB" index-extras --brands-probe
      [ "$(date +%u)" = 1 ] && step signals "$PY" "$TIKHUB" signals      # 周一：小红书搜索指数（返回近3个月逐日）、搜索联想词、微博话题量，赶在 09:00 周报前；约 0.7 美元/周
    }
    for prov in ${CRUISE_INDEX_PROVIDERS//,/ }; do step "index_$prov" "$PY" collectors/index/run_index.py crawl --provider "$prov" --days 14; done
    pipeline
    data_lock && { step analytics "$PY" sentinel/analytics.py --asof "$(date +%F)"; step dashboard "$PY" sentinel/build_dashboard.py; flock -u 8; }
    step housekeep housekeep ;;
  morning)   step brief_morning "$PY" sentinel/briefs.py morning --send --ai ;;
  dynamics)  step brief_daily "$PY" sentinel/briefs.py daily --send --ai ;;
  weekly)    data_lock && { step brief_weekly "$PY" sentinel/briefs.py weekly --send --ai; flock -u 8; } ;;
  retry)     step retry "$PY" sentinel/workflow.py retry ;;
  keepalive) step keepalive "$PY" collectors/ota/run_ota.py keepalive ;;
  accounts)  [ -f "$TIKHUB" ] && step accounts_discover "$PY" "$TIKHUB" accounts discover ;;
  *) echo "未知任务 $JOB"; exit 2 ;;
esac

if [ ${#FAILED[@]} -gt 0 ]; then
  msg="【监测任务异常】$JOB $(date '+%m-%d %H:%M') 失败步骤：${FAILED[*]}；日志 $LOG"
  "$PY" - "$msg" <<'PYEOF' || true
import sys; sys.path.insert(0, "sentinel"); import push; print(push.send_text(sys.argv[1], "ops"))
PYEOF
  echo "$(date -Is) $JOB 结束（失败：${FAILED[*]}）"; exit 1
fi
echo "$(date -Is) $JOB 完成"
