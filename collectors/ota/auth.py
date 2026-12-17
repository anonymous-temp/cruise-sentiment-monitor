"""登录态管理：检查 → 保活 → 自动恢复（短信验证码自动填入 / 扫码推送企业微信）→ 账号核对。

人工介入只剩一种情况：会话彻底失效且平台不接受短信登录时，运维群收到二维码，用采集专用账号的 App 扫一下。
平台要求滑块/图形验证时直接停止并通知，不做任何识别或绕过。

平台差异全部写在 config/platforms.yaml 的 login 段；平台模块可覆写 hooks（qr_prepare / is_logged_in / whoami）。
"""
from __future__ import annotations

import re
import subprocess
import time
from typing import Any, Optional

from browser import GENERIC_CHALLENGE, check_challenge, evidence, platform_cfg
from common import AuthExpired, Blocked, local_config, now
from notify import Notifier


class LoginManager:
    def __init__(self, platform: str, ctx, notifier: Optional[Notifier] = None, hooks: Any = None):
        self.platform = platform
        self.ctx = ctx
        self.cfg = platform_cfg(platform)
        self.login = self.cfg.get("login") or {}
        self.notifier = notifier or Notifier()
        self.hooks = hooks
        self.account = (local_config().get("accounts") or {}).get(platform) or {}
        self.display = self.cfg.get("display", platform)

    # ------------------------------------------------------------ 状态
    def _cookies(self) -> list[dict]:
        dom = self.login.get("cookie_domain", "")
        return [c for c in self.ctx.cookies() if not dom or dom in c.get("domain", "")]

    def cookie_days_left(self) -> Optional[float]:
        names = set(self.login.get("cookies_any") or [])
        exp = [c.get("expires", -1) for c in self._cookies() if c["name"] in names and c.get("value")]
        exp = [e for e in exp if e and e > 0]
        return round((max(exp) - time.time()) / 86400, 1) if exp else None

    def is_logged_in(self, page=None, probe: bool = True) -> bool:
        if self.hooks is not None and hasattr(self.hooks, "is_logged_in"):
            r = self.hooks.is_logged_in(self.ctx, page)
            if r is not None:
                return bool(r)
        names = set(self.login.get("cookies_any") or [])
        now_ts = time.time()
        have = any(c["name"] in names and c.get("value") and (c.get("expires", -1) in (-1, 0) or c["expires"] > now_ts) for c in self._cookies())
        if not have or not probe or not self.login.get("probe_url"):
            return have
        page = page or self.ctx.new_page()
        page.goto(self.login["probe_url"], wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
        check_challenge(page, self.platform, allow_login=True)
        rx = self.login.get("logged_out_url_regex")
        if rx and re.search(rx, page.url):
            return False
        txt = self.login.get("logged_out_text")
        if txt:
            try:
                if re.search(txt, page.inner_text("body", timeout=3000)[:4000]):
                    return False
            except Exception:
                pass
        return True

    # ------------------------------------------------------------ 主入口
    def ensure(self, page=None, wait_s: int = 900, allow_qr: bool = True) -> str:
        """已登录返回 'ok'；恢复成功返回 'relogged'；否则抛 AuthExpired / Blocked。"""
        page = page or (self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page())
        if self.is_logged_in(page):
            self._check_account(page)
            return "ok"
        errors = []
        if self.login.get("sms") and self.account.get("phone") and local_config().get("sms_provider"):
            try:
                if self.sms_login(page):
                    self._check_account(page)
                    self._notify(f"【采集登录】{self.display} 会话已失效，已用短信验证码自动重新登录。")
                    return "relogged"
            except Blocked:
                raise
            except Exception as e:
                errors.append(f"短信登录失败：{e}")
        if allow_qr and self.login.get("qr"):
            if self.qr_login(page, wait_s=wait_s):
                self._check_account(page)
                return "relogged"
            errors.append("二维码超时未扫")
        msg = "；".join(errors) or "未配置可用的登录方式"
        self._notify(f"【采集登录失效】{self.display}：{msg}。本平台本次未采集，报告会标注“未采到”。")
        raise AuthExpired(msg)

    # ------------------------------------------------------------ 扫码
    def qr_login(self, page, wait_s: int = 900) -> bool:
        q = self.login["qr"]
        page.goto(self.login.get("login_url") or self.login.get("probe_url"), wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        check_challenge(page, self.platform, allow_login=True)
        if self.hooks is not None and hasattr(self.hooks, "qr_prepare"):
            self.hooks.qr_prepare(page)
        for sel in q.get("pre_click") or []:
            try:
                page.locator(sel).first.click(timeout=5000)
                page.wait_for_timeout(1500)
            except Exception:
                pass
        deadline = time.time() + wait_s
        sent = 0
        while time.time() < deadline and sent <= int(q.get("max_refresh", 3)):
            png = self._qr_png(page, q)
            sent += 1
            app = q.get("app_name", self.display + "App")
            self.notifier.image(png)
            who = self.account.get("expected_name") or "采集专用账号"
            self._notify(f"【采集登录】{self.display} 需要扫码：请用 **{app}**（登录 {who}）扫描上图二维码并在手机上确认。"
                         f"二维码约 {q.get('ttl_s', 120)} 秒有效，过期会自动发新的。不要用个人账号扫码。", md=True)
            t_qr = time.time()
            while time.time() < min(deadline, t_qr + float(q.get("ttl_s", 120)) + 10):
                time.sleep(3)
                if self._looks_logged_in(page):
                    page.wait_for_timeout(3000)
                    for sel in q.get("post_click") or []:      # 如淘宝“保持登录”弹窗
                        try:
                            page.locator(sel).first.click(timeout=3000)
                            page.wait_for_timeout(1500)
                        except Exception:
                            pass
                    self._notify(f"【采集登录】{self.display} 扫码登录成功，会话已保存。")
                    return True
                if GENERIC_CHALLENGE.search(page.url):
                    evidence(page, self.platform, "login_challenge")
                    raise Blocked("扫码后出现验证页")
                exp = q.get("expired_text")
                if exp and self._text_has(page, exp):
                    break
            for sel in q.get("refresh_click") or []:
                try:
                    page.locator(sel).first.click(timeout=3000)
                    page.wait_for_timeout(2000)
                except Exception:
                    pass
            if not q.get("refresh_click"):
                page.reload(wait_until="domcontentloaded")
                page.wait_for_timeout(3000)
                if self.hooks is not None and hasattr(self.hooks, "qr_prepare"):   # 重载后页面状态丢失，需要再走一遍准备步骤
                    self.hooks.qr_prepare(page)
                for sel in q.get("pre_click") or []:
                    try:
                        page.locator(sel).first.click(timeout=5000)
                        page.wait_for_timeout(1500)
                    except Exception:
                        pass
        return False

    def _qr_png(self, page, q: dict) -> bytes:
        sel = q.get("selector")
        if sel:
            loc = page.locator(sel).first
            loc.wait_for(state="visible", timeout=int(q.get("wait_visible_ms", 20000)))   # 抖音二维码要 15–20 秒才出来，可在 platforms.yaml 调大
            page.wait_for_timeout(800)
            box = loc.bounding_box()
            if box and box["width"] >= 60:
                pad = 16
                try:
                    return page.screenshot(clip={"x": max(0, box["x"] - pad), "y": max(0, box["y"] - pad),
                                                 "width": box["width"] + 2 * pad, "height": box["height"] + 2 * pad})
                except Exception:
                    try:
                        return loc.screenshot()
                    except Exception:
                        pass
        return page.screenshot(full_page=False)     # 裁剪失败时退回整屏截图，扫码仍可用

    def _looks_logged_in(self, page) -> bool:
        ok_rx = self.login.get("logged_in_url_regex")
        if ok_rx and re.search(ok_rx, page.url or ""):
            return True
        return self.is_logged_in(page=None, probe=False)

    @staticmethod
    def _text_has(page, rx: str) -> bool:
        try:
            return bool(re.search(rx, page.inner_text("body", timeout=2000)[:5000]))
        except Exception:
            return False

    # ------------------------------------------------------------ 短信
    def sms_login(self, page) -> bool:
        """手机号 + 短信验证码。验证码由 sms_provider（采集专用手机卡的短信转发）提供，全程无人值守。"""
        s = self.login["sms"]
        page.goto(s.get("url") or self.login["login_url"], wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
        check_challenge(page, self.platform, allow_login=True)
        for sel in s.get("pre_click") or []:
            try:
                page.locator(sel).first.click(timeout=5000)
                page.wait_for_timeout(1000)
            except Exception:
                pass
        page.locator(s["phone_selector"]).first.fill(str(self.account["phone"]))
        for sel in s.get("agree_click") or []:
            try:
                page.locator(sel).first.check(timeout=2000)
            except Exception:
                try:
                    page.locator(sel).first.click(timeout=2000)
                except Exception:
                    pass
        t0 = time.time()
        page.locator(s["send_click"]).first.click()
        page.wait_for_timeout(2500)
        check_challenge(page, self.platform, allow_login=True)       # 点“发送验证码”后出现滑块 → 停止
        code = wait_sms_code(t0, self.platform)
        if not code:
            raise AuthExpired("120 秒内未收到短信验证码")
        page.locator(s["code_selector"]).first.fill(code)
        page.locator(s["submit_click"]).first.click()
        page.wait_for_timeout(5000)
        check_challenge(page, self.platform, allow_login=True)
        return self._looks_logged_in(page)

    # ------------------------------------------------------------ 账号核对、保活
    def _check_account(self, page) -> None:
        """防止有人用个人账号扫码：配置了 expected_name 时核对登录账号，不一致则清空会话并报错。"""
        want = self.account.get("expected_name")
        if not want or self.hooks is None or not hasattr(self.hooks, "whoami"):
            return
        try:
            who = self.hooks.whoami(self.ctx, page) or ""
        except Exception:
            return
        if who and want not in who:
            self.ctx.clear_cookies()
            self._notify(f"【采集登录】{self.display} 登录账号与采集专用账号不一致，已退出。请用采集专用账号重新扫码。")
            raise AuthExpired("登录账号不是采集专用账号")

    def keepalive(self, page=None) -> dict:
        """打开一次首页/个人页，让滚动续期的 cookie 刷新；返回剩余天数。"""
        page = page or (self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page())
        url = self.login.get("keepalive_url") or self.login.get("probe_url") or self.login.get("home_url")
        if url:
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
            check_challenge(page, self.platform, allow_login=True)
        return dict(logged_in=self.is_logged_in(page, probe=False), days_left=self.cookie_days_left())

    def _notify(self, msg: str, md: bool = False) -> None:
        (self.notifier.markdown if md else self.notifier.text)(msg)


def wait_sms_code(since_ts: float, platform: str, timeout: int = 120) -> str:
    """从短信转发源读取 since_ts 之后收到的 4–6 位验证码。

    ota.local.json:
      "sms_provider": {"type": "http", "url": "http://127.0.0.1:8765/sms?since={since}", "regex": "验证码[^0-9]{0,6}(\\d{4,6})"}
      或 {"type": "file", "path": "/var/lib/sms/inbox.txt"}   每行：<unix秒>\t<短信全文>
      或 {"type": "cmd", "cmd": "termux-sms-list -l 3"}       输出里取最新匹配
    """
    p = local_config().get("sms_provider") or {}
    rx = re.compile(p.get("regex", r"(?<!\d)(\d{4,6})(?!\d)"))
    end = time.time() + timeout
    while time.time() < end:
        txt = ""
        try:
            if p.get("type") == "http":
                import requests
                txt = requests.get(p["url"].format(since=int(since_ts), platform=platform), timeout=10).text
            elif p.get("type") == "file":
                with open(p["path"], encoding="utf-8") as f:
                    lines = [ln for ln in f.read().splitlines() if "\t" in ln and float(ln.split("\t", 1)[0]) >= since_ts]
                txt = "\n".join(ln.split("\t", 1)[1] for ln in lines)
            elif p.get("type") == "cmd":
                txt = subprocess.run(p["cmd"], shell=True, capture_output=True, text=True, timeout=20).stdout
        except Exception:
            txt = ""
        m = rx.findall(txt or "")
        if m:
            return m[-1] if isinstance(m[-1], str) else m[-1][0]
        time.sleep(5)
    return ""


def health(platform: str, ctx, notifier: Optional[Notifier] = None) -> dict:
    lm = LoginManager(platform, ctx, notifier)
    days = lm.cookie_days_left()
    warn = (platform_cfg(platform).get("login") or {}).get("renew_warn_days", 3)
    return dict(platform=platform, logged_in=lm.is_logged_in(probe=False), days_left=days,
                renew_soon=bool(days is not None and days < warn), checked_at=now().isoformat(timespec="seconds"))
