#!/bin/bash
cd /workspace/cruise_monitor
while pgrep -f "collectors/ext/mafengwo_collect.py$" >/dev/null; do sleep 30; done
python3 collectors/ext/mafengwo_collect.py --renorm
while kill -0 1407995 2>/dev/null; do sleep 60; done
# 链路末尾已合并/出表/重跑哨兵/脱敏；这里再出一次确认表（含马蜂窝问答页）并写状态
python3 collectors/ext/build_ext_review_sheet.py --date 20261127
python3 collectors/ext/write_status_20261127.py > /dev/null
echo WATCH_DONE $(date)
