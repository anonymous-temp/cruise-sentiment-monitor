#!/usr/bin/env python3
"""一键流水线：分类识别 → 预警/工单/跟踪 → 看板数据 → 离线看板 → 周报/品牌力/明细。
用法: python3 sentinel/run.py [--asof YYYY-MM-DD] [--collect]
  --collect 先补采：新增竞品与风险关键词 + 途牛（公开页）+ 同程/去哪儿/飞猪/美团/大众点评（collectors/ota 登录采集）
            + 百度/抖音指数（collectors/index，有会话或接口凭证时）+ TikHub 快手〔有密钥时〕，并生成新增平台确认表
采集失败不阻断后续步骤：失败情况写入采集台账（sentinel/data/collect.db），看板和周报据此标注“未采到”，不推断为“无新增”。
"""
import os, sys, subprocess, argparse, datetime as dt
S = os.path.dirname(os.path.abspath(__file__))
ap = argparse.ArgumentParser(); ap.add_argument("--asof", default=dt.date.today().isoformat()); ap.add_argument("--collect", action="store_true"); a = ap.parse_args()
EXT = os.path.join(os.path.dirname(S), "collectors", "ext")
OTA = os.path.join(os.path.dirname(S), "collectors", "ota", "run_ota.py"); IDX = os.path.join(os.path.dirname(S), "collectors", "index", "run_index.py")
TIK = os.path.join(os.path.dirname(S), "collectors", "tikhub", "run_tikhub.py")   # 2026-12-15：TikHub 全平台采集（替代 collectors/ext/tikhub_collect.py）
steps = ([["collect_social_ext.py", "--group", "all", "--wait-ready", "600"],
          [os.path.join(EXT, "ota_ext_collect.py"), "--sources", "tuniu", "--max-review-calls", "1500", "--max-pages", "2"],
          [OTA, "crawl", "--since-days", "7"]] + ([[IDX, "crawl", "--provider", "all", "--days", "14"]] if os.path.exists(IDX) else []) +
         [[os.path.join(EXT, "mafengwo_collect.py")], [TIK, "run", "--tier", "all"], [TIK, "accounts", "fetch"]] if a.collect else []) + [
    [os.path.join(EXT, "merge_ext.py")],
    ["engine.py", "run", "--asof", a.asof], ["workflow.py", "sync", "--asof", a.asof], ["analytics.py", "--asof", a.asof],
    ["build_dashboard.py"], ["reports.py", "all", "--asof", a.asof], ["workflow.py", "export"]]
for st in steps:
    print(">>", " ".join(st), flush=True)
    r = subprocess.run([sys.executable, os.path.join(S, st[0])] + st[1:])
    if r.returncode and not any(k in st[0] for k in ("collect_social_ext.py", "ota_ext_collect.py", "tikhub_collect.py", "mafengwo_collect.py", "run_ota.py", "run_index.py", "run_tikhub.py")): sys.exit(f"step failed: {st}")
if a.collect:  # 给眼控审核同事的只读确认表（自动生成，无需他采集任何东西）
    subprocess.run([sys.executable, os.path.join(EXT, "build_ext_review_sheet.py")])
