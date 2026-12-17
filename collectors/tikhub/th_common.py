"""TikHub 社媒采集公共层：路径、平台名、令牌、设置、时间/文本/隐私小工具。

本目录模块名统一带 th_ 前缀（与 collectors/ota、collectors/index 的模块同处一个 pytest 进程时不重名）。
台账复用 collectors/ota/store.py（runs / run_objects，库 sentinel/data/collect.db，环境变量 CRUISE_COLLECT_DB 可改）。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
from typing import Any, Optional

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
OTA_DIR = os.path.join(ROOT, "collectors", "ota")
INDEX_DIR = os.path.join(ROOT, "collectors", "index")
for _d in (OTA_DIR, INDEX_DIR):
    if _d not in sys.path:
        sys.path.insert(0, _d)

CFG_DIR = os.path.join(HERE, "config")
ENTITIES = os.path.join(ROOT, "sentinel", "config", "entities.yaml")
SENTINEL_DB = os.path.join(ROOT, "sentinel", "data", "sentinel.db")
API_CONFIG = os.path.join(ROOT, "monitor", "api_docs", "api_config.local.json")
BASE_URL = "https://api.tikhub.io"
USER_AGENT = "cruise-monitor/1.0"          # TikHub 的 CDN 对 Python 默认 UA 返回 403，必须固定一个 UA
CST = dt.timezone(dt.timedelta(hours=8))

PLATFORMS = ["douyin", "xhs", "kuaishou", "weibo", "bilibili", "zhihu", "wechat_channels", "wechat_mp"]
NAME = {"douyin": "抖音", "xhs": "小红书", "kuaishou": "快手", "weibo": "微博", "bilibili": "B站", "zhihu": "知乎",
        "wechat_channels": "视频号", "wechat_mp": "微信公众号"}
LEDGER = {k: f"TikHub·{v}" for k, v in NAME.items()}
LEDGER.update(hotlist="TikHub·热榜", track="TikHub·传播追踪", accounts_discover="TikHub·官方号发现", accounts_fetch="TikHub·官方号",
              signals="TikHub·信号指标")


def ext_dir() -> str:
    """规范化 CSV 输出目录：默认 sentinel/data/ext（merge_ext 读取处）；CRUISE_EXT_DIR 可改（联调时指向临时目录）。"""
    return os.environ.get("CRUISE_EXT_DIR") or os.path.join(ROOT, "sentinel", "data", "ext")


def collect_db() -> str:
    return os.environ.get("CRUISE_COLLECT_DB") or os.path.join(ROOT, "sentinel", "data", "collect.db")


# ---------------------------------------------------------------- 时间
def now() -> dt.datetime:
    return dt.datetime.now(CST)


def now_iso() -> str:
    return now().isoformat(timespec="seconds")


def today() -> str:
    return now().date().isoformat()


def ts_to_iso(v: Any) -> str:
    """秒/毫秒时间戳 → 北京时间 ISO；无效返回空串。"""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return ""
    if x <= 0:
        return ""
    if x > 1e12:
        x /= 1000.0
    if x < 1e9:
        return ""
    return dt.datetime.fromtimestamp(x, CST).isoformat(timespec="seconds")


_MON = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}


def parse_time(v: Any, ref: Optional[dt.datetime] = None) -> str:
    """平台返回的各种时间写法 → 北京时间 ISO（秒）。认不出返回空串。
    支持：时间戳（秒/毫秒）、'2026-12-14 14:25[:30]'、'Mon Dec 14 14:25:30 +0800 2026'、'12月14日 14:25'、'2025年12月14日 14:25'、
    '今天 10:00'、'昨天 10:00'、'5分钟前'、'3小时前'、'2天前'、'刚刚'。"""
    ref = ref or now()
    if v is None or v == "":
        return ""
    if isinstance(v, (int, float)) or (isinstance(v, str) and re.fullmatch(r"\d{10}(\d{3})?", v.strip())):
        return ts_to_iso(v)
    s = str(v).strip()
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?", s)
    if m:
        y, mo, d, hh, mm, ss = (int(x) if x else 0 for x in m.groups())
        return dt.datetime(y, mo, d, hh, mm, ss, tzinfo=CST).isoformat(timespec="seconds")
    m = re.match(r"^[A-Z][a-z]{2} ([A-Z][a-z]{2}) (\d{1,2}) (\d{2}):(\d{2}):(\d{2}) ([+-]\d{4}) (\d{4})$", s)
    if m and m.group(1) in _MON:
        tz = dt.timezone(dt.timedelta(hours=int(m.group(6)[:3]), minutes=int(m.group(6)[0] + m.group(6)[3:])))
        x = dt.datetime(int(m.group(7)), _MON[m.group(1)], int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5)), tzinfo=tz)
        return x.astimezone(CST).isoformat(timespec="seconds")
    m = re.match(r"^(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日\s*(?:(\d{1,2}):(\d{2}))?", s)
    if m:
        y = int(m.group(1) or ref.year)
        x = dt.datetime(y, int(m.group(2)), int(m.group(3)), int(m.group(4) or 0), int(m.group(5) or 0), tzinfo=CST)
        if not m.group(1) and x > ref + dt.timedelta(days=1):
            x = x.replace(year=y - 1)
        return x.isoformat(timespec="seconds")
    m = re.match(r"^(今天|昨天|前天)\s*(?:(\d{1,2}):(\d{2}))?", s)
    if m:
        back = {"今天": 0, "昨天": 1, "前天": 2}[m.group(1)]
        x = (ref - dt.timedelta(days=back)).replace(hour=int(m.group(2) or 0), minute=int(m.group(3) or 0), second=0, microsecond=0)
        return x.isoformat(timespec="seconds")
    m = re.match(r"^(\d+)\s*(秒|分钟|小时|天|周)前", s)
    if m:
        n = int(m.group(1))
        delta = {"秒": dt.timedelta(seconds=n), "分钟": dt.timedelta(minutes=n), "小时": dt.timedelta(hours=n),
                 "天": dt.timedelta(days=n), "周": dt.timedelta(weeks=n)}[m.group(2)]
        return (ref - delta).replace(microsecond=0).isoformat(timespec="seconds")
    if s.startswith("刚刚"):
        return ref.replace(microsecond=0).isoformat(timespec="seconds")
    return ""


def iso_to_dt(s: str) -> Optional[dt.datetime]:
    try:
        x = dt.datetime.fromisoformat(str(s))
    except (TypeError, ValueError):
        return None
    return x if x.tzinfo else x.replace(tzinfo=CST)


# ---------------------------------------------------------------- 文本 / 隐私
_TAG = re.compile(r"<[^>]+>")


def clean_text(s: Any, limit: int = 0) -> str:
    """去 HTML 标签（搜索高亮 <em>、知乎正文 <p>）、反转义、压缩空白。"""
    if s is None:
        return ""
    t = html.unescape(_TAG.sub("", str(s)))
    t = re.sub(r"[ \t\r\f\v　]+", " ", t)
    t = re.sub(r"\n\s*\n+", "\n", t).strip()
    return t[:limit] if limit else t


def author_hash(name: Any) -> str:
    """普通用户昵称只存不可逆摘要（与 collectors/ota/common.py 的 author_hash 同一算法，便于跨来源对齐）。"""
    n = str(name or "").strip()
    return hashlib.sha256(("cruise|" + n).encode()).hexdigest()[:12] if n else ""


def item_id(platform_key: str, post_id: str, comment_id: str = "") -> str:
    """稳定条目ID。与旧版 collectors/ext/tikhub_collect.py 相同算法（md5("平台|帖子ID[|评论ID]")[:16]），切换后同一帖子的ID不变。"""
    key = f"{platform_key}|{post_id}" + (f"|{comment_id}" if comment_id else "")
    return hashlib.md5(key.encode()).hexdigest()[:16]


def to_int(v: Any) -> int:
    """'1.2万' / '933 万热度' / '30.7万' / '1,234' / 1234 → int；认不出为 0。"""
    if v is None or isinstance(v, bool):
        return 0
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).replace(",", "").strip()
    m = re.search(r"(\d+(?:\.\d+)?)\s*(亿|万|w|W|k|K)?", s)
    if not m:
        return 0
    x = float(m.group(1)) * {"亿": 1e8, "万": 1e4, "w": 1e4, "W": 1e4, "k": 1e3, "K": 1e3}.get(m.group(2) or "", 1)
    return int(x)


def dig(o: Any, *path: Any, default: Any = None) -> Any:
    for p in path:
        if isinstance(o, dict):
            o = o.get(p)
        elif isinstance(o, list) and isinstance(p, int) and -len(o) <= p < len(o):
            o = o[p]
        else:
            return default
        if o is None:
            return default
    return o


def first(o: dict, *keys: str, default: Any = None) -> Any:
    for k in keys:
        v = o.get(k) if isinstance(o, dict) else None
        if v not in (None, ""):
            return v
    return default


# ---------------------------------------------------------------- 配置
def load_yaml(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def settings(path: Optional[str] = None) -> dict:
    return load_yaml(path or os.environ.get("CRUISE_TIKHUB_SETTINGS") or os.path.join(CFG_DIR, "settings.yaml"))


def entities(path: Optional[str] = None) -> dict:
    return load_yaml(path or ENTITIES)


def token() -> str:
    """环境变量 TIKHUB_API_TOKEN > monitor/api_docs/api_config.local.json 的 tikhub.token（CRUISE_API_CONFIG 可改路径）。不打印、不落盘。"""
    if os.environ.get("TIKHUB_API_TOKEN"):
        return os.environ["TIKHUB_API_TOKEN"].strip()
    p = os.environ.get("CRUISE_API_CONFIG") or API_CONFIG
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            return str(((json.load(f).get("tikhub") or {}).get("token")) or "").strip()
    return ""
