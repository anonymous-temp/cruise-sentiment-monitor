#!/usr/bin/env python3
"""补充采集：新增竞品船系 + 负面/风险关键词 + 未点名关联词（复用 monitor_social_llm 的接口与池）。
输出 sentinel/raw_social/*.json，格式与 social/raw 相同；已有文件跳过（断点续跑）。
用法: python3 sentinel/collect_social_ext.py [--group comp|risk|all] [--sorts hot,latest]
"""
import os, sys, json, argparse
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import yaml
import monitor_social_llm as M
OUT = os.path.join(ROOT, "sentinel", "raw_social"); os.makedirs(OUT, exist_ok=True)
E_CFG = yaml.safe_load(open(os.path.join(ROOT, "sentinel", "config", "entities.yaml")))

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--group", default="all"); ap.add_argument("--sorts", default="hot,latest")
    ap.add_argument("--inflight", type=int, default=3); ap.add_argument("--wait-ready", type=int, default=0); a = ap.parse_args()
    C = M.cfg()["social"]; T = M.themes(); s = M.sess(C); d = T["social_defaults"]; out = []
    qs = []
    if a.group in ("comp", "all"):
        for b, bd in E_CFG["brands"].items():
            for q in bd.get("ext_queries", []): qs.append((q, "品牌:" + b))
    if a.group in ("risk", "all"):
        for q in E_CFG["risk_queries"]: qs.append((q, "风险"))
    for q, th in qs:
        for sort in a.sorts.split(","):
            key = f"{sort}_p1_{M.slug(q, sort, 1)}"
            if os.path.exists(os.path.join(OUT, key + ".json")): continue
            payload = {"query": q, "platforms": T["platforms_social"], "sort_type": sort, "page": 1,
                       "minimum_detail_posts": d["minimum_detail_posts"], "minimum_comments_per_post": d.get("minimum_comments_per_post", 10),
                       "collect_comments": True, "include_provider_raw": True}
            out.append((key, payload, {"query": q, "theme": th, "sort": sort, "page": 1}))
    print("tasks", len(out), flush=True)
    import time
    for _ in range(a.wait_ready // 60 + 1):
        r = s.get(s.base + "/health/ready", timeout=20)
        if r.status_code == 200: break
        print("social service not ready:", r.text[:200], flush=True); time.sleep(60)
    else: sys.exit("social service unavailable")
    def save(key, meta, j):
        if j.get("job_status") == "submit_failed": return  # 不落盘，下次重试
        meta = dict(meta, collected_at=M.now()); json.dump({"meta": meta, "job": j}, open(os.path.join(OUT, key + ".json"), "w"), ensure_ascii=False)
    M.run_pool(out, lambda p: M.post_retry(s, s.base + "/api/jobs", p)["job_id"],
               lambda i: s.get(s.base + f"/api/jobs/{i}", timeout=60).json(), save, max_inflight=a.inflight, poll_s=20, timeout_s=2400)

if __name__ == "__main__": main()
