#!/bin/bash
# 途牛全量评价补采完成后，自动合并 → 确认表 → 哨兵重跑 → 脱敏。
cd /workspace/cruise_monitor
export PYTHONUNBUFFERED=1
python3 collectors/ext/ota_ext_collect.py --sources tuniu --reuse-list --max-review-calls 3000 --max-pages 5
python3 collectors/ext/merge_ext.py
python3 collectors/ext/build_ext_review_sheet.py --date 20261127
python3 sentinel/run.py --asof 2026-11-27
python3 scripts/sanitize_outputs.py sentinel/reports/世纪游轮舆情监控明细_20261127.xlsx sentinel/reports/舆情工单台账_20261127.xlsx sentinel/web/世纪游轮舆情监控看板_20261127.html
echo FINISHED_ALL $(date)
