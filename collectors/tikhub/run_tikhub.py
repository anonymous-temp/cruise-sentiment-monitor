#!/usr/bin/env python3
"""TikHub 社媒采集命令行（主路径；collectors/ext/tikhub_collect.py 保留为旧版备用）。

  python3 collectors/tikhub/run_tikhub.py plan [--write]                       查询计划 + 费用估算（--write 由 entities.yaml 重新生成 queries.yaml）
  python3 collectors/tikhub/run_tikhub.py run --tier 1|2|3|all [--platforms douyin,xhs] [--since-hours 48] [--budget-usd 1] [--dry-run]
                                          [--force] [--limit-queries N] [--no-hotlist]
  python3 collectors/tikhub/run_tikhub.py hotlist                              热榜快照（tier1 运行时默认顺带执行）
  python3 collectors/tikhub/run_tikhub.py track [--items id1,id2 | douyin:7719...]   预警事件原帖互动数刷新（默认取 sentinel.db 近7天 L1/L2）
  python3 collectors/tikhub/run_tikhub.py accounts discover [--brands 美维,黄金] [--platforms douyin,weibo]
  python3 collectors/tikhub/run_tikhub.py accounts fetch [--brands ...]
  python3 collectors/tikhub/run_tikhub.py signals [--keywords 世纪游轮,三峡游轮] [--budget-usd 0.8] [--dry-run] [--force]
  python3 collectors/tikhub/run_tikhub.py index-extras [--keywords 世纪游轮,三峡游轮] [--brands-probe]
  python3 collectors/tikhub/run_tikhub.py prices refresh                       刷新 config/prices.json（公开价目，免令牌）
  python3 collectors/tikhub/run_tikhub.py export                               从 collect.db 重建 sentinel/data/ext/tikhub_<平台>.csv
  python3 collectors/tikhub/run_tikhub.py usage                                TikHub 账户今日用量（get_user_daily_usage，免费）
环境变量：TIKHUB_API_TOKEN（或 monitor/api_docs/api_config.local.json）、CRUISE_COLLECT_DB、CRUISE_EXT_DIR。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import th_common as C          # noqa: E402  （同时把 collectors/ota、collectors/index 放进 sys.path）
import th_plan                 # noqa: E402
from th_client import Client, refresh_prices, load_prices, BudgetExhausted   # noqa: E402
from th_collect import Runner, estimate, brand_keyword        # noqa: E402
from th_store import SocialStore, hotlist_hits                               # noqa: E402


def _platforms(s: str) -> list[str]:
    if not s or s == "all":
        return list(C.PLATFORMS)
    ps = [p.strip() for p in s.split(",") if p.strip()]
    bad = [p for p in ps if p not in C.PLATFORMS]
    if bad:
        raise SystemExit(f"未知平台 {bad}，可选：{C.PLATFORMS}")
    return ps


def _client(store: SocialStore, cap_key: str, budget: float | None, dry: bool = False) -> Client:
    st = C.settings()
    b = st.get("budget") or {}
    default_cap = (b.get("run_caps_usd") or {}).get(cap_key, 1.0)
    if cap_key == "signals":
        sig_cap = (st.get("signals") or {}).get("daily_budget_usd")
        if sig_cap is not None:
            default_cap = sig_cap
    cap = budget if budget is not None else float(default_cap)
    tok = C.token()
    if not tok and not dry:
        raise SystemExit("没有 TikHub 令牌：设置 TIKHUB_API_TOKEN 或 monitor/api_docs/api_config.local.json 的 tikhub.token（未发起任何请求）")
    return Client(tok, store=store, run_cap_usd=cap, daily_cap_usd=float(b.get("daily_cap_usd", 6.0)), dry_run=dry)


def cmd_plan(a) -> None:
    st = C.settings()
    if a.write:
        p = th_plan.build_plan()
        th_plan.write_plan(p)
        print("已写入", th_plan.QUERIES)
    plan = th_plan.load_plan()
    by = {}
    for q in plan.get("queries") or []:
        by.setdefault(q["tier"], []).append(q)
    for t in sorted(by):
        print(f"\n== tier{t}（{len(by[t])} 个查询）")
        for q in by[t]:
            eh = q.get("every_hours")
            freq = (f"每{eh}小时" if not isinstance(eh, dict) else f"快平台每{eh.get('fast')}小时/慢平台每{eh.get('slow')}小时") if eh else "按层默认"
            print(f"  {q['q']:<16} {q['kind']:<8} {q.get('brand', ''):<6} {freq}")
    est = estimate(plan, st, load_prices(), _platforms(a.platforms))
    print("\n== 费用估算（美元，按默认频率）")
    print(json.dumps(est, ensure_ascii=False, indent=1))


def cmd_run(a) -> None:
    if a.dry_run:                             # 演练：不发请求、不写正式库（台账/条目写到临时库，结束即删）
        import tempfile
        tmpd = tempfile.mkdtemp(prefix="tikhub_dry_")
        store = SocialStore(os.path.join(tmpd, "collect.db"))
    else:
        store = SocialStore()
    cap_key = "all" if a.tier == "all" else f"tier{a.tier}"
    client = _client(store, cap_key, a.budget_usd, a.dry_run)
    run = Runner(client, store)
    res = run.run_tier(a.tier, _platforms(a.platforms), a.since_hours, force=a.force or a.dry_run, limit_queries=a.limit_queries,
                       export=not a.dry_run, retry_failed_after=0 if a.dry_run else a.retry_failed_after)
    if a.tier in ("1", "all") and not a.no_hotlist and not a.dry_run:
        try:
            res["hotlist"] = run.hotlist()
        except BudgetExhausted as e:
            res["hotlist"] = dict(status="partial", error=str(e))
    res["spend"] = client.summary()
    if a.dry_run:
        print("dry-run（未发请求）：本次按计划的搜索首页调用估算")
    print(json.dumps({k: v for k, v in res.items() if k != "hotlist"} | ({"hotlist": {k: v for k, v in res["hotlist"].items() if k != "hits"}}
                                                                        if res.get("hotlist") else {}), ensure_ascii=False, indent=1, default=str))
    store.close()
    if a.dry_run:
        import shutil
        shutil.rmtree(os.path.dirname(store.path), ignore_errors=True)


def cmd_hotlist(a) -> None:
    store = SocialStore()
    run = Runner(_client(store, "hotlist", a.budget_usd), store)
    r = run.hotlist()
    for h in r["hits"]:
        print(f"  命中 {C.NAME.get(h['platform'])}/{h['board']} #{h['rank']} {h['word']} → {h['matched_brand']}（{h['matched_term']}）")
    print(json.dumps({k: v for k, v in r.items() if k != "hits"}, ensure_ascii=False))
    store.close()


def cmd_track(a) -> None:
    store = SocialStore()
    run = Runner(_client(store, "track", a.budget_usd), store)
    items = [x for x in (a.items or "").split(",") if x] or None
    print(json.dumps(run.track(items, a.sentinel_db), ensure_ascii=False, indent=1, default=str))
    store.close()


def cmd_accounts(a) -> None:
    store = SocialStore()
    brands = [x for x in (a.brands or "").split(",") if x] or None
    plats = [x for x in (a.platforms or "").split(",") if x] or None
    if a.action == "discover":
        run = Runner(_client(store, "accounts_discover", a.budget_usd), store, accounts=[])
        r = run.accounts_discover(brands, plats)
        for x in r["accounts"]:
            if not brands or x["brand"] in brands:
                flag = "★auto" if x.get("auto") else ("✔已核验" if x.get("verified") is True else "")
                print(f"  {x['brand']:<5} {x['platform']:<16} {x['score']:.2f} {flag:<6} {x['name']} | {x.get('verify_label', '')} | 粉丝{x.get('followers', 0)}")
        print(json.dumps({k: v for k, v in r.items() if k != "accounts"}, ensure_ascii=False))
    else:
        run = Runner(_client(store, "accounts_fetch", a.budget_usd), store)
        print(json.dumps(run.accounts_fetch(brands, plats), ensure_ascii=False))
    store.close()


def cmd_signals(a) -> None:
    st = C.settings()
    if not (st.get("signals") or {}).get("enabled", True) and not a.force:
        print(json.dumps({"status": "skipped", "note": "signals.enabled 为 false（传 --force 可强制执行）"}, ensure_ascii=False))
        return
    if a.dry_run:
        import tempfile
        tmpd = tempfile.mkdtemp(prefix="tikhub_sig_dry_")
        store = SocialStore(os.path.join(tmpd, "collect.db"))
    else:
        store = SocialStore()
    client = _client(store, "signals", a.budget_usd, a.dry_run)
    run = Runner(client, store)
    kws = [x.strip() for x in (a.keywords or "").split(",") if x.strip()] or None
    res = run.signals(keywords=kws)
    res["spend"] = client.summary()
    if a.dry_run:
        print("dry-run（未发请求）：本次信号指标调用估算")
    print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
    store.close()
    if a.dry_run:
        import shutil
        shutil.rmtree(os.path.dirname(store.path), ignore_errors=True)


def cmd_index_extras(a) -> None:
    import douyin_index_extras as X           # collectors/index
    from index_store import IndexStore
    import idx_common
    store = SocialStore()                     # 计费流水与每日上限与社媒采集共用
    client = _client(store, "index_extras", a.budget_usd)
    client.run_id = "index_extras"
    if a.keywords:
        kws = [x for x in a.keywords.split(",") if x]
    else:
        kws = [k.keyword for k in idx_common.load_keywords() if _primary(k.keyword)]
    ent = C.entities()
    brand_kws = {}
    if a.brands_probe:
        for b, bd in (ent.get("brands") or {}).items():
            brand_kws[brand_keyword(b, bd)] = b
            for al in bd.get("aliases") or []:
                if len(brand_kws) < 40 and al.isascii() is False and len(al) >= 3:
                    brand_kws.setdefault(al, b)
    istore = IndexStore(store.path)
    try:
        r = X.run_extras(istore, client.post_q, kws, brand_kws, budget_error=BudgetExhausted)
    finally:
        istore.close()
    print(json.dumps(dict(r, spend=client.summary()), ensure_ascii=False, indent=1))
    store.close()


def _primary(kw: str) -> bool:
    import yaml
    p = os.path.join(C.INDEX_DIR, "config", "keywords.yaml")
    cfg = yaml.safe_load(open(p, encoding="utf-8")) or {}
    return any(k.get("keyword") == kw and k.get("primary") for k in cfg.get("keywords") or [])


def cmd_prices(a) -> None:
    n = refresh_prices()
    print(f"已刷新 {n} 个接口价格 → collectors/tikhub/config/prices.json")


def cmd_export(a) -> None:
    store = SocialStore()
    for pf in C.PLATFORMS:
        path, n = store.export_ext(pf)
        print(f"{C.NAME[pf]}: {n} 行 → {path}")
    store.close()


def cmd_usage(a) -> None:
    c = Client(C.token(), store=None, run_cap_usd=0.0, daily_cap_usd=0.0)
    c.prices = {"/api/v1/tikhub/user/get_user_daily_usage": {"endpoint_cost": 0.0}}
    d = c.get("/api/v1/tikhub/user/get_user_daily_usage").get("data") or {}
    print(json.dumps({k: d.get(k) for k in ("date", "usage", "balance_usage", "free_credit_usage", "total_request_per_day", "paid_request_per_day",
                                            "uri_counts")}, ensure_ascii=False, indent=1))
    store = SocialStore()
    print("本库今日记账（北京时间）:", round(store.spent_today(), 4), "美元")
    store.close()


def cmd_hits(a) -> None:
    print(json.dumps(hotlist_hits(a.since), ensure_ascii=False, indent=1))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="TikHub 社媒采集")
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("plan"); p.add_argument("--write", action="store_true"); p.add_argument("--platforms", default="all"); p.set_defaults(f=cmd_plan)
    p = sp.add_parser("run"); p.add_argument("--tier", default="1", choices=["1", "2", "3", "all"]); p.add_argument("--platforms", default="all")
    p.add_argument("--since-hours", type=float); p.add_argument("--budget-usd", type=float); p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true", help="忽略分层频率（未到期的查询也采）"); p.add_argument("--limit-queries", type=int, default=0)
    p.add_argument("--no-hotlist", action="store_true")
    p.add_argument("--retry-failed-after", type=float, default=0, help="有查询失败时，等这么多秒后只重跑失败的查询一次（0=不重试）")
    p.set_defaults(f=cmd_run)
    p = sp.add_parser("hotlist"); p.add_argument("--budget-usd", type=float); p.set_defaults(f=cmd_hotlist)
    p = sp.add_parser("track"); p.add_argument("--items", default=""); p.add_argument("--sentinel-db", default=None); p.add_argument("--budget-usd", type=float)
    p.set_defaults(f=cmd_track)
    p = sp.add_parser("accounts"); p.add_argument("action", choices=["discover", "fetch"]); p.add_argument("--brands", default="")
    p.add_argument("--platforms", default=""); p.add_argument("--budget-usd", type=float); p.set_defaults(f=cmd_accounts)
    p = sp.add_parser("signals"); p.add_argument("--keywords", default=""); p.add_argument("--budget-usd", type=float)
    p.add_argument("--dry-run", action="store_true"); p.add_argument("--force", action="store_true"); p.set_defaults(f=cmd_signals)
    p = sp.add_parser("index-extras"); p.add_argument("--keywords", default=""); p.add_argument("--brands-probe", action="store_true")
    p.add_argument("--budget-usd", type=float); p.set_defaults(f=cmd_index_extras)
    p = sp.add_parser("prices"); p.add_argument("action", choices=["refresh"]); p.set_defaults(f=cmd_prices)
    p = sp.add_parser("export"); p.set_defaults(f=cmd_export)
    p = sp.add_parser("usage"); p.set_defaults(f=cmd_usage)
    p = sp.add_parser("hits"); p.add_argument("--since", default=C.now().replace(hour=0, minute=0, second=0).isoformat(timespec="seconds")); p.set_defaults(f=cmd_hits)
    a = ap.parse_args(argv)
    a.f(a)


if __name__ == "__main__":
    main()
