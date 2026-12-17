#!/usr/bin/env python3
"""OTA 登录采集入口（同程 / 去哪儿 / 飞猪 / 美团 / 大众点评）。

  python3 collectors/ota/run_ota.py crawl  [--platforms tongcheng,qunar,fliggy,meituan,dianping] [--since-days 7] [--budget N] [--headful]
  python3 collectors/ota/run_ota.py login  --platform meituan [--headful]    # 立即走一次登录恢复（推送二维码/短信自动登录）
  python3 collectors/ota/run_ota.py health                                  # 各平台登录态、会话剩余天数、最近一次采集状态
  python3 collectors/ota/run_ota.py keepalive                               # 刷新会话（建议每天一次，在采集之外的时间）
  python3 collectors/ota/run_ota.py export                                  # 从采集库重建 sentinel/data/ext/ota_*.csv
  python3 collectors/ota/run_ota.py daily  [--pipeline] [--since-days 7]    # 每日任务：保活检查 → 采集 → 合并 → 引擎 → 预警/工单

定时（北京时间）：每日 08:00 `daily --pipeline --since-days 7`；每周一 07:00 `crawl --since-days 30`（核对追评与修改）；
每日 20:00 `keepalive`（会话剩余天数不足时提前推送二维码，避开早上采集时段）。见 collectors/ota/README.md。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from common import ROOT, CollectError, now_iso  # noqa: E402
from notify import Notifier  # noqa: E402
from platforms import REGISTRY, crawler_class  # noqa: E402
from store import Store  # noqa: E402

DEFAULT = ["tongcheng", "qunar", "fliggy", "meituan", "dianping"]


def plist(s: str) -> list[str]:
    out = [x.strip() for x in (s or "").split(",") if x.strip()] or DEFAULT
    bad = [x for x in out if x not in REGISTRY]
    if bad:
        sys.exit(f"未知平台 {bad}，可选 {list(REGISTRY)}")
    return out


def crawl(a) -> list[dict]:
    st = Store()
    res = []
    for k in plist(a.platforms):
        try:
            cls = crawler_class(k)
        except Exception as e:     # 模块加载失败也要进台账
            rid = st.start_run(k, "", "")
            res.append(st.finish_run(rid, "error", 0, f"模块加载失败 {type(e).__name__}: {e}"))
            continue
        c = cls(store=st, headless=not a.headful, since_days=a.since_days, budget=a.budget,
                only=set(x for x in (a.only or "").split(",") if x), max_pages=a.max_pages)
        r = c.run()
        print(json.dumps({k: v for k, v in r.items() if k != "detail"}, ensure_ascii=False), flush=True)
        res.append(r)
    return res


def login(a) -> None:
    from auth import LoginManager
    from browser import open_context
    cls = crawler_class(a.platform)
    hooks = cls.__new__(cls)          # 只借用 hooks 方法（qr_prepare / is_logged_in / whoami），不跑采集
    with open_context(a.platform, headless=not a.headful) as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            print(a.platform, LoginManager(a.platform, ctx, Notifier(), hooks=hooks).ensure(page, wait_s=a.wait))
        except CollectError as e:
            sys.exit(f"{a.platform} 登录未完成：{e.status} {e}")


def health(a) -> list[dict]:
    from auth import health as h
    from browser import open_context
    out = []
    st = Store()
    cov = {c["platform"]: c for c in st.coverage()}
    for k in plist(a.platforms):
        cls = crawler_class(k)
        try:
            with open_context(k, headless=True) as ctx:
                r = h(k, ctx)
        except CollectError as e:
            r = dict(platform=k, error=f"{e.status}: {e}")
        r["last_run"] = cov.get(cls.name, {})
        out.append(r)
        print(json.dumps(r, ensure_ascii=False, default=str))
    return out


def keepalive(a) -> None:
    from auth import LoginManager
    from browser import open_context
    n = Notifier()
    for k in plist(a.platforms):
        cls = crawler_class(k)
        if not cls.needs_login:
            continue
        hooks = cls.__new__(cls)
        try:
            with open_context(k, headless=True) as ctx:
                lm = LoginManager(k, ctx, n, hooks=hooks)
                r = lm.keepalive()
                warn = (lm.login or {}).get("renew_warn_days", 3)
                if not r["logged_in"] or (r["days_left"] is not None and r["days_left"] < warn):
                    print(k, "会话将失效/已失效，开始恢复", r)
                    lm.ensure(wait_s=a.wait)
                print(k, json.dumps(r, ensure_ascii=False))
        except CollectError as e:
            print(k, "keepalive 失败", e.status, e)


def export(a) -> None:
    st = Store()
    for k in plist(a.platforms):
        print(st.export_ext(crawler_class(k).name))


def pipeline(asof: str) -> None:
    """采集完成后立即跑：合并 → 引擎 → 预警/工单（每次成功入库后马上做风险判定）。"""
    py = sys.executable
    for cmd in ([py, os.path.join(ROOT, "collectors", "ext", "merge_ext.py")],
                [py, os.path.join(ROOT, "sentinel", "engine.py"), "run", "--asof", asof],
                [py, os.path.join(ROOT, "sentinel", "workflow.py"), "sync", "--asof", asof]):
        print(">>", " ".join(cmd[1:]), flush=True)
        r = subprocess.run(cmd)
        if r.returncode:
            Notifier().text(f"【采集流水线】{os.path.basename(cmd[1])} 失败（退出码 {r.returncode}），预警未更新，请检查。")
            sys.exit(r.returncode)


def daily(a) -> None:
    res = crawl(a)
    bad = [r for r in res if r.get("status") not in ("ok_new", "ok_no_new")]
    if bad:
        Notifier().text("【OTA日采】" + now_iso()[:16] + " 未完整完成：" + "；".join(f"{r.get('platform')}={r.get('status')}" for r in bad))
    if a.pipeline:
        pipeline(now_iso()[:10])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    for name in ("crawl", "daily"):
        x = sp.add_parser(name)
        x.add_argument("--platforms", default="")
        x.add_argument("--since-days", type=int, default=7)
        x.add_argument("--budget", type=int, default=None, help="本次每平台最多页面动作数（默认见 platforms.yaml）")
        x.add_argument("--max-pages", type=int, default=None)
        x.add_argument("--only", default="", help="只采这些对象ID（逗号分隔）")
        x.add_argument("--headful", action="store_true")
        if name == "daily":
            x.add_argument("--pipeline", action="store_true")
    x = sp.add_parser("login"); x.add_argument("--platform", required=True); x.add_argument("--headful", action="store_true"); x.add_argument("--wait", type=int, default=900)
    x = sp.add_parser("health"); x.add_argument("--platforms", default="")
    x = sp.add_parser("keepalive"); x.add_argument("--platforms", default=""); x.add_argument("--wait", type=int, default=900)
    x = sp.add_parser("export"); x.add_argument("--platforms", default="")
    a = ap.parse_args()
    {"crawl": crawl, "login": login, "health": health, "keepalive": keepalive, "export": export, "daily": daily}[a.cmd](a)
