#!/usr/bin/env python3
"""周四周采：新增数据源一键执行（无人值守，不需要任何人登录/验证/操作网页）。
1) 同程/途牛/去哪儿 公开数据（途牛每产品取最新 2 页 + 中差评）；马蜂窝公开问答搜索 + 美团/点评/马蜂窝 可达性检查（遇验证页即停，记 blocked）
2) TikHub：快手（有 Token 时）；主社媒服务不可用时自动对 6 个平台做备份采集（预算上限 2 美元）
3) 合并进 sentinel/data/ext_items.csv
4) 生成给眼控审核同事的只读确认表 collectors/ext/data/<日期>/新增平台数据确认表_<日期>.xlsx
之后照常运行：python3 sentinel/run.py --asof <日期> && python3 scripts/sanitize_outputs.py
"""
import os, sys, subprocess
R = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); E = os.path.join(R, "collectors", "ext")
for args in (["ota_ext_collect.py", "--max-review-calls", "1500", "--max-pages", "2"], ["mafengwo_collect.py"], ["tikhub_collect.py", "--platforms", "kuaishou", "--auto-backup"], ["merge_ext.py"], ["build_ext_review_sheet.py"]):
    print(">>", *args, flush=True); subprocess.call([sys.executable, os.path.join(E, args[0])] + args[1:], cwd=R)
