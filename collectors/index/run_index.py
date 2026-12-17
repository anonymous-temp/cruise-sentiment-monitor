#!/usr/bin/env python3
"""搜索指数采集入口（百度指数 / 抖音指数）。

  python3 collectors/index/run_index.py crawl  --provider baidu|douyin|all [--days 30] [--keywords 世纪游轮,三峡游轮] [--method auto|api|web]
  python3 collectors/index/run_index.py login  --provider baidu|douyin [--headful] [--wait 900]   # 推送二维码到运维群，等扫码
  python3 collectors/index/run_index.py keepalive [--provider all]                              # 网页会话续期；快过期时提前推二维码（建议每天 20:00）
  python3 collectors/index/run_index.py health [--provider all] [--no-browser]                   # 方式、登录态、令牌、未完成任务、最近台账
  python3 collectors/index/run_index.py tasks  [--abandon TASK_KEY]                              # 百度指数 API 付费任务记录
  python3 collectors/index/run_index.py selftest --provider baidu                               # 用文档里的免配额组合核验 API 账号
  python3 collectors/index/run_index.py export                                                  # 重建 sentinel/data/index_daily.csv

方式选择（--method auto）：百度——配置了 index.local.json 的 baidu_api（userName+accessToken）走官方 API，否则走网页会话；
抖音——配置了 TikHub 令牌走 TikHub（第三方抖音热度），否则走抖音指数网页会话。index.local.json 里 "douyin_method": "web" 可强制网页。
每次运行都写采集台账（runs/run_objects，平台名“百度指数”/“抖音指数”）。定时：每天 09:00 `crawl --provider all --days 30`。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import idx_common as C  # noqa: E402  (同时把 collectors/ota 放进 sys.path)
from index_store import IndexStore  # noqa: E402
from common import CollectError  # noqa: E402  collectors/ota/common.py


def pick_method(provider: str, method: str) -> str:
    if method in ("api", "web"):
        return method
    if provider == "baidu":
        return "api" if C.baidu_api_credentials() else "web"
    forced = (C.local_config().get("douyin_method") or "").strip()
    if forced in ("web", "tikhub", "api"):
        return "api" if forced in ("tikhub", "api") else "web"
    return "api" if C.tikhub_token() else "web"


def providers(p: str) -> list[str]:
    return ["baidu", "douyin"] if p == "all" else [p]


def crawl(a) -> list[dict]:
    st = IndexStore()
    settings = C.keyword_settings()
    only = [x.strip() for x in (a.keywords or "").split(",") if x.strip()] or None
    out = []
    try:
        for p in providers(a.provider):
            m = pick_method(p, a.method)
            kws = [k for k in C.load_keywords(only=only) if p in k.providers]
            try:
                if p == "baidu" and m == "api":
                    import baidu_index as B
                    cred = C.baidu_api_credentials()
                    if not cred:
                        r = _not_configured(st, p, "未配置百度指数 API 账号（index.local.json baidu_api）")
                    else:
                        bs = settings.get("baidu") or {}
                        start, end = C.date_range(a.days)
                        r = B.crawl_api(st, kws, start, end, cred, devices=bs.get("api_devices") or ["all"],
                                        datasources=tuple(bs.get("api_datasources") or ["search"]), poll_s=a.poll_s, max_wait_s=a.max_wait_s,
                                        allow_resubmit_expired=a.allow_resubmit_expired)
                elif p == "baidu":
                    import baidu_index as B
                    r = B.crawl_web(st, kws, a.days, headless=not a.headful, budget=a.budget, allow_qr=not a.no_qr)
                elif m == "api":
                    import douyin_index as D
                    tok = C.tikhub_token()
                    if not tok:
                        r = _not_configured(st, p, "未配置 TikHub 令牌")
                    else:
                        ds = settings.get("douyin") or {}
                        start, end = C.date_range(a.days)
                        budget = a.budget_usd if a.budget_usd is not None else float(ds.get("tikhub_budget_usd", 0.05))
                        r = D.crawl_tikhub(st, kws, start, end, tok, budget_usd=budget, batch=int(ds.get("tikhub_batch", 5)))
                else:
                    import douyin_index as D
                    r = D.crawl_juliang_web(st, kws, a.days, headless=not a.headful, budget=a.budget, allow_qr=not a.no_qr)
            except Exception as e:      # 模块级异常也要进台账
                rid = st.start_run(C.LEDGER_NAME[p], *C.date_range(a.days))
                r = st.finish_run(rid, getattr(e, "status", "error"), 0, f"{type(e).__name__}: {e}")
            r["provider"], r["method"] = p, m
            if m == "api" and r.get("status") not in ("ok_new", "ok_no_new", "not_configured"):
                from notify import Notifier       # 网页方式由 LoginManager/采集函数自己通知；API 方式在这里统一通知
                Notifier().text(f"【指数采集】{C.LEDGER_NAME[p]}（{'百度API' if p == 'baidu' else 'TikHub'}）{r.get('status')}：{str(r.get('error') or '')[:300]}")
            print(json.dumps({k: v for k, v in r.items() if k != "detail"}, ensure_ascii=False, default=str), flush=True)
            out.append(r)
        path, n = st.export_csv()
        print(f"导出 {path}（{n} 行）")
    finally:
        st.close()
    return out


def _not_configured(st: IndexStore, p: str, msg: str) -> dict:
    rid = st.start_run(C.LEDGER_NAME[p], "", "")
    return st.finish_run(rid, "not_configured", 0, msg)


def login(a) -> None:
    from auth import LoginManager
    from browser import open_context
    from notify import Notifier
    for p in providers(a.provider):
        if p == "baidu":
            import baidu_index as M
            key, hooks = M.PLATFORM_KEY, M.BaiduHooks()
        else:
            import douyin_index as M
            key, hooks = M.PLATFORM_KEY, M.JuliangHooks()
        with open_context(key, headless=not a.headful) as ctx:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                print(p, LoginManager(key, ctx, Notifier(), hooks=hooks).ensure(page, wait_s=a.wait))
            except CollectError as e:
                print(f"{p} 登录未完成：{e.status} {e}")


def keepalive(a) -> None:
    """网页会话保活：打开一次首页让 cookie 续期；剩余天数不足 renew_warn_days 或已失效时提前推送二维码（避开 09:00 采集）。"""
    from auth import LoginManager
    from browser import open_context
    from notify import Notifier
    n = Notifier()
    for p in providers(a.provider):
        if pick_method(p, "auto") != "web":
            print(p, "走 API，无需会话保活")
            continue
        if p == "baidu":
            import baidu_index as M
            key, hooks = M.PLATFORM_KEY, M.BaiduHooks()
        else:
            import douyin_index as M
            key, hooks = M.PLATFORM_KEY, M.JuliangHooks()
        try:
            with open_context(key, headless=True) as ctx:
                lm = LoginManager(key, ctx, n, hooks=hooks)
                r = lm.keepalive()
                warn = (lm.login or {}).get("renew_warn_days", 3)
                if not r["logged_in"] or (r["days_left"] is not None and r["days_left"] < warn):
                    print(p, "会话将失效/已失效，开始恢复", r)
                    lm.ensure(wait_s=a.wait)
                print(p, json.dumps(r, ensure_ascii=False))
        except CollectError as e:
            print(p, "keepalive 失败", e.status, e)


def health(a) -> list[dict]:
    st = IndexStore()
    out = []
    try:
        cov = {c["platform"]: c for c in st.ledger.coverage()}
        for p in providers(a.provider):
            m = pick_method(p, "auto")
            r = dict(provider=p, method=("baidu_api" if m == "api" else "baidu_web") if p == "baidu" else ("tikhub" if m == "api" else "juliang_web"))
            if p == "baidu":
                r["api_configured"] = bool(C.baidu_api_credentials())
                r["open_api_tasks"] = [dict(task_key=t["task_key"], task_id=t["task_id"], status=t["status"]) for t in st.tasks_open()]
                ap = os.path.join(C.DATA_DIR, "baidu_api_auth.json")
                if os.path.exists(ap):
                    r["api_token_expire"] = json.load(open(ap, encoding="utf-8")).get("accessTokenExpireTime")
            else:
                r["tikhub_configured"] = bool(C.tikhub_token())
            if not a.no_browser and m == "web":
                from auth import health as h
                from browser import open_context
                key = "baidu_index" if p == "baidu" else "juliang"
                try:
                    with open_context(key, headless=True) as ctx:
                        r["session"] = h(key, ctx)
                except CollectError as e:
                    r["session"] = dict(error=f"{e.status}: {e}")
            fresh = st.c.execute("select provider, metric, max(date) d, count(*) n from index_daily where platform=? and status='ok' group by provider, metric",
                                 (C.PLATFORM_NAME[p],)).fetchall()
            r["latest_ok"] = [dict(x) for x in fresh]
            r["last_run"] = cov.get(C.LEDGER_NAME[p], {})
            print(json.dumps(r, ensure_ascii=False, default=str))
            out.append(r)
    finally:
        st.close()
    return out


def tasks(a) -> None:
    st = IndexStore()
    try:
        if a.abandon:
            t = st.task_get(a.abandon)
            if not t:
                sys.exit(f"没有任务 {a.abandon}")
            st.task_put(a.abandon, status="abandoned", error="人工放弃（已核对未扣配额或不再需要）")
            print("已标记放弃", a.abandon)
        for r in st.c.execute("select task_key, task_id, status, quota_freeze, quota_cost, created_at, updated_at, error from index_api_tasks order by created_at"):
            print(json.dumps(dict(r), ensure_ascii=False))
    finally:
        st.close()


def selftest(a) -> None:
    import baidu_index as B
    cred = C.baidu_api_credentials()
    if not cred:
        sys.exit("未配置 index.local.json 的 baidu_api（userName / accessToken）")
    print(json.dumps(B.selftest(cred), ensure_ascii=False))


def export(a) -> None:
    st = IndexStore()
    try:
        print(st.export_csv())
    finally:
        st.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    x = sp.add_parser("crawl")
    x.add_argument("--provider", choices=["baidu", "douyin", "all"], default="all")
    x.add_argument("--days", type=int, default=30)
    x.add_argument("--keywords", default="", help="逗号分隔；默认 config/keywords.yaml 全部")
    x.add_argument("--method", choices=["auto", "api", "web"], default="auto")
    x.add_argument("--headful", action="store_true")
    x.add_argument("--budget", type=int, default=None, help="网页方式本次最多页面动作数（默认见 platforms.yaml）")
    x.add_argument("--budget-usd", type=float, default=None, help="TikHub 本次费用上限（美元，默认 keywords.yaml douyin.tikhub_budget_usd）")
    x.add_argument("--poll-s", type=float, default=60, help="百度 API 轮询间隔（文档建议 30–60 秒）")
    x.add_argument("--max-wait-s", type=float, default=1800, help="百度 API 本次最长等待；超时任务留到下次继续轮询，不重提")
    x.add_argument("--allow-resubmit-expired", action="store_true", help="百度 API 任务过期未取回时允许重新提交（会再扣配额）")
    x.add_argument("--no-qr", action="store_true", help="登录失效时不推送二维码，直接记登录失效")
    x = sp.add_parser("login"); x.add_argument("--provider", choices=["baidu", "douyin", "all"], required=True)
    x.add_argument("--headful", action="store_true"); x.add_argument("--wait", type=int, default=900)
    x = sp.add_parser("keepalive"); x.add_argument("--provider", choices=["baidu", "douyin", "all"], default="all"); x.add_argument("--wait", type=int, default=900)
    x = sp.add_parser("health"); x.add_argument("--provider", choices=["baidu", "douyin", "all"], default="all"); x.add_argument("--no-browser", action="store_true")
    x = sp.add_parser("tasks"); x.add_argument("--abandon", default="")
    x = sp.add_parser("selftest"); x.add_argument("--provider", choices=["baidu"], default="baidu")
    sp.add_parser("export")
    a = ap.parse_args(argv)
    return {"crawl": crawl, "login": login, "keepalive": keepalive, "health": health, "tasks": tasks, "selftest": selftest, "export": export}[a.cmd](a)


if __name__ == "__main__":
    main()
