"""浏览器层：每个平台一个持久化 Chrome 配置目录（保存登录态），节奏控制，接口响应捕获，验证页检测。

做法是“像人一样打开页面”：由页面自己发出带签名的接口请求，我们只读取页面收到的 JSON。
不注入反检测脚本、不伪造指纹、不识别/拖动滑块。遇到验证页立即抛 Blocked，由上层停止该平台。
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import random
import re
import time
from typing import Any, Callable, Iterator, Optional

from common import RAW_DIR, SESSION_DIR, AuthExpired, Blocked, BudgetExhausted, Locked, load_yaml, now

CHROME = os.environ.get("CRUISE_CHROME", "/usr/bin/google-chrome")
GENERIC_CHALLENGE = re.compile(
    r"verify\.meituan\.com|optimus-mtsi|punish|_____tmd_____|captcha|nocaptcha|slide-?verify|"
    r"滑块|拖动滑块|安全验证|人机验证|访问异常|请完成验证|验证中心|异常流量|请求过于频繁|系统检测到", re.I)


def platform_cfg(platform: str) -> dict:
    return (load_yaml("platforms.yaml").get("platforms") or {}).get(platform) or {}


class Pacer:
    """请求节奏与预算：每次页面动作前随机等待；超过当日预算抛 BudgetExhausted。"""

    def __init__(self, platform: str, budget: Optional[int] = None):
        c = platform_cfg(platform).get("pace") or {}
        self.lo, self.hi = float(c.get("min_seconds", 4)), float(c.get("max_seconds", 9))
        self.budget = int(budget if budget is not None else c.get("max_actions_per_run", 300))
        self.used = 0
        self._last = 0.0

    def wait(self, cost: int = 1) -> None:
        if self.used + cost > self.budget:
            raise BudgetExhausted(f"达到本次动作预算 {self.budget}")
        gap = random.uniform(self.lo, self.hi) - (time.time() - self._last)
        if gap > 0:
            time.sleep(gap)
        self.used += cost
        self._last = time.time()


class Recorder:
    """记录页面收到的 JSON 响应（按 URL 正则过滤）。"""

    def __init__(self, page, patterns: list[str]):
        self.rx = [re.compile(p) for p in patterns]
        self.items: list[dict] = []
        page.on("response", self._on)

    def _on(self, r) -> None:
        u = r.url
        try:
            rt = r.request.resource_type
        except Exception:
            rt = ""
        # 只有文档/接口请求跳到验证页才算拦截；页面正常加载的风控脚本（如美团 yoda.seed.js）不算
        if rt in ("document", "xhr", "fetch") and GENERIC_CHALLENGE.search(u):
            self.items.append({"url": u, "status": r.status, "challenge": True, "json": None})
            return
        if not any(x.search(u) for x in self.rx):
            return
        try:
            body = r.text()
        except Exception:
            return
        self.items.append({"url": u, "status": r.status, "json": parse_jsonish(body), "text": body[:2000]})

    def take(self, pattern: Optional[str] = None) -> list[dict]:
        if any(x.get("challenge") for x in self.items):      # 任何接口被转到验证页都停止，不管是否匹配本次 pattern
            raise Blocked("接口跳转到验证页：" + next(x["url"] for x in self.items if x.get("challenge"))[:100])
        rx = re.compile(pattern) if pattern else None
        out = [x for x in self.items if rx is None or rx.search(x["url"])]
        self.items = [x for x in self.items if x not in out]
        return out


def parse_jsonish(body: str) -> Any:
    """JSON 或 JSONP（mtopjsonp1({...})）。"""
    b = (body or "").strip()
    if not b:
        return None
    try:
        return json.loads(b)
    except Exception:
        m = re.match(r"^[\w.$]+\s*\(\s*(.*)\s*\)\s*;?\s*$", b, re.S)
        if m:
            try:
                return json.loads(m.group(1))
            except Exception:
                return None
    return None


def check_challenge(page, platform: str = "", allow_login: bool = False) -> None:
    """页面是否是验证/风控页。命中则截图留证并抛 Blocked。

    先判断是否被重定向到登录页（login.logged_out_url_regex）：采集中被踢回登录页是“登录失效”（AuthExpired），不是“遇到验证”；
    登录页 URL 里常带 _____tmd_____ 等回跳参数，不能拿 URL 去匹配验证规则。allow_login=True 用于登录流程本身。"""
    cfg = platform_cfg(platform)
    extra = cfg.get("challenge_regex")
    rxs = [GENERIC_CHALLENGE] + ([re.compile(extra, re.I)] if extra else [])
    url = page.url or ""
    login_rx = (cfg.get("login") or {}).get("logged_out_url_regex")
    on_login = bool(login_rx and re.search(login_rx, url))
    if on_login and not allow_login:
        raise AuthExpired(f"被重定向到登录页：{url[:100]}")
    try:
        txt = page.inner_text("body", timeout=3000)[:3000]
    except Exception:
        txt = ""
    ign = (cfg.get("login") or {}).get("challenge_ignore_text") if allow_login else None
    if ign:   # 登录页预载的验证组件文字（未显示），如同程登录页的“安全验证”；真正弹出的滑块仍由平台模块按可见性判断
        txt = re.sub(ign, "", txt)
    for rx in rxs:
        if (not on_login and rx.search(url)) or rx.search(txt):
            shot = evidence(page, platform, "challenge")
            raise Blocked(f"验证页：{url[:120]}（截图 {shot}）")


def evidence(page, platform: str, tag: str) -> str:
    d = os.path.join(RAW_DIR, platform, now().strftime("%Y%m%d"))
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, f"{tag}_{now():%H%M%S}.png")
    try:
        page.screenshot(path=p, full_page=False)
    except Exception:
        return ""
    return p


@contextlib.contextmanager
def profile_lock(platform: str) -> Iterator[None]:
    """同一平台的配置目录同时只允许一个任务使用（Chrome 本身也不允许共用）。"""
    os.makedirs(SESSION_DIR, exist_ok=True)
    fp = open(os.path.join(SESSION_DIR, f".{platform}.lock"), "w")
    try:
        fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fp.close()
        raise Locked(f"{platform} 配置目录被其他任务占用")
    try:
        yield
    finally:
        fcntl.flock(fp, fcntl.LOCK_UN)
        fp.close()


@contextlib.contextmanager
def open_context(platform: str, headless: bool = True, mobile: Optional[bool] = None) -> Iterator[Any]:
    """打开该平台的持久化浏览器上下文。登录态（cookie/localStorage）保存在 SESSION_DIR/<platform>/ 下。"""
    from playwright.sync_api import sync_playwright

    cfg = platform_cfg(platform)
    mobile = cfg.get("mobile", False) if mobile is None else mobile
    prof = os.path.join(SESSION_DIR, platform)
    os.makedirs(prof, exist_ok=True)
    os.chmod(prof, 0o700)
    with profile_lock(platform), sync_playwright() as p:
        kw: dict = dict(locale="zh-CN", timezone_id="Asia/Shanghai")
        if mobile:
            kw.update(p.devices[cfg.get("device", "iPhone 13")])
            kw.pop("default_browser_type", None)
        else:
            kw.update(viewport={"width": 1366, "height": 900})
        ctx = p.chromium.launch_persistent_context(
            prof, executable_path=CHROME if os.path.exists(CHROME) else None, headless=headless,
            args=["--no-first-run", "--no-default-browser-check", "--disable-dev-shm-usage"], **kw)
        ctx.set_default_timeout(int(cfg.get("timeout_ms", 30000)))
        _restore_session_cookies(ctx, prof)
        try:
            yield ctx
        finally:
            with contextlib.suppress(Exception):
                _save_session_cookies(ctx, prof)
            with contextlib.suppress(Exception):
                ctx.close()


def _session_file(prof: str) -> str:
    return os.path.join(prof, ".session_cookies.json")


def _save_session_cookies(ctx, prof: str) -> None:
    """Chrome 关闭时会丢弃“会话 cookie”（无过期时间）；有的平台登录标志正是会话 cookie（如淘宝 unb），
    关闭前单独存一份（0600，仅本机），下次打开时补回，避免每次都要扫码。"""
    sess = [c for c in ctx.cookies() if c.get("expires", -1) in (-1, 0, None)]
    p = _session_file(prof)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(sess, f)
    os.chmod(p, 0o600)


def _restore_session_cookies(ctx, prof: str) -> None:
    p = _session_file(prof)
    if not os.path.exists(p):
        return
    try:
        with open(p, encoding="utf-8") as f:
            saved = json.load(f)
        have = {(c["name"], c["domain"], c.get("path", "/")) for c in ctx.cookies()}
        add = [c for c in saved if (c["name"], c["domain"], c.get("path", "/")) not in have]
        if add:
            ctx.add_cookies(add)
    except Exception:
        pass


def goto(page, url: str, pacer: Optional[Pacer], platform: str, wait_ms: int = 2500) -> None:
    if pacer:
        pacer.wait()
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_timeout(wait_ms)
    check_challenge(page, platform)


def page_fetch(page, url: str, method: str = "GET", body: Any = None, headers: Optional[dict] = None,
               pacer: Optional[Pacer] = None) -> Any:
    """在页面里用 fetch 调同源接口（自动带上该站 cookie），返回 JSON。只用于不需要前端签名的普通接口。"""
    if pacer:
        pacer.wait()
    res = page.evaluate(
        """async ([url, method, body, headers]) => {
            const opt = {method, headers: headers || {}, credentials: 'include'};
            if (body !== null && body !== undefined) opt.body = typeof body === 'string' ? body : JSON.stringify(body);
            const r = await fetch(url, opt);
            return {status: r.status, url: r.url, text: await r.text()};
        }""", [url, method, body, headers or {}])
    if GENERIC_CHALLENGE.search(res["url"]) or GENERIC_CHALLENGE.search(res["text"][:3000]):
        raise Blocked(f"接口返回验证页：{url[:100]}")
    return parse_jsonish(res["text"])


def scroll(page, times: int = 2, pause_ms: int = 1500, pacer: Optional[Pacer] = None, platform: str = "") -> None:
    for _ in range(times):
        if pacer:
            pacer.wait()
        page.mouse.wheel(0, 2200)
        page.wait_for_timeout(pause_ms)
    check_challenge(page, platform)


def save_raw(platform: str, name: str, obj: Any) -> str:
    """原始响应留档（本机 collectors/ota/data/，不入库），便于解析器出错时复查。"""
    d = os.path.join(RAW_DIR, platform, now().strftime("%Y%m%d"))
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, re.sub(r"[^\w.-]+", "_", name)[:80] + ".json")
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False, default=str) + "\n")
    return p


def first(d: Any, *paths: str, default: Any = None) -> Any:
    """按多个候选路径取值（'data.list'、'data.comments'…），接口字段名不稳定时用。"""
    for path in paths:
        cur = d
        ok = True
        for k in path.split("."):
            if isinstance(cur, dict) and k in cur:
                cur = cur[k]
            elif isinstance(cur, list) and k.isdigit() and int(k) < len(cur):
                cur = cur[int(k)]
            else:
                ok = False
                break
        if ok and cur not in (None, ""):
            return cur
    return default


Action = Callable[[], None]
