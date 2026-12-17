"""抖音指数采集：(a) 抖音指数（原巨量算数）登录会话，读页面自身接口；(b) TikHub 第三方“抖音热度”接口（配置了令牌时）。

(a) 2026-12-15 实测（未登录）：
    - trendinsight.oceanengine.com 显示“「巨量算数」产品现已升级为「抖音指数」”，跳转到抖音创作者中心
      https://creator.douyin.com/creator-micro/creator-count/…（aid 2906，抖音账号登录；二维码用抖音 App 扫，约 15–20 秒才渲染出来）。
    - 页面前端（count-fe）关键词趋势接口：POST /api/v2/index/get_multi_keyword_hot_trend（同系还有 get_keyword_valid_date、
      get_relation_word、get_portrait 等）。请求带页面生成的 msToken / X-Bogus / _signature；旧域名下 /api/v2/index/* 的响应是
      {"data": "<base64 密文>", "status": 0}，由前端混淆虚拟机（JSVMP）里的代码解密 —— 页面不像百度 ptbk 那样单独下发解密表。
    - 因此本模块只做“读页面收到的响应”：响应是明文 JSON 就解析入库；是密文就停止并在台账记 parser_broken（不逆向、不解密）。
      登录后的真实响应形态未能核验（无账号）。
(b) TikHub（https://docs.tikhub.io/443673033e0，Douyin-Index-API，文档 2026-07-21 版）：
    POST https://api.tikhub.io/api/v1/douyin/index/fetch_multi_keyword_hot_trend?keyword_list=a,b&start_date=YYYYMMDD&end_date=YYYYMMDD
         &app_name=aweme&region=（留空=全国），Authorization: Bearer <token>。返回字段文档未列出（"data": null 示例）→ 宽容解析。
    价格（2026-12-15 查 /api/v1/tikhub/user/get_endpoint_info）：0.003 美元/次，不可用免费额度、不打折，限速 10 次/秒。
    这是第三方数据服务转出的“抖音热度”，不是抖音官方指数：provider=tikhub，metric 用 TikHub 的接口名 multi_keyword_hot_trend（多序列时加 .字段名）。
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import time
import urllib.parse
from typing import Any, Callable, Iterator, Optional

import idx_common as C
from idx_common import IndexRow, Keyword, iter_dates, not_indexed_rows
from common import AuthExpired, Blocked, BudgetExhausted, CollectError, LayoutChanged    # collectors/ota/common.py

PLATFORM_KEY = "juliang"
WEB_VERSION = "juliang_web/api-v2-index-get_multi_keyword_hot_trend@2026-12-15"
TIKHUB_VERSION = "tikhub/douyin-index/fetch_multi_keyword_hot_trend@doc2026-07-21（第三方抖音热度，非官方指数）"
LOGIN_URL = "https://creator.douyin.com/"
INDEX_URL = "https://creator.douyin.com/creator-micro/creator-count/arithmetic-index/analysis?keyword={kw}&appName=aweme"
WEB_PATTERNS = [r"/api/v2/index/get_multi_keyword_hot_trend", r"/api/v2/index/get_keyword_valid_date", r"/api/v2/index/get_all_valid_date"]
QR_SELECTOR = "[class*=douyin-login] img[src^='data:image']"

TIKHUB_BASE = "https://api.tikhub.io"
TIKHUB_TREND = "/api/v1/douyin/index/fetch_multi_keyword_hot_trend"
TIKHUB_PRICE_DEFAULT = 0.003
TIKHUB_PRICES = os.path.join(C.ROOT, "monitor", "api_docs", "tikhub", "prices.json")
TIKHUB_METRIC = "multi_keyword_hot_trend"


class EncryptedResponse(LayoutChanged):
    """接口返回密文、页面没有单独下发解密表。按规则不逆向前端混淆代码，停止并记 parser_broken。"""


# =============================================================== 通用：从任意 JSON 里找“关键词 → 日序列”
KW_KEYS = ("keyword", "word", "key_word", "name", "query", "keyword_name")
DATE_KEYS = ("datetime", "date", "day", "date_time", "time", "timestamp", "dt", "x")
VAL_KEYS = ("index", "value", "hot", "hot_value", "index_value", "score", "search_index", "hot_index", "count", "y")
WEB_METRIC = {"hot_list": "douyin_composite", "hot_trend": "douyin_composite", "comprehensive": "douyin_composite", "composite": "douyin_composite",
              "search_hot_list": "douyin_search", "search_trend": "douyin_search", "search_list": "douyin_search", "search": "douyin_search"}
GENERIC_FIELDS = {"data", "list", "trend", "values", "points", "items", "series", "trend_list", "index_list"}


def _date(v: Any) -> str:
    if isinstance(v, (int, float)) and v > 1e8:
        x = v / 1000 if v > 1e12 else v
        return dt.datetime.fromtimestamp(x, C.CST).date().isoformat()
    s = str(v or "").strip()
    m = re.match(r"^(\d{4})-?(\d{2})-?(\d{2})", s)
    if m:
        try:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            return ""
    if s.isdigit() and len(s) >= 9:
        return _date(int(s))
    return ""


def _val(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        s = str(v).strip().replace(",", "")
        return None if s in ("", "-", "null", "None") else float(s)
    except ValueError:
        return None


def _points(lst: Any) -> Optional[list[tuple[str, Optional[float]]]]:
    """日序列：[{datetime, index}, …] 或 [[date, value], …]。不是序列返回 None；空列表返回 []。"""
    if not isinstance(lst, list):
        return None
    if not lst:
        return []
    out = []
    for p in lst:
        if isinstance(p, dict):
            dk = next((k for k in DATE_KEYS if k in p), None)
            vk = next((k for k in VAL_KEYS if k in p), None)
            if dk is None or vk is None:
                return None
            d = _date(p[dk])
            if not d:
                return None
            out.append((d, _val(p[vk])))
        elif isinstance(p, (list, tuple)) and len(p) == 2 and _date(p[0]):
            out.append((_date(p[0]), _val(p[1])))
        else:
            return None
    return out


def walk_series(o: Any, depth: int = 0) -> Iterator[tuple[str, str, list]]:
    """产出 (关键词, 序列字段名, [(日期, 值)])。字典里有关键词字段 + 至少一个“日序列”字段时视为一条关键词记录。"""
    if depth > 10:
        return
    if isinstance(o, dict):
        kw = next((str(o[k]) for k in KW_KEYS if isinstance(o.get(k), (str, int)) and str(o.get(k)).strip()), None)
        found = False
        if kw:
            for f, v in o.items():
                pts = _points(v)
                if pts is not None and f not in KW_KEYS:
                    found = True
                    yield kw, f, pts
        if not found:
            for f, v in o.items():
                # {"美食": [...]} 这种以关键词为键的写法
                pts = _points(v) if isinstance(v, list) and v and isinstance(v[0], (dict, list)) else None
                if pts and not kw and f not in GENERIC_FIELDS and f not in WEB_METRIC:
                    yield f, "data", pts
                else:
                    yield from walk_series(v, depth + 1)
    elif isinstance(o, list):
        for v in o:
            yield from walk_series(v, depth + 1)


def check_encrypted(j: Any, what: str) -> None:
    if isinstance(j, dict) and isinstance(j.get("data"), str) and len(j["data"]) >= 24 and re.fullmatch(r"[A-Za-z0-9+/=\s]+", j["data"]):
        raise EncryptedResponse(f"{what} 返回密文（{len(j['data'])} 字符 base64），页面未单独下发解密表；按规则不逆向前端代码，已停止")


def web_status(j: Any, what: str) -> None:
    if not isinstance(j, dict):
        raise LayoutChanged(f"{what} 响应不是 JSON")
    st = j.get("status", j.get("status_code", j.get("code", 0)))
    if st in (0, "0", 200, None):
        return
    msg = str(j.get("msg") or j.get("message") or j.get("status_msg") or "")
    if re.search(r"登录|login|session", msg, re.I):
        raise AuthExpired(f"{what}：{msg[:80]}")
    if re.search(r"验证|频繁|verify|captcha|风控", msg, re.I):
        raise Blocked(f"{what}：{msg[:80]}")
    raise CollectError(f"{what}：status {st} {msg[:100]}")


def rows_from_series(found: list[tuple[str, str, list]], keywords: list[Keyword], provider: str, metric_of: Callable[[str], str],
                     version: str, start: str, end: str) -> tuple[list[IndexRow], set[str]]:
    """返回 (行, 空序列的关键词)。窗口外日期丢弃；值为空的日期记 missing。"""
    brand = {k.keyword: k.brand for k in keywords}
    rows, empty = [], set()
    for kw, field, pts in found:
        if kw not in brand:
            continue
        if not pts:
            empty.add(kw)
            continue
        m = metric_of(field)
        for d, v in pts:
            if start <= d <= end:
                rows.append(IndexRow(d, provider, "抖音", m, kw, brand[kw], "全国", "all", v, "ok" if v is not None else "missing", version))
    return rows, empty - {r.keyword for r in rows}


def web_metric(field: str) -> str:
    return WEB_METRIC.get(field, "douyin_composite" if field in GENERIC_FIELDS else f"douyin_{field}")


def tikhub_metric(field: str) -> str:
    return TIKHUB_METRIC if field in GENERIC_FIELDS else f"{TIKHUB_METRIC}.{field}"


# =============================================================== (a) 抖音指数网页会话
class JuliangHooks:
    """登录判定用创作者中心页面自带的 /web/api/media/user/info/（2026-12-15 实测未登录返回 status_code 8“用户未登录”）。"""

    def _info(self, page) -> dict:
        from browser import page_fetch
        if not (page.url or "").startswith("https://creator.douyin.com"):
            page.goto(LOGIN_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
        return page_fetch(page, "https://creator.douyin.com/web/api/media/user/info/") or {}

    def is_logged_in(self, ctx, page):
        if page is None:
            return None                       # 扫码等待期间只看 sessionid 等 cookie
        return self._info(page).get("status_code") in (0, "0")

    def whoami(self, ctx, page):
        u = self._info(page).get("user") or {}
        return str(u.get("nickname") or u.get("unique_id") or "")

    def qr_prepare(self, page):
        """二维码由 douyin-login-new SDK 异步渲染，实测约 15–20 秒出现。"""
        try:
            page.wait_for_selector(QR_SELECTOR, state="visible", timeout=45000)
        except Exception:
            pass


def crawl_juliang_web(store, keywords: list[Keyword], days: int = 30, headless: bool = True, notifier=None, budget: Optional[int] = None,
                      log: Callable[[str], None] = print, allow_qr: bool = True) -> dict:
    from auth import LoginManager
    from browser import Pacer, Recorder, check_challenge, open_context, platform_cfg, save_raw
    from notify import Notifier
    ledger = C.LEDGER_NAME["douyin"]
    start, end = C.date_range(days)
    run_id = store.start_run(ledger, start, end)
    notifier = notifier or Notifier()
    url_tpl = platform_cfg(PLATFORM_KEY).get("index_url") or INDEX_URL
    errs = []
    try:
        with open_context(PLATFORM_KEY, headless=headless) as ctx:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            LoginManager(PLATFORM_KEY, ctx, notifier, hooks=JuliangHooks()).ensure(page, allow_qr=allow_qr)
            rec = Recorder(page, WEB_PATTERNS)
            pacer = Pacer(PLATFORM_KEY, budget)
            for k in keywords:
                key = f"juliang_web:{k.keyword}"
                try:
                    pacer.wait()
                    rec.take()
                    page.goto(url_tpl.format(kw=urllib.parse.quote(k.keyword)), wait_until="domcontentloaded")
                    items = []
                    t0 = time.time()
                    while time.time() - t0 < 30 and not any("get_multi_keyword_hot_trend" in i["url"] for i in items):
                        page.wait_for_timeout(1000)
                        items += rec.take()
                    check_challenge(page, PLATFORM_KEY)
                    save_raw(PLATFORM_KEY, f"web_{k.keyword}", [{"url": i["url"], "status": i["status"], "text": (i.get("text") or "")[:2000]} for i in items])
                    trend = [i for i in items if "get_multi_keyword_hot_trend" in i["url"]]
                    if not trend:
                        raise LayoutChanged("页面未发出 get_multi_keyword_hot_trend（未登录/页面改版/关键词无数据）")
                    found = []
                    for it in trend:
                        j = it.get("json")
                        web_status(j, "get_multi_keyword_hot_trend")
                        check_encrypted(j, "get_multi_keyword_hot_trend")
                        found += list(walk_series(j.get("data") if isinstance(j, dict) else j))
                    rows, empty = rows_from_series(found, [k], "juliang_web", web_metric, WEB_VERSION, start, end)
                    txt = ""
                    try:
                        txt = page.inner_text("body", timeout=3000)[:5000]
                    except Exception:
                        pass
                    # 只认“该关键词”的未收录提示（接口返回空序列，或页面文字里提示与关键词相邻）；页面别处的“暂无数据”不算，避免把解析失败写成未收录
                    kw = re.escape(k.keyword)
                    if not rows and (k.keyword in empty or re.search(rf"{kw}[^。\n]{{0,12}}(?:未收录|暂无数据|没有找到)|(?:未收录|暂无|没有找到)[^。\n]{{0,12}}{kw}", txt)):
                        rows = not_indexed_rows(k, "juliang_web", "抖音", "douyin_composite", start, end, ["all"], WEB_VERSION)
                        st = store.upsert(rows)
                        store.object_result(run_id, ledger, key, k.brand, "ok", rows, st, "not_indexed（抖音指数未收录）")
                        continue
                    if not rows:
                        raise LayoutChanged("响应里没有识别出该关键词的日序列")
                    st = store.upsert(rows)
                    store.object_result(run_id, ledger, key, k.brand, "ok", rows, st)
                except EncryptedResponse:
                    raise                                         # 所有关键词都会一样，整平台停止
                except (Blocked, AuthExpired):
                    raise
                except CollectError as e:
                    errs.append(f"{k.keyword}: {e}")
                    store.object_result(run_id, ledger, key, k.brand, e.status, [], {}, str(e))
                    if isinstance(e, BudgetExhausted):
                        break
        return store.finish_run(run_id, "ok", len(keywords), "；".join(errs)[:500], {"method": "juliang_web"})
    except CollectError as e:
        if not isinstance(e, AuthExpired):          # 登录失效 LoginManager 已经发过通知
            notifier.text(f"【指数采集】抖音指数网页采集停止：{e.status} {e}")
        return store.finish_run(run_id, e.status, len(keywords), str(e), {"method": "juliang_web"})
    except Exception as e:
        return store.finish_run(run_id, "error", len(keywords), f"{type(e).__name__}: {e}", {"method": "juliang_web"})


# =============================================================== (b) TikHub
def tikhub_price(path: str = TIKHUB_TREND) -> float:
    if os.path.exists(TIKHUB_PRICES):
        try:
            for r in json.load(open(TIKHUB_PRICES, encoding="utf-8")).get("data") or []:
                if r.get("endpoint_uri") == path:
                    return float(r["endpoint_cost"])
        except Exception:
            pass
    return TIKHUB_PRICE_DEFAULT


class TikHubClient:
    def __init__(self, token: str, http: Any = None, base: str = TIKHUB_BASE, timeout: int = 60):
        self.token, self.base, self.timeout = token, base, timeout
        if http is None:
            import requests
            http = requests.Session()
        self.http = http

    def hot_trend(self, keywords: list[str], start: str, end: str, app_name: str = "aweme", region: str = "") -> dict:
        params = {"keyword_list": ",".join(keywords), "start_date": start.replace("-", ""), "end_date": end.replace("-", ""),
                  "app_name": app_name, "region": region}
        r = self.http.post(self.base + TIKHUB_TREND, params=params, timeout=self.timeout,
                           headers={"Authorization": "Bearer " + self.token, "Accept": "application/json", "User-Agent": "cruise-monitor/1.0"})
        code = getattr(r, "status_code", 200)
        if code in (401, 403):
            raise AuthExpired(f"TikHub 令牌无效或无权限（HTTP {code}）")
        if code == 402:
            raise BudgetExhausted("TikHub 余额不足（HTTP 402）")
        if code != 200:
            raise CollectError(f"TikHub HTTP {code}: {str(getattr(r, 'text', ''))[:200]}")
        j = r.json()
        if j.get("code") not in (200, "200", None):
            raise CollectError(f"TikHub code {j.get('code')}: {str(j.get('message_zh') or j.get('message'))[:200]}")
        return j


def crawl_tikhub(store, keywords: list[Keyword], start: str, end: str, token: str, budget_usd: float = 0.05, batch: int = 5,
                 http: Any = None, log: Callable[[str], None] = print, sleep: Callable[[float], None] = time.sleep) -> dict:
    """按 batch 个词一组调用；每次调用前检查预算，超出即停（台账 partial）。"""
    ledger = C.LEDGER_NAME["douyin"]
    run_id = store.start_run(ledger, start, end)
    price = tikhub_price()
    groups = [keywords[i:i + batch] for i in range(0, len(keywords), batch)]
    detail = {"method": "tikhub", "endpoint": TIKHUB_TREND, "price_per_call_usd": price, "budget_usd": budget_usd,
              "planned_calls": len(groups), "est_cost_usd": round(len(groups) * price, 4), "calls": 0, "spent_usd": 0.0,
              "label": "第三方抖音热度（TikHub），不是抖音官方指数"}
    errs = []
    try:
        cli = TikHubClient(token, http=http)
        for g in groups:
            # 按次计费、与窗口天数无关；但同一天重复运行不再花钱：这组词截至 end 的数据已入库就跳过
            done = [k for k in g if store.c.execute("select 1 from index_daily where provider='tikhub' and keyword=? and date=? and status in ('ok','not_indexed')",
                                                    (k.keyword, end)).fetchone()]
            if len(done) == len(g):
                for k in g:
                    store.object_result(run_id, ledger, f"tikhub:{k.keyword}", k.brand, "ok", [], {"new": 0, "updated": 0}, f"截至{end}已入库，本次不重复调用")
                continue
            if detail["spent_usd"] + price > budget_usd + 1e-9:
                for k in g:
                    store.object_result(run_id, ledger, f"tikhub:{k.keyword}", k.brand, "partial", [], {}, f"预算 {budget_usd} 美元已用尽")
                errs.append(f"预算不足，未采 {','.join(k.keyword for k in g)}")
                continue
            try:
                j = cli.hot_trend([k.keyword for k in g], start, end)
            finally:
                detail["calls"] += 1
                detail["spent_usd"] = round(detail["calls"] * price, 4)
            _save_raw_tikhub(g, j)
            found = list(walk_series(j.get("data")))
            rows, empty = rows_from_series(found, g, "tikhub", tikhub_metric, TIKHUB_VERSION, start, end)
            got = {r.keyword for r in rows}
            # 2026-12-16 实测：抖音对没有热度数据的词直接不返回（单查“美维游轮”得到空列表、StatusCode 0；与“世纪游轮”同查只返回后者）。
            # 返回结构正常（data.hot_list 是列表且 BaseResp.StatusCode=0）时，缺的词 = 抖音未收录；结构不对才算解析失败。
            dd = j.get("data") if isinstance(j.get("data"), dict) else {}
            fmt_ok = isinstance(dd.get("hot_list"), list) and str((dd.get("BaseResp") or {}).get("StatusCode", "")) == "0"
            for k in g:
                mine = [r for r in rows if r.keyword == k.keyword]
                if k.keyword in empty or (k.keyword not in got and fmt_ok):
                    mine = not_indexed_rows(k, "tikhub", "抖音", TIKHUB_METRIC, start, end, ["all"], TIKHUB_VERSION)
                    st = store.upsert(mine)
                    store.object_result(run_id, ledger, f"tikhub:{k.keyword}", k.brand, "ok", mine, st,
                                        "not_indexed（返回空序列）" if k.keyword in empty else "not_indexed（抖音无该词热度数据：返回正常、列表里没有该词）")
                elif k.keyword not in got:
                    mine = [IndexRow(d, "tikhub", "抖音", TIKHUB_METRIC, k.keyword, k.brand, "全国", "all", None, "missing", TIKHUB_VERSION)
                            for d in iter_dates(start, end)]
                    st = store.upsert(mine)
                    store.object_result(run_id, ledger, f"tikhub:{k.keyword}", k.brand, "parser_broken", mine, st, "响应里没有该关键词")
                    errs.append(f"{k.keyword}: 响应里没有该关键词")
                else:
                    st = store.upsert(mine)
                    store.object_result(run_id, ledger, f"tikhub:{k.keyword}", k.brand, "ok", mine, st)
            sleep(0.3)
        return store.finish_run(run_id, "ok", len(keywords), "；".join(errs)[:500], detail)
    except CollectError as e:
        return store.finish_run(run_id, e.status, len(keywords), str(e), detail)
    except Exception as e:
        return store.finish_run(run_id, "error", len(keywords), f"{type(e).__name__}: {e}", detail)


def _save_raw_tikhub(group: list[Keyword], j: dict) -> None:
    d = os.path.join(C.DATA_DIR, "tikhub", dt.datetime.now(C.CST).strftime("%Y%m%d"))
    os.makedirs(d, exist_ok=True)
    name = re.sub(r"[^\w]+", "_", "_".join(k.keyword for k in group))[:60]
    with open(os.path.join(d, f"hot_trend_{name}.json"), "w", encoding="utf-8") as f:
        json.dump(j, f, ensure_ascii=False)


def tikhub_estimate(n_keywords: int, batch: int = 5) -> dict:
    calls = math.ceil(n_keywords / batch) if n_keywords else 0
    p = tikhub_price()
    return dict(calls=calls, price_per_call_usd=p, est_cost_usd=round(calls * p, 4))
