#!/usr/bin/env python3
"""Continue this week's LLM collection without letting quarantined providers stall the batch.
Reuses helpers from monitor_social_llm.py. Does not log URLs or tokens.
"""
import json, os, sys, time, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import monitor_social_llm as M

SKIP_PROVIDERS = set()  # filled from /providers at start
# Already submitted 5-provider jobs (client stopped). Keep polling; do not resubmit until they finish empty.
EXISTING = {
    "d0_1461e3347e": "056ffaed4d97480282bf09538f4a64ca",
    "d0_3f0b593b2a": "fe36bbad482d4cf79dcac5ccc7e211a3",
}

def providers_status(s):
    r = s.get(s.base + "/providers", timeout=20)
    r.raise_for_status()
    return (r.json() or {}).get("providers") or {}

def gate_active(s):
    """Return (active_count, busy) from /health without logging body/URLs."""
    r = s.get(s.base + "/health", timeout=20)
    r.raise_for_status()
    g = (r.json() or {}).get("ask_gate") or {}
    return int(g.get("active") or 0), bool(g.get("busy")), int(g.get("elapsed_ms") or 0)

def task_list(deep, deep1=False):
    T = M.themes()
    qs = []
    if not deep1:
        for t in T["themes"]:
            qs += [(q, t["id"]) for q in t["llm_questions"]]
        qs += [(q, "品牌") for q in T["brand_llm_questions"]]
        deepv = 0
    else:
        th = {}
        for t in T["themes"]:
            for q in t["llm_questions"]:
                th[q] = t["id"]
        for q in T["brand_llm_questions"]:
            th[q] = "品牌"
        qs = [(q, th.get(q, "品牌")) for q in T["deep1_subset"]]
        deepv = 1
    out = []
    for q, th in qs:
        key = f"d{deepv}_{M.slug(q, deepv)}"
        out.append((key, q, th, deepv))
    return out

def file_ok(path):
    if not os.path.exists(path):
        return False
    try:
        J = json.load(open(path))
    except Exception:
        return False
    run = J.get("run") or {}
    res = run.get("result") or {}
    results = res.get("results") or ([res] if res.get("provider") else [])
    # consider complete if at least one non-empty answer
    for r in results:
        if isinstance(r, dict) and (r.get("answer") or "").strip() and r.get("status") in (None, "ok", "success", "done") or (isinstance(r, dict) and (r.get("answer") or "").strip()):
            return True
    return False

def n_answers(path):
    if not os.path.exists(path):
        return 0
    try:
        J = json.load(open(path))
    except Exception:
        return 0
    run = J.get("run") or {}
    res = run.get("result") or {}
    results = res.get("results") or ([res] if res.get("provider") else [])
    return sum(1 for r in results if isinstance(r, dict) and (r.get("answer") or "").strip())

def save(key, meta, j):
    meta = dict(meta, collected_at=M.now())
    path = os.path.join(M.LRAW, key + ".json")
    json.dump({"meta": meta, "run": j}, open(path, "w"), ensure_ascii=False)
    M.log(msg="saved", key=key, status=j.get("job_status"), answers=n_answers(path))

