"""百度指数采集：(a) 百度营销商业 API（IndexApiService，需购买配额）；(b) index.baidu.com 登录会话（页面自身接口）。

(a) 官方 API —— 文档：dev2.baidu.com 开发文档 › 工具 › 百度指数（pageId 103441/103376/103377/103374/103375/103849，
    请求格式 100141、返回格式 100142，2026-12-15 抓取核对）：
    - 地址 https://api.baidu.com/json/sms/service/IndexApiService/<方法>，一律 HTTP POST，Content-Type: application/json;charset=utf-8
    - 请求体 {"header": {"userName": 账户名, "accessToken": 令牌}, "body": {...}}
    - 响应体 {"header": {"status": 0 成功/1 部分失败/2 全部失败/3 系统错误, "desc", "failures": [{code, message, position}]},
              "body": {"data": [ {...} ]}}
    - checkKeywords  body {"keyword": [≤100 个，每个≤20 字]} → data[0].match: KeywordInfo[]（示例里是二层数组）{keyword, status 1已收录/0未收录}
    - createTask     body {"datasource": "search"|"feed", "dateRange": {"start","end"} (yyyy-MM-dd，end≤T-1),
                           "device": ["all"] 或 ["pc","mobile"] 的子集（all 不能与 pc/mobile 同传）,
                           "region": {"isAll": true} 或 {"province": [...], "city": [...], "isAll": false}, "keyword": [1..100]}
                     → data[0] {taskId, quotaAvailable, quotaFreeze}。提交即冻结配额 = 词数×天数×地域数×设备数（无数据部分完成后返还）
    - getResult      body {"taskId"} → data[0] {status running|finished|expired, quotaCost, quotaReturn, quotaAvailable, quotaFreeze,
                     resultUrl（完成后才有；只能访问一次，完成后 48 小时内可再次调用拿新地址）}；文档建议每 30–60 秒轮询一次
    - refreshAccessToken body {} → data[0] {accessToken, accessTokenExpireTime}；令牌有效期 24 小时，过期后只能到百度指数官网 API 页手动取
    - 免配额联调组合：datasource=search，2020-01-01~2020-01-31，关键词“百度指数”，全国，设备 all/pc/mobile 任一（selftest 用它）
    结果文件格式文档未说明（示例地址是 .zip）：parse_result_file() 兼容 zip 内 csv/xlsx/json、长表/宽表，首个真实文件到手后需核对。

(b) 网页会话 —— 打开 index.baidu.com 趋势页，由页面自己发出带 Cipher-Text 的 /api/SearchApi/index、/api/FeedSearchApi/getFeedIndex，
    再请求 /Interface/ptbk?uniqid=… 拿到本次的解密表（页面正常显示就是这样做的），我们只读页面收到的响应并用同一张表还原数字。
    2026-12-15 实测（未登录）：pcPass → isLogin 0；ptbk / checkWordsExists → status 10000 "not login"；
    不经页面、直接 fetch /api/SearchApi/index（无 Cipher-Text）→ status 10018“疑似存在异常访问行为” —— 所以绝不直接调接口，遇 10018 即停止。
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
import time
import zipfile
from typing import Any, Callable, Iterable, Optional

import idx_common as C
from idx_common import IndexRow, Keyword, iter_dates, not_indexed_rows
from common import AuthExpired, Blocked, CollectError, LayoutChanged   # collectors/ota/common.py

API_BASE = "https://api.baidu.com/json/sms/service/IndexApiService/"
API_VERSION = "baidu_api/IndexApiService@doc2022-05"
WEB_VERSION = "baidu_web/SearchApi+FeedSearchApi+ptbk@2026-12-15"
PLATFORM_KEY = "baidu_index"          # collectors/ota/config/platforms.yaml
EARLIEST = {("search", "pc"): "2006-01-01", ("search", "mobile"): "2011-01-01", ("search", "all"): "2011-01-01", ("feed", "all"): "2017-07-03"}
METRIC = {"search": "search_index", "feed": "feed_index"}
DEVICE_OUT = {"all": "all", "pc": "pc", "mobile": "wise", "wise": "wise"}


class BaiduApiError(CollectError):
    status = "error"

    def __init__(self, msg: str, codes: Optional[list] = None, definitive: bool = False):
        super().__init__(msg)
        self.codes = codes or []
        self.definitive = definitive     # True = 接口明确拒绝（可确认未创建任务）；网络/网关错误为 False（结果未知）


# =============================================================== (a) 官方 API
class BaiduIndexAPI:
    def __init__(self, user_name: str, access_token: str, http: Any = None, base: str = API_BASE, timeout: int = 60):
        self.user_name, self.access_token = user_name, access_token
        self.base, self.timeout = base, timeout
        if http is None:
            import requests
            http = requests.Session()
        self.http = http

    def build_request(self, body: dict) -> dict:
        return {"header": {"userName": self.user_name, "accessToken": self.access_token}, "body": body}

    def call(self, method: str, body: dict) -> list[dict]:
        r = self.http.post(self.base + method, data=json.dumps(self.build_request(body), ensure_ascii=False).encode("utf-8"),
                           headers={"Content-Type": "application/json;charset=utf-8", "Accept": "application/json"}, timeout=self.timeout)
        if getattr(r, "status_code", 200) != 200:   # 网关超时等：服务端可能已执行，结果未知
            raise BaiduApiError(f"{method} HTTP {r.status_code}: {str(getattr(r, 'text', ''))[:200]}")
        j = r.json()
        h = j.get("header") or {}
        data = (j.get("body") or {}).get("data")
        if data is None and "data" in j:        # 文档示例只写了 body 内部；两种外层都接受
            data = j["data"]
        if h.get("status") not in (0, None):
            fails = h.get("failures") or []
            codes = [f.get("code") for f in fails]
            if h.get("status") == 1 and data:     # 部分失败但有数据（如 createTask 已返回 taskId）：照常返回，失败项记日志
                print(f"WARN {method} 部分失败：{fails}"[:300])
                return data
            raise BaiduApiError(f"{method} header.status={h.get('status')} {h.get('desc', '')} {fails}"[:400], codes, definitive=not data)
        return data or []

    # -------------------------------------------------------- 方法
    def check_keywords(self, words: list[str]) -> dict[str, bool]:
        out: dict[str, bool] = {}
        for i in range(0, len(words), 100):
            data = self.call("checkKeywords", {"keyword": words[i:i + 100]})
            for item in _flatten(d.get("match") for d in data):
                if isinstance(item, dict) and "keyword" in item:
                    out[str(item["keyword"])] = int(item.get("status", 0)) == 1
        return out

    def create_task(self, body: dict) -> dict:
        validate_task_body(body)
        data = self.call("createTask", body)
        if not data or not data[0].get("taskId"):
            raise BaiduApiError(f"createTask 未返回 taskId：{data}")
        return data[0]

    def get_result(self, task_id: str) -> dict:
        data = self.call("getResult", {"taskId": str(task_id)})
        if not data:
            raise BaiduApiError("getResult 返回空")
        return data[0]

    def refresh_access_token(self) -> dict:
        data = self.call("refreshAccessToken", {})
        if not data or not data[0].get("accessToken"):
            raise BaiduApiError(f"refreshAccessToken 未返回新令牌：{data}")
        self.access_token = data[0]["accessToken"]
        return data[0]

    def download(self, url: str, dest: str) -> str:
        r = self.http.get(url, timeout=max(self.timeout, 120))
        if getattr(r, "status_code", 200) != 200:
            raise BaiduApiError(f"结果文件下载失败 HTTP {r.status_code}")
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest + ".part", "wb") as f:
            f.write(r.content)
        os.replace(dest + ".part", dest)
        return dest


def _flatten(x: Any) -> Iterable:
    if isinstance(x, (list, tuple)) or (hasattr(x, "__iter__") and not isinstance(x, (str, bytes, dict))):
        for y in x:
            yield from _flatten(y)
    elif x is not None:
        yield x


def task_body(datasource: str, start: str, end: str, devices: list[str], words: list[str], region: Optional[dict] = None) -> dict:
    return {"datasource": datasource, "dateRange": {"start": start, "end": end}, "device": list(devices),
            "region": region or {"isAll": True}, "keyword": list(words)}


def validate_task_body(b: dict) -> None:
    if b.get("datasource") not in ("search", "feed"):
        raise ValueError("datasource 只能是 search / feed")
    dev = b.get("device") or []
    if not 1 <= len(dev) <= 2 or any(d not in ("pc", "mobile", "all") for d in dev) or ("all" in dev and len(dev) > 1):
        raise ValueError("device 取 ['all'] 或 pc/mobile 的组合（all 不能与 pc/mobile 同传）")
    kws = b.get("keyword") or []
    if not 1 <= len(kws) <= 100 or any(len(k) > 20 for k in kws):
        raise ValueError("keyword 1–100 个，每个不超过 20 字")
    s, e = b["dateRange"]["start"], b["dateRange"]["end"]
    if s > e or e > (C.today() - dt.timedelta(days=1)).isoformat():
        raise ValueError(f"dateRange {s}~{e} 非法（结束日期不能晚于 T-1）")
    for d in dev:
        lo = EARLIEST.get((b["datasource"], d), "2006-01-01")
        if s < lo:
            raise ValueError(f"{b['datasource']}/{d} 最早可选 {lo}")


def task_key(body: dict) -> str:
    canon = dict(body, keyword=sorted(body["keyword"]))
    return "baidu_api:" + hashlib.sha1(json.dumps(canon, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]


# -------------------------------------------------------------- 结果文件解析（格式未文档化 → 宽容解析）
SYN = {
    "keyword": ["关键词", "关键字", "keyword", "word", "词"],
    "date": ["日期", "时间", "date", "day", "日期时间"],
    "device": ["设备", "终端", "平台", "设备类型", "device", "terminal"],
    "region": ["地域", "地区", "区域", "省份", "城市", "region", "area"],
    "value": ["指数", "指数值", "搜索指数", "资讯指数", "数值", "index", "value"],
}
DEVICE_SYN = {"all": "all", "全部": "all", "整体": "all", "pc+移动": "all", "pc+wise": "all", "pc": "pc", "计算机": "pc", "电脑": "pc",
              "mobile": "wise", "移动": "wise", "移动端": "wise", "wise": "wise", "pc端": "pc"}
DATE_RX = re.compile(r"^\s*(\d{4})[-/.年]?(\d{1,2})[-/.月]?(\d{1,2})日?\s*$")


def _norm_date(v: Any) -> str:
    s = str(v).strip()
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    m = DATE_RX.match(s[:10] if len(s) >= 10 and s[4] in "-/." else s)
    if not m:
        return ""
    y, mo, d = m.groups()
    try:
        return dt.date(int(y), int(mo), int(d)).isoformat()
    except ValueError:
        return ""


def _num(v: Any) -> Optional[float]:
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if s in ("", "-", "--", "null", "None", "nan", "NaN"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _read_tables(name: str, raw: bytes) -> list[list[dict]]:
    low = name.lower()
    if low.endswith((".xlsx", ".xls")):
        import pandas as pd
        out = []
        for _, df in pd.read_excel(io.BytesIO(raw), sheet_name=None, dtype=str).items():
            out.append(df.where(df.notna(), None).to_dict("records"))
        return out
    if low.endswith(".json"):
        j = json.loads(raw.decode("utf-8-sig"))
        if isinstance(j, dict):
            j = j.get("data") or j.get("rows") or j.get("list") or [j]
        return [j if isinstance(j, list) else [j]]
    for enc in ("utf-8-sig", "gb18030"):
        try:
            txt = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise LayoutChanged(f"{name}：无法识别文本编码")
    first = txt.splitlines()[0] if txt else ""
    delim = "\t" if first.count("\t") > first.count(",") else ","
    return [list(csv.DictReader(io.StringIO(txt), delimiter=delim))]


def _colmap(cols: list[str]) -> dict[str, str]:
    m = {}
    for std, alts in SYN.items():
        for c in cols:
            cl = str(c).strip().lower()
            if cl in [a.lower() for a in alts] or (std == "value" and "指数" in cl and std not in m):
                m.setdefault(std, c)
    return m


def parse_result_file(path: str, datasource: str, requested_devices: list[str], brand_of: dict[str, str],
                      start: str, end: str) -> list[IndexRow]:
    """结果文件 → IndexRow。识别不了的布局抛 LayoutChanged（原文件保留在 collectors/index/data/baidu_api/）。"""
    with open(path, "rb") as f:
        raw = f.read()
    members: list[tuple[str, bytes]] = []
    if zipfile.is_zipfile(io.BytesIO(raw)):
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            members = [(n, z.read(n)) for n in z.namelist() if not n.endswith("/") and not os.path.basename(n).startswith(".")]
    else:
        members = [(os.path.basename(path), raw)]
    default_dev = DEVICE_OUT[requested_devices[0]] if len(requested_devices) == 1 else ""
    metric = METRIC[datasource]
    rows: list[IndexRow] = []
    seen_cols = []
    for name, data in members:
        hint_dev = next((v for k, v in DEVICE_SYN.items() if re.search(rf"(^|[_\-\s/]){re.escape(k)}([_\-\s.]|$)", name.lower())), "")
        for table in _read_tables(name, data):
            if not table:
                continue
            cols = list(table[0].keys())
            seen_cols.append(cols)
            cm = _colmap(cols)
            date_cols = [c for c in cols if _norm_date(c)]
            if "keyword" in cm and "date" in cm and "value" in cm:                       # 长表
                for rec in table:
                    kw = str(rec.get(cm["keyword"]) or "").strip()
                    d = _norm_date(rec.get(cm["date"]))
                    if not kw or not d:
                        continue
                    dev = DEVICE_SYN.get(str(rec.get(cm["device"]) or "").strip().lower(), "") if "device" in cm else ""
                    reg = str(rec.get(cm["region"]) or "").strip() if "region" in cm else ""
                    rows.append(_row(d, metric, kw, brand_of, reg or "全国", dev or hint_dev or default_dev, _num(rec.get(cm["value"])), API_VERSION))
            elif "keyword" in cm and date_cols:                                             # 宽表：每个日期一列
                for rec in table:
                    kw = str(rec.get(cm["keyword"]) or "").strip()
                    if not kw:
                        continue
                    dev = DEVICE_SYN.get(str(rec.get(cm["device"]) or "").strip().lower(), "") if "device" in cm else ""
                    reg = str(rec.get(cm["region"]) or "").strip() if "region" in cm else ""
                    for c in date_cols:
                        rows.append(_row(_norm_date(c), metric, kw, brand_of, reg or "全国", dev or hint_dev or default_dev, _num(rec.get(c)), API_VERSION))
    if not rows:
        raise LayoutChanged(f"百度指数结果文件布局无法识别：{os.path.basename(path)} 列={seen_cols[:3]}")
    if any(not r.device for r in rows):
        raise LayoutChanged("结果文件里没有设备列，且请求了多个设备，无法区分 pc / 移动")
    rows = [r for r in rows if start <= r.date <= end]
    # 请求了但文件里没有的（已收录词）记为 missing，不补 0
    have = {(r.keyword, r.device, r.date) for r in rows}
    devs = sorted({DEVICE_OUT[d] for d in requested_devices})
    for kw in brand_of:
        for dev in devs:
            for d in iter_dates(start, end):
                if (kw, dev, d) not in have:
                    rows.append(IndexRow(d, "baidu_api", "百度", metric, kw, brand_of.get(kw, ""), "全国", dev, None, "missing", API_VERSION))
    return rows


def _row(d: str, metric: str, kw: str, brand_of: dict, region: str, device: str, value: Optional[float], ver: str) -> IndexRow:
    return IndexRow(d, "baidu_api", "百度", metric, kw, brand_of.get(kw, ""), region, device, value,
                    "ok" if value is not None else "missing", ver)


# -------------------------------------------------------------- 令牌（24 小时有效，每次运行先续期）
AUTH_STATE = "baidu_api_auth.json"


def effective_token(cred: dict) -> str:
    p = os.path.join(C.DATA_DIR, AUTH_STATE)
    if os.path.exists(p):
        try:
            st = json.load(open(p, encoding="utf-8"))
            if st.get("userName") == cred["userName"] and st.get("accessToken") and st.get("source_token_sha") == _sha(cred["accessToken"]):
                return st["accessToken"]
        except Exception:
            pass
    return cred["accessToken"]


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[:16]


def refresh_token(api: BaiduIndexAPI, cred: dict, min_age_h: float = 12) -> dict:
    """距上次续期超过 min_age_h 小时就调 refreshAccessToken，新令牌写入 data/baidu_api_auth.json（权限 600）。
    配置文件里的令牌被人工更换后（source_token_sha 变化）以配置为准。"""
    p = os.path.join(C.DATA_DIR, AUTH_STATE)
    st = {}
    if os.path.exists(p):
        try:
            st = json.load(open(p, encoding="utf-8"))
        except Exception:
            st = {}
    if st.get("source_token_sha") == _sha(cred["accessToken"]) and st.get("refreshed_ts") and time.time() - st["refreshed_ts"] < min_age_h * 3600:
        return dict(refreshed=False, expire=st.get("accessTokenExpireTime"))
    r = api.refresh_access_token()
    os.makedirs(C.DATA_DIR, exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(dict(userName=cred["userName"], accessToken=r["accessToken"], accessTokenExpireTime=r.get("accessTokenExpireTime"),
                       refreshed_ts=time.time(), source_token_sha=_sha(cred["accessToken"])), f)
    os.chmod(p + ".tmp", 0o600)
    os.replace(p + ".tmp", p)
    return dict(refreshed=True, expire=r.get("accessTokenExpireTime"))


# -------------------------------------------------------------- 任务编排（付费任务不重复提交，中断后续轮询）
class BaiduApiRunner:
    def __init__(self, api: BaiduIndexAPI, store, poll_s: float = 60, max_wait_s: float = 1800, sleep: Callable[[float], None] = time.sleep,
                 allow_resubmit_expired: bool = False, log: Callable[[str], None] = print):
        self.api, self.store, self.poll_s, self.max_wait_s, self.sleep = api, store, poll_s, max_wait_s, sleep
        self.allow_resubmit_expired = allow_resubmit_expired
        self.log = log

    def ensure_task(self, body: dict) -> dict:
        """返回任务记录（含 task_id）。已提交过同一请求则直接复用，不再提交。"""
        validate_task_body(body)                 # 先校验再写“提交中”标记，避免参数错误被误记成“结果未知”
        key = task_key(body)
        t = self.store.task_get(key)
        if t and t.get("status") == "submitting":
            raise BaiduApiError(f"任务 {key} 上次提交时中断，无法确认是否已扣配额。请到百度指数 API 页面核对；"
                                f"确认未提交后执行 run_index.py tasks --abandon {key}")
        if t and t.get("status") == "expired" and not self.allow_resubmit_expired:
            raise BaiduApiError(f"任务 {t.get('task_id')} 已过期且结果未取回；重新提交会再次消耗配额，需加 --allow-resubmit-expired")
        if t and t.get("task_id") and t.get("status") != "expired":
            self.log(f"复用已提交任务 {t['task_id']}（{t['status']}），不重复提交")
            return t
        self.store.task_put(key, provider="baidu_api", request=json.dumps(body, ensure_ascii=False, sort_keys=True), status="submitting",
                            task_id=None, error=None)
        try:
            r = self.api.create_task(body)
        except Exception as e:
            # 只有接口明确拒绝（有错误码、无返回数据）才能确认未创建任务；网络/网关错误、缺 taskId 都保留“提交中”标记，
            # 下次运行会阻止重复提交，需人工到百度指数 API 页面核对后 tasks --abandon（避免重复扣配额）
            if isinstance(e, BaiduApiError) and e.definitive:
                self.store.task_put(key, status="abandoned", error=str(e)[:300])
            else:
                self.store.task_put(key, error=f"提交结果未知：{e}"[:300])
            raise
        self.store.task_put(key, task_id=str(r["taskId"]), status="running", quota_freeze=r.get("quotaFreeze"))
        self.log(f"已提交任务 {r['taskId']}：冻结配额 {r.get('quotaFreeze')}，剩余可用 {r.get('quotaAvailable')}")
        return self.store.task_get(key)

    def wait_result(self, t: dict) -> Optional[str]:
        """轮询到完成并下载结果文件；超时返回 None（任务保留为 running，下次运行继续轮询）。"""
        key = t["task_key"]
        if t.get("status") in ("downloaded", "parsed") and t.get("result_path") and os.path.exists(t["result_path"]):
            return t["result_path"]
        deadline = time.time() + self.max_wait_s
        first = True
        while True:
            if not first:
                self.sleep(self.poll_s)
            first = False
            r = self.api.get_result(t["task_id"])
            st = r.get("status")
            if st == "finished":
                dest = os.path.join(C.DATA_DIR, "baidu_api", f"{t['task_id']}.zip")
                self.api.download(r["resultUrl"], dest)
                self.store.task_put(key, status="downloaded", result_path=dest, quota_cost=r.get("quotaCost"))
                self.log(f"任务 {t['task_id']} 完成：实际消耗 {r.get('quotaCost')}，返还 {r.get('quotaReturn')}，剩余 {r.get('quotaAvailable')}")
                return dest
            if st == "expired":
                self.store.task_put(key, status="expired", error="结果已过期（完成后 48 小时内未取回）")
                raise BaiduApiError(f"任务 {t['task_id']} 已过期")
            if time.time() >= deadline:
                self.store.task_put(key, status="running")
                return None


RECENT_RETRY_DAYS = 3   # 百度 12–16 点才更新 T-1：最近 3 天内的“缺失”允许重买，更早的缺失视为百度确实没有，不再花配额


def missing_window(store, provider: str, metric: str, words: list[str], devices: list[str], start: str, end: str) -> Optional[tuple[str, str]]:
    """返回需要购买的最小窗口；None = 不需要提交新任务。

    已经有记录的日期不再重买：ok 当然不买；not_indexed（checkKeywords 判定未收录）和更早的 missing（已解析过的结果文件里就没有）
    重买也拿不到，只会每天重复扣 30 天的配额。只有“没有记录”或“最近 3 天内的 missing（数据尚未更新）”才算缺。"""
    import datetime as _dt
    recent = (_dt.date.fromisoformat(end) - _dt.timedelta(days=RECENT_RETRY_DAYS - 1)).isoformat()
    devs = [DEVICE_OUT[d] for d in devices]
    need = []
    for d in iter_dates(start, end):
        for w in words:
            for dev in devs:
                r = store.c.execute("select status from index_daily where date=? and provider=? and metric=? and keyword=? and region='全国' and device=?",
                                    (d, provider, metric, w, dev)).fetchone()
                if r is None or (r["status"] == "missing" and d >= recent):
                    need.append(d)
                    break
            else:
                continue
            break
    return (min(need), end) if need else None


def drain_open_tasks(runner: BaiduApiRunner, store, brand_of: dict[str, str], log: Callable[[str], None] = print) -> tuple[dict, list[str]]:
    """先处理以前运行留下的付费任务（计算中 → 继续轮询；已下载 → 解析入库），再决定要不要提交新任务。

    返回 ({(metric, 关键词): (行, 入库统计)}, 阻止提交新任务的原因)。只要还有任务在计算/过期未处理/提交结果未知，
    本次就不再提交新任务——新窗口会和旧任务重叠，等于重复付费。"""
    got: dict = {}
    block: list[str] = []
    for t in store.tasks_open():
        st = t.get("status")
        if st == "submitting":
            block.append(f"任务 {t['task_key']} 提交结果未知（可能已扣配额），需人工核对后 tasks --abandon")
            continue
        if st == "expired":
            if not runner.allow_resubmit_expired:
                block.append(f"任务 {t.get('task_id')} 已过期未取回，需人工决定（--allow-resubmit-expired 或 tasks --abandon）")
            continue
        if not t.get("task_id"):
            continue
        body = json.loads(t["request"])
        try:
            path = runner.wait_result(t)
        except BaiduApiError as e:
            block.append(str(e))
            continue
        if path is None:
            block.append(f"任务 {t['task_id']} 仍在计算，下次运行继续轮询")
            continue
        try:
            rows = parse_result_file(path, body["datasource"], body["device"], {w: brand_of.get(w, "") for w in body["keyword"]},
                                     body["dateRange"]["start"], body["dateRange"]["end"])
        except LayoutChanged as e:
            store.task_put(t["task_key"], error=str(e)[:300])
            raise                                    # 解析器需要更新：整次停止，不再提交新的付费任务
        metric = METRIC[body["datasource"]]
        for w in body["keyword"]:
            mine = [r for r in rows if r.keyword == w]
            got[(metric, w)] = (mine, store.upsert(mine))
        store.task_put(t["task_key"], status="parsed", error=None)
        log(f"任务 {t['task_id']} 已解析入库：{len(rows)} 行")
    return got, block


def crawl_api(store, keywords: list[Keyword], start: str, end: str, cred: dict, *, devices: Optional[list[str]] = None,
              datasources: tuple = ("search",), poll_s: float = 60, max_wait_s: float = 1800, allow_resubmit_expired: bool = False,
              http: Any = None, log: Callable[[str], None] = print, sleep: Callable[[float], None] = time.sleep) -> dict:
    """官方 API 全流程（写台账）。devices 默认 ['all']（只取 PC+移动聚合，配额最省）；要分端用 ['pc','mobile']。

    顺序：续期令牌 → checkKeywords（免费，未收录词记 not_indexed、不提交）→ 处理旧任务 → 库内缺哪段才提交新任务 → 轮询/下载/解析。"""
    devices = devices or ["all"]
    ledger = C.LEDGER_NAME["baidu"]
    run_id = store.start_run(ledger, start, end)
    detail: dict = {"method": "baidu_api", "tasks": []}
    errors: list[str] = []
    expected = len(keywords) * len(datasources)
    try:
        api = BaiduIndexAPI(cred["userName"], effective_token(cred), http=http)
        try:
            detail["token"] = refresh_token(api, cred)
        except BaiduApiError as e:
            raise AuthExpired(f"百度指数 API 令牌续期失败（{e}）：需到百度指数官网 → API 页面手动获取新令牌，填入 collectors/index/config/index.local.json") from None
        words = [k.keyword for k in keywords]
        brand_of = {k.keyword: k.brand for k in keywords}
        indexed = api.check_keywords(words)                                    # 免费
        absent = [w for w in words if w not in indexed]
        if absent:   # 返回里缺词 ≠ 未收录：可能是返回格式变了，不能把它们写成“未收录”
            raise LayoutChanged(f"checkKeywords 返回中缺少 {len(absent)} 个词（{'、'.join(absent[:5])}），返回格式可能已变化")
        runner = BaiduApiRunner(api, store, poll_s, max_wait_s, sleep, allow_resubmit_expired, log)
        drained, block = drain_open_tasks(runner, store, brand_of, log)
        errors += block
        for ds in datasources:
            metric = METRIC[ds]
            for k in keywords:
                if not indexed.get(k.keyword, False):
                    rows = not_indexed_rows(k, "baidu_api", "百度", metric, start, end, [DEVICE_OUT[d] for d in devices], API_VERSION)
                    st = store.upsert(rows)
                    store.object_result(run_id, ledger, f"baidu_api:{metric}:{k.keyword}", k.brand, "ok", rows, st, "not_indexed（百度指数未收录）")
            ok_words = [w for w in words if indexed.get(w)]
            for i in range(0, len(ok_words), 100):
                batch = ok_words[i:i + 100]
                win = missing_window(store, "baidu_api", metric, batch, devices, start, end)
                if win is None or block:
                    for w in batch:
                        rows, st = drained.get((metric, w), ([], {}))
                        if win is None:
                            store.object_result(run_id, ledger, f"baidu_api:{metric}:{w}", brand_of[w], "ok", rows, st,
                                                "" if rows else "库内已齐，未提交新任务")
                        else:
                            store.object_result(run_id, ledger, f"baidu_api:{metric}:{w}", brand_of[w], "partial", rows, st, "有未完结的付费任务，本次不提交新任务")
                    continue
                body = task_body(ds, win[0], win[1], devices, batch)
                try:
                    t = runner.ensure_task(body)
                    path = runner.wait_result(t)
                    if path is None:
                        errors.append(f"任务 {t['task_id']} 仍在计算，下次运行继续轮询")
                        for w in batch:
                            store.object_result(run_id, ledger, f"baidu_api:{metric}:{w}", brand_of[w], "partial", [], {}, "任务计算中")
                        detail["tasks"].append(dict(task_id=t["task_id"], status="running"))
                        continue
                    rows = parse_result_file(path, ds, devices, {w: brand_of[w] for w in batch}, win[0], win[1])
                    n_new = n_upd = 0
                    for w in batch:
                        mine = [r for r in rows if r.keyword == w]
                        st = store.upsert(mine)
                        n_new, n_upd = n_new + st["new"], n_upd + st["updated"]
                        store.object_result(run_id, ledger, f"baidu_api:{metric}:{w}", brand_of[w], "ok", mine, st)
                    store.task_put(t["task_key"], status="parsed")
                    detail["tasks"].append(dict(task_id=t["task_id"], status="parsed", rows=len(rows), new=n_new, updated=n_upd))
                except LayoutChanged:
                    raise
                except CollectError as e:
                    errors.append(str(e))
                    for w in batch:
                        store.object_result(run_id, ledger, f"baidu_api:{metric}:{w}", brand_of[w], getattr(e, "status", "error"), [], {}, str(e))
        return store.finish_run(run_id, "ok", expected, "；".join(errors)[:500], detail)
    except CollectError as e:
        return store.finish_run(run_id, e.status, expected, str(e), detail)
    except Exception as e:
        return store.finish_run(run_id, "error", expected, f"{type(e).__name__}: {e}", detail)


def selftest(cred: dict, http: Any = None, poll_s: float = 30, max_wait_s: float = 600, sleep=time.sleep) -> dict:
    """用文档给出的免配额组合（search / 2020-01 / 全国 / all / 关键词“百度指数”）核验账号与令牌，不消耗配额、不写库。"""
    api = BaiduIndexAPI(cred["userName"], effective_token(cred), http=http)
    body = task_body("search", "2020-01-01", "2020-01-31", ["all"], ["百度指数"])
    r = api.create_task(body)
    deadline = time.time() + max_wait_s
    while True:
        g = api.get_result(r["taskId"])
        if g.get("status") != "running" or time.time() > deadline:
            return dict(task_id=r["taskId"], status=g.get("status"), quota_available=g.get("quotaAvailable", r.get("quotaAvailable")))
        sleep(poll_s)


# =============================================================== (b) 网页会话
WEB_HOME = "https://index.baidu.com/v2/index.html#/"
TREND_URL = "https://index.baidu.com/v2/main/index.html#/trend/{kw}?words={kw}"
WEB_PATTERNS = [r"index\.baidu\.com/api/SearchApi/index", r"index\.baidu\.com/api/FeedSearchApi/getFeedIndex",
                r"index\.baidu\.com/Interface/ptbk", r"index\.baidu\.com/api/AddWordApi/checkWordsExists"]


def decrypt_ptbk(key: str, data: str) -> str:
    """页面自带的还原方式：ptbk 前一半字符逐位映射到后一半。"""
    if not key or len(key) % 2:
        raise LayoutChanged("ptbk 密钥长度异常")
    n = len(key) // 2
    table = dict(zip(key[:n], key[n:]))
    try:
        return "".join(table[ch] for ch in data)
    except KeyError as e:
        raise LayoutChanged(f"ptbk 无法还原字符 {e}") from None


def series_values(plain: str) -> list[Optional[float]]:
    """'12,0,,35' → [12, 0, None, 35]。空串 = 当天无数据（不是 0）。"""
    if plain == "":
        return []
    return [_num(x) for x in plain.split(",")]


def api_status(j: Any, what: str) -> None:
    if not isinstance(j, dict):
        raise LayoutChanged(f"{what} 响应不是 JSON")
    st = j.get("status")
    if st in (0, "0"):
        return
    msg = str(j.get("message") or "")
    if st in (10000, "10000") or "not login" in msg or "no login" in msg:
        raise AuthExpired(f"{what}：未登录（status {st}）")
    if st in (10018, "10018") or "异常访问" in msg:
        raise Blocked(f"{what}：百度指数判定异常访问（status {st}）——已停止，不重试")
    raise CollectError(f"{what}：status {st} {msg[:120]}")


def _word_of(word_field: Any) -> str:
    if isinstance(word_field, list):
        return "+".join(str(w.get("name", "")) if isinstance(w, dict) else str(w) for w in word_field)
    if isinstance(word_field, dict):
        return str(word_field.get("name", ""))
    return str(word_field or "")


def _dated(start: str, end: str, vals: list, typ: str) -> list[tuple[str, Optional[float]]]:
    step = 7 if str(typ).lower() == "week" else 1
    dates = iter_dates(start, end, step)
    if len(dates) != len(vals):
        raise LayoutChanged(f"日期数 {len(dates)} 与数值个数 {len(vals)} 不一致（{start}~{end}, {typ}）")
    return list(zip(dates, vals))


def parse_search_index(j: dict, ptbk: dict[str, str]) -> dict[tuple[str, str], list[tuple[str, Optional[float]]]]:
    """/api/SearchApi/index → {(关键词, all|pc|wise): [(日期, 值)]}；只接受按天（type=day）的序列。"""
    api_status(j, "SearchApi/index")
    d = j.get("data") or {}
    key = ptbk.get(str(d.get("uniqid", "")))
    if not key:
        raise LayoutChanged("没有拿到本次 uniqid 对应的 ptbk")
    out = {}
    for ui in d.get("userIndexes") or []:
        kw = _word_of(ui.get("word"))
        typ = ui.get("type", "day")
        if str(typ).lower() != "day":
            raise LayoutChanged(f"搜索指数返回 {typ} 粒度（时间段过长），本采集只存日数据")
        for dev in ("all", "pc", "wise"):
            s = ui.get(dev)
            if not isinstance(s, dict) or "data" not in s:
                continue
            out[(kw, dev)] = _dated(s["startDate"], s["endDate"], series_values(decrypt_ptbk(key, s["data"])), typ)
    return out


def parse_feed_index(j: dict, ptbk: dict[str, str]) -> dict[tuple[str, str], list[tuple[str, Optional[float]]]]:
    """/api/FeedSearchApi/getFeedIndex → {(关键词, 'all'): [(日期, 值)]}（资讯指数不分端）。"""
    api_status(j, "FeedSearchApi/getFeedIndex")
    d = j.get("data") or {}
    key = ptbk.get(str(d.get("uniqid", "")))
    if not key:
        raise LayoutChanged("没有拿到资讯指数 uniqid 对应的 ptbk")
    out = {}
    for it in d.get("index") or []:
        typ = it.get("type", "day")
        if str(typ).lower() != "day":
            raise LayoutChanged(f"资讯指数返回 {typ} 粒度")
        out[(_word_of(it.get("key")), "all")] = _dated(it["startDate"], it["endDate"], series_values(decrypt_ptbk(key, it["data"])), typ)
    return out


def parse_not_exists(j: Any) -> set[str]:
    """/api/AddWordApi/checkWordsExists：data.result 列出未收录的词（元素可能是字符串或 {name: ...}）。"""
    if not isinstance(j, dict) or j.get("status") not in (0, "0"):
        return set()
    res = (j.get("data") or {}).get("result") or []
    return {(_word_of(x) if not isinstance(x, str) else x) for x in res if x}


def ptbk_map(items: list[dict]) -> dict[str, str]:
    out = {}
    for it in items:
        m = re.search(r"[?&]uniqid=([^&]+)", it["url"])
        j = it.get("json")
        if m and isinstance(j, dict) and j.get("status") in (0, "0") and j.get("data"):
            out[m.group(1)] = str(j["data"])
    return out


def rows_from_web(kw: Keyword, search: dict, feed: dict, not_exist: set[str]) -> list[IndexRow]:
    rows: list[IndexRow] = []
    if kw.keyword in not_exist:
        return rows                         # 由调用方生成 not_indexed
    for (w, dev), series in search.items():
        if w != kw.keyword:
            continue
        for d, v in series:
            rows.append(IndexRow(d, "baidu_web", "百度", "search_index", w, kw.brand, "全国", dev, v, "ok" if v is not None else "missing", WEB_VERSION))
    for (w, dev), series in feed.items():
        if w != kw.keyword:
            continue
        for d, v in series:
            rows.append(IndexRow(d, "baidu_web", "百度", "feed_index", w, kw.brand, "全国", dev, v, "ok" if v is not None else "missing", WEB_VERSION))
    return rows


class BaiduHooks:
    """LoginManager 钩子：用页面自带的 /Interface/api/pcPass 判断登录与账号（2026-12-15 实测未登录返回 isLogin 0）。"""

    def _pass(self, page) -> dict:
        from browser import page_fetch
        if not (page.url or "").startswith("https://index.baidu.com"):
            page.goto(WEB_HOME, wait_until="domcontentloaded")
            page.wait_for_timeout(2500)
        j = page_fetch(page, "/Interface/api/pcPass", method="POST") or {}
        return ((j.get("data") or {}).get("result")) or {}

    def is_logged_in(self, ctx, page):
        if page is None:
            return None                     # 扫码等待期间只看 BDUSS cookie
        return bool(self._pass(page).get("isLogin"))

    def whoami(self, ctx, page):
        return str(self._pass(page).get("userName") or "")

    def qr_prepare(self, page):
        """首页右上角“登录”→ 弹出 passport 登录框 → 点右上角二维码角标。
        角标元素 .tang-pass-footerBarQrcode 是 72x72 的三角区，中心被表单遮住（Playwright 普通 click 会被拦截），
        所以按它的外框点右上角可见图标处（2026-12-15 实测可切到二维码）。"""
        try:
            if page.locator("img.tang-pass-qrcode-img").first.is_visible():
                return
            corner = page.locator(".tang-pass-footerBarQrcode").first
            if not corner.is_visible():
                page.get_by_text("登录", exact=True).first.click(timeout=5000)
                page.wait_for_timeout(2500)
            b = corner.bounding_box()
            if b:
                page.mouse.click(b["x"] + b["width"] - 12, b["y"] + 12)
                page.wait_for_timeout(2500)
        except Exception:
            pass


def crawl_web(store, keywords: list[Keyword], days: int = 30, headless: bool = True, notifier=None, budget: Optional[int] = None,
              log: Callable[[str], None] = print, allow_qr: bool = True) -> dict:
    """index.baidu.com 登录会话采集：每个关键词打开一次趋势页（默认近 30 天），读页面自己的响应。"""
    from auth import LoginManager
    from browser import Pacer, Recorder, check_challenge, open_context, save_raw
    from notify import Notifier
    ledger = C.LEDGER_NAME["baidu"]
    start, end = C.date_range(days)
    run_id = store.start_run(ledger, start, end)
    notifier = notifier or Notifier()
    done_err = []
    try:
        with open_context(PLATFORM_KEY, headless=headless) as ctx:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            LoginManager(PLATFORM_KEY, ctx, notifier, hooks=BaiduHooks()).ensure(page, allow_qr=allow_qr)
            rec = Recorder(page, WEB_PATTERNS)
            pacer = Pacer(PLATFORM_KEY, budget)
            if days != 30:
                log("网页版趋势页默认“近30天”；其他天数需在页面上切换时间段，尚未实测，按 30 天采集")
            for k in keywords:
                key = f"baidu_web:{k.keyword}"
                try:
                    pacer.wait()
                    rec.take()                                   # 清掉上一词残留
                    page.goto(TREND_URL.format(kw=k.keyword), wait_until="domcontentloaded")
                    items = _wait_items(page, rec, need=("SearchApi/index", "Interface/ptbk", "getFeedIndex"), timeout_s=25)
                    check_challenge(page, PLATFORM_KEY)
                    save_raw(PLATFORM_KEY, f"web_{k.keyword}", [{k2: v for k2, v in it.items() if k2 != "text"} for it in items])
                    pk = ptbk_map([i for i in items if "Interface/ptbk" in i["url"]])
                    not_exist = set()
                    for it in items:
                        if "checkWordsExists" in it["url"]:
                            not_exist |= parse_not_exists(it.get("json"))
                    s_items = [i for i in items if "SearchApi/index" in i["url"]]
                    f_items = [i for i in items if "getFeedIndex" in i["url"]]
                    search, feed = {}, {}
                    feed_err = "" if f_items else "资讯指数本次未返回"
                    for it in s_items:
                        search.update(parse_search_index(it.get("json"), pk))
                    for it in f_items:
                        try:
                            feed.update(parse_feed_index(it.get("json"), pk))
                        except LayoutChanged as e:
                            feed_err = f"资讯指数解析失败：{e}"
                            log(f"{k.keyword} {feed_err}")
                    page_txt = ""
                    try:
                        page_txt = page.inner_text("body", timeout=3000)[:6000]
                    except Exception:
                        pass
                    if k.keyword in not_exist or (not any(w == k.keyword for w, _ in search) and re.search(rf"{re.escape(k.keyword)}\S{{0,6}}未被?收录", page_txt)):
                        rows = not_indexed_rows(k, "baidu_web", "百度", "search_index", start, end, list(C.DEVICES), WEB_VERSION) + \
                            not_indexed_rows(k, "baidu_web", "百度", "feed_index", start, end, ["all"], WEB_VERSION)
                        st = store.upsert(rows)
                        store.object_result(run_id, ledger, key, k.brand, "ok", rows, st, "not_indexed（百度指数未收录）")
                        continue
                    rows = rows_from_web(k, search, feed, not_exist)
                    if not rows:
                        raise LayoutChanged("页面响应里没有该关键词的序列")
                    st = store.upsert(rows)
                    # 资讯指数返回了却解析失败 = 结构可能变了，记部分覆盖；页面没请求资讯指数只记说明
                    store.object_result(run_id, ledger, key, k.brand, "partial" if feed_err.startswith("资讯指数解析失败") else "ok", rows, st, feed_err)
                except (Blocked, AuthExpired):
                    raise
                except CollectError as e:
                    done_err.append(f"{k.keyword}: {e}")
                    store.object_result(run_id, ledger, key, k.brand, e.status, [], {}, str(e))
                    if e.status == "partial":            # 预算耗尽
                        break
        return store.finish_run(run_id, "ok", len(keywords), "；".join(done_err)[:500], {"method": "baidu_web", "days": 30})
    except CollectError as e:
        if not isinstance(e, AuthExpired):          # 登录失效 LoginManager 已经发过通知
            notifier.text(f"【指数采集】百度指数网页采集停止：{e.status} {e}")
        return store.finish_run(run_id, e.status, len(keywords), str(e), {"method": "baidu_web"})
    except Exception as e:
        return store.finish_run(run_id, "error", len(keywords), f"{type(e).__name__}: {e}", {"method": "baidu_web"})


def _wait_items(page, rec, need: tuple, timeout_s: float = 25) -> list[dict]:
    """等页面自己发出的请求都回来（need 里每类至少一个），超时就用已有的。"""
    got: list[dict] = []
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        page.wait_for_timeout(1000)
        got += rec.take()
        for it in got:
            if it["url"].find("SearchApi/index") >= 0 and isinstance(it.get("json"), dict) and it["json"].get("status") not in (0, "0", None):
                api_status(it["json"], "SearchApi/index")        # 10000/10018 立即抛出
        if all(any(n in it["url"] for it in got) for n in need):
            page.wait_for_timeout(1500)                           # 资讯指数、ptbk 往往稍后到
            got += rec.take()
            break
    return got
