#!/usr/bin/env python3
"""每周大模型问答采集（按单个助手逐个提交，互不拖累；可断点续跑）。
合并为 llm/raw/<key>.json（与 monitor_social_llm.py normalize 兼容）。令牌只从配置文件读取，不写日志。
用法: python3 scripts/llm_collect_weekly.py [--per 2] [--timeout 900]
"""
import json, os, sys, time, argparse, threading
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import monitor_social_llm as M

PARTS = os.path.join(M.ROOT, "llm", "raw_parts"); os.makedirs(PARTS, exist_ok=True)

def questions():
    T = M.themes(); qs = []
    for t in T["themes"]: qs += [(q, t["id"], 0) for q in t["llm_questions"]]
    qs += [(q, "品牌", 0) for q in T["brand_llm_questions"]]
    qs += [(q, "竞品", 0) for q in T.get("competitor_llm_questions", [])]
    th = {q: t for q, t, _ in qs}
    qs += [(q, th.get(q, "品牌"), 1) for q in T["deep1_subset"]]
    return qs, T["providers_llm"]

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--timeout", type=int, default=1500); a = ap.parse_args()
    s = M.sess(M.cfg()["llm"]); qs, provs = questions()
    # 服务端有全局排队闸门（同一时刻基本只跑一个任务），故串行提交；快的浏览器通道优先，备用通道随后。
    phases = [["kimi", "yuanbao"], ["qianwen"], ["deepseek"], ["doubao"]]
    for ph in phases:
        for q, th, deep in qs:
            key = f"d{deep}_{M.slug(q, deep)}"
            need = [p for p in ph if not os.path.exists(os.path.join(PARTS, f"{key}__{p}.json"))]
            if not need: continue
            try: r = M.post_retry(s, s.base + "/ask", {"question": q, "providers": need, "deep": deep, "new_chat": 1} if len(need) > 1 else {"question": q, "provider": need[0], "deep": deep, "new_chat": 1}, wait=30, tries=60)
            except Exception as e: M.log(msg="submit_failed", providers=need, key=key, error=str(e)[:150]); continue
            rid = r["request_id"]; t0 = time.time(); j = {}
            while time.time() - t0 < a.timeout:
                time.sleep(10)
                try: j = s.get(s.base + f"/runs/{rid}", timeout=60).json()
                except Exception: continue
                if j.get("job_status") == "done": break
            res = (j.get("result") or {}); lst = res.get("results") or ([res] if res.get("provider") else [])
            for p in need:
                x = next((r_ for r_ in lst if r_.get("provider") == p), None)
                if x is None:
                    if j.get("job_status") != "done": continue  # 超时：不落盘，留待下次续跑
                    x = {"provider": p, "status": "error", "answer": "", "error": "no_result", "source": ""}
                json.dump({"meta": dict(question=q, theme=th, deep=deep), "res": x, "at": M.now()}, open(os.path.join(PARTS, f"{key}__{p}.json"), "w"), ensure_ascii=False)
                M.log(msg="part_saved", provider=p, key=key, status=x.get("status"), source=x.get("source"), n=len(x.get("answer") or ""))
    # 合并
    n = 0
    for q, th, deep in qs:
        key = f"d{deep}_{M.slug(q, deep)}"; out = os.path.join(M.LRAW, key + ".json")
        parts = [os.path.join(PARTS, f"{key}__{p}.json") for p in provs]
        if os.path.exists(out) or not all(os.path.exists(x) for x in parts): continue
        res = [json.load(open(x))["res"] for x in parts]
        json.dump({"meta": dict(question=q, theme=th, deep=deep, collected_at=M.now()), "run": {"job_status": "done", "result": {"results": res}}}, open(out, "w"), ensure_ascii=False); n += 1
    M.log(msg="weekly_llm_done", merged=n, raw=len(os.listdir(M.LRAW)))

if __name__ == "__main__": main()