def main():
    C = M.cfg()["llm"]
    T = M.themes()
    s = M.sess(C)
    all_providers = list(T["providers_llm"])
    pst = providers_status(s)
    quarantined = [p for p, v in pst.items() if int((v or {}).get("quarantined") or 0) and int((v or {}).get("idle") or 0) == 0]
    SKIP_PROVIDERS.update(quarantined)
    usable = [p for p in all_providers if p not in SKIP_PROVIDERS]
    M.log(msg="collector_start", usable_providers=usable, skipped_quarantined=quarantined,
          provider_slot_summary={p: {k: v.get(k) for k in ("total", "idle", "busy", "quarantined")} for p, v in pst.items()})

    # All deep=0 then deep=1
    jobs = task_list(0, False) + task_list(1, True)
    pending = []
    for key, q, th, deepv in jobs:
        path = os.path.join(M.LRAW, key + ".json")
        if file_ok(path):
            M.log(msg="skip_existing", key=key, answers=n_answers(path))
            continue
        pending.append((key, q, th, deepv))

    inflight = {}  # request_id -> (key, meta, t0, providers)
    # reattach already-submitted runs so we can still save if they finish
    key2meta = {key: {"question": q, "theme": th, "deep": deepv} for key, q, th, deepv in jobs}
    nowt = time.time()
    # Only attach if those keys are still pending (no good raw yet)
    pending_keys = {k for k, *_ in pending}
    for key, rid in EXISTING.items():
        if key in pending_keys:
            inflight[rid] = (key, key2meta[key], nowt, all_providers)
            M.log(msg="reattach", key=key, id=rid)
    inflight_keys = {v[0] for v in inflight.values()}
    pending = [row for row in pending if row[0] not in inflight_keys]

    # Wait for pre-existing runs to clear before submitting new work, up to fallback-ish deadline.
    # Original submit 10:03:40 + 40 min ≈ 10:43.
    preexisting_deadline = dt.datetime.fromisoformat("2026-11-26T10:45:00+08:00").timestamp()
    submit_timeout = 720  # seconds, matches server five-provider job timeout
    poll_s = 15
    max_inflight_new = 2

    def maybe_submit():
        # Do not add new work while the two original hung jobs still occupy the gate,
        # until the deadline; after that, submit and let the service queue.
        pre_ids = set(EXISTING.values()) & set(inflight)
        if pre_ids and time.time() < preexisting_deadline:
            return
        new_count = sum(1 for jid in inflight if jid not in EXISTING.values())
        while pending and new_count < max_inflight_new:
            try:
                active, busy, elapsed = gate_active(s)
            except Exception as e:
                M.log(msg="health_error", error=type(e).__name__)
                return
            if active >= 2 and time.time() < preexisting_deadline:
                return
            key, q, th, deepv = pending.pop(0)
            if file_ok(os.path.join(M.LRAW, key + ".json")):
                M.log(msg="skip_existing", key=key)
                continue
            payload = {"question": q, "providers": usable, "deep": deepv, "new_chat": 1}
            meta = {"question": q, "theme": th, "deep": deepv, "providers_requested": usable}
            try:
                jid = M.post_retry(s, s.base + "/ask", payload)["request_id"]
                inflight[jid] = (key, meta, time.time(), usable)
                new_count += 1
                M.log(msg="submitted", key=key, id=jid, left=len(pending), providers=usable, deep=deepv)
            except Exception as e:
                M.log(msg="submit_failed", key=key, error=str(e)[:200])
                save(key, meta, {"job_status": "submit_failed", "error": str(e)[:300]})

    maybe_submit()
    while pending or inflight:
        time.sleep(poll_s)
        for jid in list(inflight):
            key, meta, t0, provs = inflight[jid]
            try:
                j = s.get(s.base + f"/runs/{jid}", timeout=60).json()
            except Exception as e:
                M.log(msg="poll_error", id=jid, error=type(e).__name__)
                continue
            st = j.get("job_status")
            # Count answers if any
            res = j.get("result") or {}
            results = res.get("results") or ([res] if res.get("provider") else [])
            nans = sum(1 for r in results if isinstance(r, dict) and (r.get("answer") or "").strip())
            timed = time.time() - t0 > submit_timeout and jid not in EXISTING.values()
            # For preexisting, allow until deadline + 3 min grace
            if jid in EXISTING.values():
                timed = time.time() > preexisting_deadline + 180
            if st in ("done", "partial", "failed") or timed:
                if st not in ("done", "partial", "failed"):
                    j["job_status"] = "client_timeout"
                if nans or st in ("done", "partial"):
                    save(key, meta, j)
                else:
                    M.log(msg="finished_empty", key=key, status=j.get("job_status"), id=jid)
                    # Re-queue for a retry without quarantined providers; do not write empty raw.
                    q, th, deepv = meta.get("question"), meta.get("theme"), meta.get("deep")
                    if q is not None and not any(row[0]==key for row in pending):
                        pending.append((key, q, th, deepv))
                del inflight[jid]
        maybe_submit()

    M.log(msg="collector_done", raw=len(os.listdir(M.LRAW)))

if __name__ == "__main__":
    main()
