"""TikHub HTTP 客户端：价目表、单次/每日费用上限、按接口限速、429 退避、计费流水。

- 令牌只放请求头，不打印、不写日志；固定 User-Agent（TikHub 的 CDN 对 Python 默认 UA 返回 403）。
- 价格来自 config/prices.json（TikHub 公开价目的快照，`run_tikhub.py prices refresh` 刷新）；查不到的接口按 0.01 美元/次保守估算。
- 每次调用前检查：本次运行已花 + 单价 ≤ 运行上限，且 今日已花 + 单价 ≤ 每日上限；超出抛 BudgetExhausted（台账记 partial，干净停止）。
- 只在 HTTP 200 且业务 code=200 时记费用（TikHub 400/5xx 文档写明不扣费）；仍写一行 0 费用流水便于排障。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

import th_common as C

PRICES = os.path.join(C.CFG_DIR, "prices.json")
DEFAULT_PRICE = 0.01
PUBLIC_PRICE_URL = C.BASE_URL + "/api/v1/tikhub/user/get_all_endpoints_info"
SLOW_PREFIXES = ("/api/v1/wechat_", "/api/v1/xiaohongshu/")     # 微信/小红书接口上游较慢，文档建议超时 ≥30 秒


class TikHubError(Exception):
    status = "error"


class AuthError(TikHubError):
    status = "auth_expired"


class BudgetExhausted(TikHubError):
    status = "partial"


class RequestFailed(TikHubError):
    def __init__(self, msg: str, http_status: int = 0):
        super().__init__(msg)
        self.http_status = http_status


def load_prices(path: str = PRICES) -> dict:
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        j = json.load(f)
    return {r["endpoint_uri"]: r for r in (j.get("data") or [])}


def _rate_interval(rate: str) -> float:
    """'10/second' → 0.1 秒；'1/second' → 1 秒；认不出按 0.2 秒。"""
    try:
        n, unit = str(rate).split("/")
        per = {"second": 1.0, "minute": 60.0, "hour": 3600.0}.get(unit.strip().lower(), 1.0)
        return per / max(1.0, float(n))
    except Exception:
        return 0.2


class UrllibHTTP:
    """最小 HTTP 适配层（测试里替换为假实现）。返回 (status, text)。"""

    def request(self, method: str, url: str, params: Optional[dict], body: Optional[dict], headers: dict, timeout: float) -> tuple[int, str]:
        if params:
            url = url + "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers = {**headers, "Content-Type": "application/json"}
        elif method == "POST":
            data = b""
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "ignore")


class Client:
    def __init__(self, tok: str, store=None, run_id: str = "", run_cap_usd: float = 1.0, daily_cap_usd: float = 6.0,
                 http: Any = None, prices: Optional[dict] = None, sleep: Callable[[float], None] = time.sleep,
                 dry_run: bool = False, log: Callable[[str], None] = print, max_retries: int = 3):
        self.tok, self.store, self.run_id = tok, store, run_id
        self.run_cap, self.daily_cap = float(run_cap_usd), float(daily_cap_usd)
        self.http = http or UrllibHTTP()
        self.prices = load_prices() if prices is None else prices
        self.sleep, self.dry_run, self.log, self.max_retries = sleep, dry_run, log, max_retries
        self.spent = 0.0
        self.calls = 0
        self.by_endpoint: dict[str, dict] = {}
        self._last: dict[str, float] = {}

    # ------------------------------------------------------------ 价格 / 预算
    def price(self, path: str) -> float:
        r = self.prices.get(path)
        return float(r["endpoint_cost"]) if r and r.get("endpoint_cost") is not None else DEFAULT_PRICE

    def can_afford(self, path: str, n: int = 1) -> bool:
        p = self.price(path) * n
        day = self.store.spent_today() if self.store is not None else self.spent
        return self.spent + p <= self.run_cap + 1e-9 and day + p <= self.daily_cap + 1e-9

    def check_budget(self, path: str) -> None:
        p = self.price(path)
        if self.spent + p > self.run_cap + 1e-9:
            raise BudgetExhausted(f"本次运行费用上限 {self.run_cap} 美元已到（已花 {self.spent:.4f}）")
        if self.store is not None:
            day = self.store.spent_today()
            if day + p > self.daily_cap + 1e-9:
                raise BudgetExhausted(f"今日费用上限 {self.daily_cap} 美元已到（今日已花 {day:.4f}）")

    def summary(self) -> dict:
        return dict(calls=self.calls, spent_usd=round(self.spent, 4), run_cap_usd=self.run_cap, daily_cap_usd=self.daily_cap,
                    by_endpoint={k: dict(v, cost=round(v["cost"], 4)) for k, v in sorted(self.by_endpoint.items())})

    # ------------------------------------------------------------ 调用
    def _throttle(self, path: str) -> None:
        gap = _rate_interval((self.prices.get(path) or {}).get("rate_limit", "5/second"))
        wait = self._last.get(path, 0) + gap - time.monotonic()
        if wait > 0:
            self.sleep(wait)
        self._last[path] = time.monotonic()

    def get(self, path: str, params: Optional[dict] = None) -> dict:
        return self.call("GET", path, params=params)

    def post(self, path: str, body: Optional[dict] = None) -> dict:
        return self.call("POST", path, body=body or {})

    def post_q(self, path: str, params: Optional[dict] = None) -> dict:
        """POST + 查询参数（抖音指数系列接口参数在 URL 上）。"""
        return self.call("POST", path, params=params)

    def call(self, method: str, path: str, params: Optional[dict] = None, body: Optional[dict] = None) -> dict:
        if not self.tok and not self.dry_run:
            raise AuthError("没有 TikHub 令牌（TIKHUB_API_TOKEN 或 monitor/api_docs/api_config.local.json 的 tikhub.token）")
        self.check_budget(path)
        if self.dry_run:
            self._account(path, self.price(path), 0, True, "dry-run（未请求）")
            return {}
        headers = {"Authorization": "Bearer " + self.tok, "Accept": "application/json", "User-Agent": C.USER_AGENT}
        timeout = 60.0 if path.startswith(SLOW_PREFIXES) else 40.0
        backoff = 2.0
        last_err = ""
        for attempt in range(self.max_retries + 1):
            self._throttle(path)
            try:
                status, text = self.http.request(method, C.BASE_URL + path, params, body, headers, timeout)
            except Exception as e:            # 网络异常：退避重试（超时也可能已扣费，TikHub 文档提示；这里不记费用、只记流水）
                last_err = f"{type(e).__name__}: {str(e)[:150]}"
                self._account(path, 0.0, 0, False, last_err)
                if attempt < self.max_retries:
                    self.sleep(backoff)
                    backoff *= 2
                    continue
                raise RequestFailed(last_err)
            if status == 429:
                self._account(path, 0.0, status, False, "429 限速，退避")
                if attempt < self.max_retries:
                    self.sleep(backoff)
                    backoff *= 2
                    continue
                raise RequestFailed("TikHub 429 限速，重试后仍失败", status)
            if status in (401, 403):
                self._account(path, 0.0, status, False, "鉴权失败")
                raise AuthError(f"TikHub 令牌无效或无权限（HTTP {status}）")
            if status == 402:
                self._account(path, 0.0, status, False, "余额不足")
                raise BudgetExhausted("TikHub 账户余额不足（HTTP 402）")
            try:
                j = json.loads(text) if text else {}
            except ValueError:
                j = {}
            if status == 200 and j.get("code") in (200, "200", None):
                self._account(path, self.price(path), status, True, "")
                return j
            det = j.get("detail") if isinstance(j.get("detail"), dict) else {}
            msg = str(det.get("message_zh") or j.get("message_zh") or j.get("message") or text)[:160]
            self._account(path, 0.0, status, False, f"HTTP {status}: {msg}")
            last_err = f"HTTP {status}: {msg}"
            if (status >= 500 or status == 400) and attempt < 1:   # 上游偶发失败（TikHub 400 文案即“请重试”，不扣费）：只重试一次
                self.sleep(2.0)
                continue
            raise RequestFailed(f"{path} {last_err}", status)
        raise RequestFailed(last_err or "unknown")

    def _account(self, path: str, cost: float, status: int, ok: bool, note: str) -> None:
        if ok:
            self.spent += cost
            self.calls += 1
            e = self.by_endpoint.setdefault(path, dict(calls=0, cost=0.0))
            e["calls"] += 1
            e["cost"] += cost
        if self.store is not None and not self.dry_run:
            self.store.log_call(self.run_id, path, cost, status, ok, note)


def refresh_prices(out: str = PRICES, http: Any = None, prefixes: tuple = ("/api/v1/douyin/", "/api/v1/xiaohongshu/", "/api/v1/kuaishou/",
                   "/api/v1/weibo/", "/api/v1/bilibili/", "/api/v1/zhihu/", "/api/v1/wechat", "/api/v1/tikhub/")) -> int:
    """拉 TikHub 公开价目（免令牌）→ 只保留国内平台接口 → 写 config/prices.json（原子替换）。"""
    http = http or UrllibHTTP()
    status, text = http.request("GET", PUBLIC_PRICE_URL, None, None, {"Accept": "application/json", "User-Agent": C.USER_AGENT}, 60)
    if status != 200:
        raise RequestFailed(f"价目接口 HTTP {status}", status)
    j = json.loads(text)
    rows = [r for r in (j.get("data") or []) if str(r.get("endpoint_uri", "")).startswith(prefixes)]
    if not rows:
        raise RequestFailed("价目接口返回为空")
    keep = ("endpoint_uri", "endpoint_cost", "allow_free_credit", "allow_discount", "rate_limit", "endpoint_type")
    snap = dict(source=PUBLIC_PRICE_URL, fetched_at=C.now_iso(), unit="USD/次",
                data=sorted(({k: r.get(k) for k in keep} for r in rows), key=lambda r: r["endpoint_uri"]))
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, indent=0)
    os.replace(tmp, out)
    return len(rows)
