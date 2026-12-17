#!/usr/bin/env python3
"""把 llm/raw_parts 中已完成的单助手结果合并为 llm/raw/<key>.json（缺的助手不写入，不伪造）；随后可运行 normalize。"""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import monitor_social_llm as M, llm_collect_weekly as W
qs, provs = W.questions(); n = 0; tot = 0
for q, th, deep in qs:
    key = f"d{deep}_{M.slug(q, deep)}"; res = []
    for p in provs:
        f = os.path.join(W.PARTS, f"{key}__{p}.json")
        if os.path.exists(f): res.append(json.load(open(f))["res"])
    if not res: continue
    tot += len(res)
    json.dump({"meta": dict(question=q, theme=th, deep=deep, collected_at=M.now()), "run": {"job_status": "done", "result": {"results": res}}}, open(os.path.join(M.LRAW, key + ".json"), "w"), ensure_ascii=False); n += 1
print("questions merged", n, "of", len(qs), "answers", tot)
