#!/usr/bin/env python3
"""周度收尾：等采集器结束或到 07:00（上海），合并大模型结果 → normalize → summarize → 负面分类 → 写 monitor/snapshots/<date>/ 与 MANIFEST。"""
import os, sys, time, glob, json, shutil, subprocess, datetime as dt
R = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); S = os.path.join(R, "scripts"); sys.path.insert(0, S)
import monitor_social_llm as M
D = "20261126"; SNAP = os.path.join(R, "monitor", "snapshots", D)
now = lambda: dt.datetime.now().astimezone()
deadline = now().replace(hour=7, minute=0, second=0, microsecond=0) + dt.timedelta(days=1 if now().hour >= 7 else 0)
def alive(pat): return subprocess.call(["pgrep", "-f", pat], stdout=subprocess.DEVNULL) == 0
while now() < deadline and alive("llm_collect_weekly.py"): time.sleep(60)
subprocess.call(["pkill", "-f", "llm_collect_weekly.py"]); time.sleep(2)
py = sys.executable; run = lambda *a: subprocess.call([py, *a], cwd=R)
# 新增平台（途牛/同程/去哪儿/TikHub 快手）无人值守采集 + 确认表；失败不阻断周报收尾
run("scripts/weekly_ext_sources.py")
run("scripts/llm_merge_parts.py"); run("scripts/monitor_social_llm.py", "normalize"); run("scripts/monitor_summarize.py"); run("scripts/tag_negative_reviews.py")
os.makedirs(SNAP, exist_ok=True)
for f in ("llm_answers.csv", "llm_citations.csv", "posts.csv", "comments.csv", "social_coverage.csv", "summary.json", "collection_log.jsonl"):
    p = os.path.join(R, "monitor", f)
    if os.path.exists(p): shutil.copy(p, SNAP)
import pandas as pd
A = pd.read_csv(os.path.join(R, "monitor", "llm_answers.csv"))
A = A[A.collected_at.astype(str).str[:10] == "2026-11-26"]
t = A.groupby(["provider", "source", "status"]).size().to_string()
soc = len(glob.glob(os.path.join(R, "social", "raw", "*.json")))
open(os.path.join(R, "monitor", f"WEEK_{D}_MANIFEST.md"), "w", encoding="utf-8").write(f"""# 2026-11-26 周采集完成情况（自动生成 {now().isoformat(timespec='seconds')}）
- 大模型：本周 {len(A)} 条答案（含 deep=1），按助手/通道/状态：
{t}
- 社媒：本周原始任务文件 {soc} 个（0 表示社媒服务本周未恢复，posts/comments 仍为 11-22 数据）。
""")
M.log(msg="weekly_finalize_done", llm_answers=len(A), social_raw=soc)
