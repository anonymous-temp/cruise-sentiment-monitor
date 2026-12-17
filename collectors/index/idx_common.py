"""搜索指数采集公共部分：路径、关键词配置、本机私密配置、统一记录结构。

复用 collectors/ota/ 的浏览器/登录/台账层（import 前把 collectors/ota 放进 sys.path）。
本目录的模块名都带前缀（idx_/index_/baidu_/douyin_），避免与 collectors/ota/common.py 等同名冲突。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from dataclasses import dataclass, field
from typing import Optional

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
OTA_DIR = os.path.join(ROOT, "collectors", "ota")
if OTA_DIR not in sys.path:
    sys.path.insert(0, OTA_DIR)

CFG_DIR = os.path.join(HERE, "config")
DATA_DIR = os.environ.get("CRUISE_INDEX_DATA", os.path.join(HERE, "data"))     # 原始响应/结果文件/任务记录（.gitignore 已排除）
EXPORT_CSV = os.path.join(ROOT, "sentinel", "data", "index_daily.csv")
API_CONFIG = os.path.join(ROOT, "monitor", "api_docs", "api_config.local.json")  # TikHub 令牌沿用 collectors/ext/tikhub_collect.py 的位置
CST = dt.timezone(dt.timedelta(hours=8))

LEDGER_NAME = {"baidu": "百度指数", "douyin": "抖音指数"}
PLATFORM_NAME = {"baidu": "百度", "douyin": "抖音"}
STATUSES = ("ok", "not_indexed", "missing")
DEVICES = ("all", "pc", "wise")
BANNED_BARE = {"世纪", "梦想", "荣耀"}     # 过于宽泛的裸词，指数里主要是别的含义，禁止配置


def today() -> dt.date:
    return dt.datetime.now(CST).date()


def now_iso() -> str:
    return dt.datetime.now(CST).isoformat(timespec="seconds")


def date_range(days: int, end: Optional[dt.date] = None) -> tuple[str, str]:
    """T-1 口径：截止昨天，向前共 days 天。"""
    e = end or (today() - dt.timedelta(days=1))
    s = e - dt.timedelta(days=days - 1)
    return s.isoformat(), e.isoformat()


def iter_dates(start: str, end: str, step: int = 1) -> list[str]:
    a, b = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    out = []
    while a <= b:
        out.append(a.isoformat())
        a += dt.timedelta(days=step)
    return out


# ---------------------------------------------------------------- 关键词
@dataclass
class Keyword:
    keyword: str
    brand: str
    providers: tuple = ("baidu", "douyin")


def load_keywords(path: Optional[str] = None, only: Optional[list[str]] = None) -> list[Keyword]:
    with open(path or os.path.join(CFG_DIR, "keywords.yaml"), encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    out = []
    for k in cfg.get("keywords") or []:
        kw = str(k["keyword"]).strip()
        if kw in BANNED_BARE or len(kw) < 3:
            raise ValueError(f"关键词“{kw}”过于宽泛（裸词 世纪/梦想/荣耀 等禁止使用），请改成带品类的完整词")
        if len(kw) > 20:
            raise ValueError(f"关键词“{kw}”超过 20 字（百度指数接口限制）")
        out.append(Keyword(kw, str(k.get("brand") or "行业"), tuple(k.get("providers") or ("baidu", "douyin"))))
    if only:
        want = set(only)
        extra = [w for w in only if w not in {k.keyword for k in out}]
        for w in extra:
            if w in BANNED_BARE or len(w) < 3:
                raise ValueError(f"关键词“{w}”过于宽泛，禁止使用")
        out = [k for k in out if k.keyword in want] + [Keyword(w, "") for w in extra]
    return out


def keyword_settings(path: Optional[str] = None) -> dict:
    with open(path or os.path.join(CFG_DIR, "keywords.yaml"), encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    return {k: v for k, v in cfg.items() if k != "keywords"}


# ---------------------------------------------------------------- 本机私密配置
def local_config() -> dict:
    """collectors/index/config/index.local.json（*.json 已被 .gitignore 排除）；不存在时返回 {}。"""
    p = os.environ.get("CRUISE_INDEX_CONFIG", os.path.join(CFG_DIR, "index.local.json"))
    if not os.path.exists(p):
        return {}
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def baidu_api_credentials() -> dict:
    """{"userName": ..., "accessToken": ...}；环境变量 BAIDU_INDEX_USERNAME / BAIDU_INDEX_ACCESS_TOKEN 优先。"""
    c = dict(local_config().get("baidu_api") or {})
    if os.environ.get("BAIDU_INDEX_USERNAME"):
        c["userName"] = os.environ["BAIDU_INDEX_USERNAME"]
    if os.environ.get("BAIDU_INDEX_ACCESS_TOKEN"):
        c["accessToken"] = os.environ["BAIDU_INDEX_ACCESS_TOKEN"]
    return c if c.get("userName") and c.get("accessToken") else {}


def tikhub_token() -> str:
    """与 collectors/ext/tikhub_collect.py 相同：环境变量 TIKHUB_API_TOKEN > index.local.json tikhub.token >
    monitor/api_docs/api_config.local.json tikhub.token（CRUISE_API_CONFIG 可改路径）。"""
    if os.environ.get("TIKHUB_API_TOKEN"):
        return os.environ["TIKHUB_API_TOKEN"]
    t = (local_config().get("tikhub") or {}).get("token")
    if t:
        return t
    p = os.environ.get("CRUISE_API_CONFIG") or API_CONFIG
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            return ((json.load(f).get("tikhub") or {}).get("token")) or ""
    return ""


# ---------------------------------------------------------------- 记录
@dataclass
class IndexRow:
    date: str                  # YYYY-MM-DD
    provider: str              # baidu_api | baidu_web | juliang_web | tikhub
    platform: str              # 百度 | 抖音
    metric: str                # search_index | feed_index | douyin_composite | douyin_search | multi_keyword_hot_trend[.字段]
    keyword: str
    brand: str = ""
    region: str = "全国"
    device: str = "all"        # all | pc | wise
    value: Optional[float] = None
    status: str = "ok"         # ok | not_indexed | missing
    method_version: str = ""
    collected_at: str = field(default_factory=now_iso)

    def normalized(self) -> "IndexRow":
        """未收录/缺失一律 value=NULL（绝不写 0）；ok 但没有值的降为 missing。"""
        if self.status not in STATUSES:
            raise ValueError(f"未知状态 {self.status}")
        if self.status != "ok":
            self.value = None
        elif self.value is None:
            self.status = "missing"
        return self


def not_indexed_rows(kw: Keyword, provider: str, platform: str, metric: str, start: str, end: str, devices: list[str],
                     method_version: str, region: str = "全国") -> list[IndexRow]:
    return [IndexRow(d, provider, platform, metric, kw.keyword, kw.brand, region, dev, None, "not_indexed", method_version)
            for d in iter_dates(start, end) for dev in devices]
