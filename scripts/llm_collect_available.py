#!/usr/bin/env python3
"""Weekly LLM collection using only providers that currently have idle (non-quarantined) slots.
Never submits to quarantined providers. Saves raw in llm/raw (same key scheme as llm_collect_remaining.py)."""
import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import monitor_social_llm as M
import llm_collect_remaining as R

def main():
    C = M.cfg()["llm"]; s = M.sess(C); T = M.themes()
    pst = R.providers_status(s)
    usable = [p for p in T["providers_llm"] if int((pst.get(p) or {}).get("total") or 0) - int((pst.get(p) or {}).get("quarantined") or 0) > 0]
    skipped = [p for p in T["providers_llm"] if p not in usable]
    M.log(msg="collector_start_available", usable_providers=usable, skipped_unavailable=skipped)
    jobs = R.task_list(0, False) + R.task_list(1, True)
    pending = [j for j in jobs if not R.file_ok(os.path.join(M.LRAW, j[0] + ".json"))]
    inflight = {}
    def submit():
        while pending and len(inflight) < 2:
            key, q, th, deepv = pending.pop(0)
            try:
                r = s.post(s.base + "/ask", json={"question": q, "providers": usable, "deep": deepv, "new_chat": 1}, timeout=60)
                if r.status_code == 429:
                    pending.insert(0, (key, q, th, deepv)); M.log(msg="429_backoff"); time.sleep(60); return
                r.raise_for_status()
                inflight[r.json()["request_id"]] = (key, {"question": q, "theme": th, "deep": deepv, "providers_used": usable}, time.time())
                M.log(msg="submitted", key=key, left=len(pending))
                time.sleep(8)
            except Exception as e:
                M.log(msg="submit_failed", key=key, error=type(e).__name__)
    submit()
    while pending or inflight:
        time.sleep(15)
        for jid in list(inflight):
            key, meta, t0 = inflight[jid]
            try: j = s.get(s.base + f"/runs/{jid}", timeout=60).json()
            except Exception as e: M.log(msg="poll_error", error=type(e).__name__); continue
            st = j.get("job_status")
            if st in ("done", "partial", "failed") or time.time() - t0 > 900:
                if st not in ("done", "partial", "failed"): j["job_status"] = "client_timeout"
                if R.n_answers_obj(j) if hasattr(R, "n_answers_obj") else True:
                    R.save(key, meta, j)
                del inflight[jid]
        submit()
    M.log(msg="collector_done_available", raw=len(os.listdir(M.LRAW)))
main()
