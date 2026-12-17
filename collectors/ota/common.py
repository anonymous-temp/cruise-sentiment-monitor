"""OTA 登录采集公共层：路径、配置、异常、记录结构、品牌/船识别。

所有平台模块（collectors/ota/platforms/*.py）只依赖本文件、browser.py、auth.py、store.py。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
CFG_DIR = os.path.join(HERE, "config")
DATA = os.path.join(ROOT, "sentinel", "data")
EXT_DIR = os.path.join(DATA, "ext")
RAW_DIR = os.path.join(ROOT, "collectors", "ota", "data")          # 原始响应（已被 .gitignore 的 data 规则排除）
SESSION_DIR = os.environ.get("CRUISE_SESSION_DIR", os.path.expanduser("~/.cruise_monitor/sessions"))
CST = dt.timezone(dt.timedelta(hours=8))


def now() -> dt.datetime:
    return dt.datetime.now(CST)


def now_iso() -> str:
    return now().isoformat(timespec="seconds")


def today() -> str:
    return now().date().isoformat()


def load_yaml(name: str) -> dict:
    with open(os.path.join(CFG_DIR, name), encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def local_config() -> dict:
    """本机私密配置（账号、短信转发、企微）：collectors/ota/config/ota.local.json，已被 .gitignore 排除。"""
    p = os.environ.get("CRUISE_OTA_CONFIG", os.path.join(CFG_DIR, "ota.local.json"))
    if not os.path.exists(p):
        return {}
    with open(p, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- 异常 → 采集台账状态
class CollectError(Exception):
    status = "error"


class Blocked(CollectError):
    """平台返回滑块/验证码/风控页。立即停止该平台本次采集，不重试、不绕过。"""
    status = "need_verify"


class AuthExpired(CollectError):
    """登录态失效且自动恢复失败（二维码未扫、短信未到等）。"""
    status = "auth_expired"


class BudgetExhausted(CollectError):
    status = "partial"


class Locked(CollectError):
    status = "locked"


class LayoutChanged(CollectError):
    """页面/接口结构与解析器预期不符（字段缺失、选择器失效）。需要开发者更新解析器。"""
    status = "parser_broken"


# 台账里的状态（报告/看板据此区分“未采到”和“确无新增”）
RUN_STATUSES = {
    "ok_new": "成功·有新增",
    "ok_no_new": "成功·无新增",
    "partial": "部分覆盖",
    "auth_expired": "登录失效",
    "need_verify": "遇到验证·已停止",
    "parser_broken": "页面结构变化",
    "error": "异常",
    "not_configured": "未配置",
    "locked": "上次任务仍在运行",
}
OK_STATUSES = {"ok_new", "ok_no_new"}


# ---------------------------------------------------------------- 记录结构
@dataclass
class Target:
    """一个采集对象：商品/船/门店(POI)/团购套餐。"""
    platform: str
    object_type: str            # product | ship | poi | deal
    object_id: str
    title: str = ""
    brand: str = ""             # 监测品牌（世纪/美维/…）；空=未识别
    ship: str = ""
    mapping_status: str = "未核验"   # 已核验（来自 targets.yaml 映射）| 自动识别（标题/船名推断）| 未核验
    self_operated: Optional[bool] = None
    shop_id: str = ""
    shop_name: str = ""
    url: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.platform}:{self.object_type}:{self.object_id}"


@dataclass
class Review:
    platform: str               # 展示平台：同程/去哪儿/飞猪/美团/大众点评
    review_id: str              # 平台原生评价ID；没有时用 fingerprint()
    object_type: str
    object_id: str
    content: str
    publish_time: str = ""      # ISO 日期或日期时间（保留平台原始精度）
    update_time: str = ""       # 修改/追评时间（平台提供时）
    rating_raw: Any = None      # 平台原始评分值（不做换算）
    rating_scale: str = ""      # 5star | 10point | tc_flag(1好/2中/3差) | none
    rating_5: Optional[float] = None   # 仅 5star/10point 换算到 5 分制；标志位类评分留空（不得并入星级均分）
    object_title: str = ""
    brand: str = ""
    ship: str = ""
    mapping_status: str = "未核验"
    self_operated: Optional[bool] = None
    shop_id: str = ""
    shop_name: str = ""
    author_hash: str = ""       # 昵称做不可逆摘要，不保存原始昵称/头像/手机号
    travel_date: str = ""
    reply_text: str = ""
    reply_time: str = ""
    append_text: str = ""       # 追评
    append_time: str = ""
    likes: int = 0
    has_media: bool = False
    url: str = ""
    source_channel: str = ""    # 实际采集入口（如 meituan / dianping，同一内容双端展示时据此区分）
    native_link_id: str = ""    # 平台提供的跨端关联ID（如美团/点评共享评价ID）
    collected_at: str = field(default_factory=now_iso)
    raw: dict = field(default_factory=dict)

    def to_row(self) -> dict:
        d = asdict(self)
        d["raw"] = json.dumps(self.raw, ensure_ascii=False, default=str)[:4000] if self.raw else ""
        return d


@dataclass
class ProductSnapshot:
    """商品经营快照（价格/销量/评分等），不是评论，不进入舆情条目表。"""
    platform: str
    object_id: str
    snapshot_date: str
    query: str = ""
    dep_city: str = ""
    title: str = ""
    brand: str = ""
    ship: str = ""
    vendor: str = ""
    price: Optional[float] = None
    original_price: Optional[float] = None
    sold_total: Optional[int] = None
    sold_90d: Optional[int] = None
    sold_15d: Optional[int] = None      # 平台滚动窗口值，只能取快照，不能逐日累加
    score: Optional[float] = None
    review_count: Optional[int] = None
    url: str = ""
    extra: dict = field(default_factory=dict)


# ---------------------------------------------------------------- 文本与识别
def clean_text(s: Any) -> str:
    import html
    t = re.sub(r"</?[a-zA-Z][^<>]*>", " ", str(s or ""))
    return re.sub(r"\s+", " ", html.unescape(t)).strip()


_PII_KEY = re.compile(r"nick|name$|^name|avatar|headimg|head_img|photo|phone|mobile|tel$|email|^uid$|userid|memberid", re.I)


def scrub_pii(obj: Any) -> Any:
    """原始响应留档前去掉昵称、头像、手机号等个人信息字段（保留结构，值置空）。"""
    if isinstance(obj, dict):
        return {k: (None if isinstance(k, str) and _PII_KEY.search(k) and not isinstance(v, (dict, list)) else scrub_pii(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [scrub_pii(x) for x in obj]
    return obj


def author_hash(name: Any) -> str:
    n = str(name or "").strip()
    return hashlib.sha256(("cruise|" + n).encode()).hexdigest()[:12] if n else ""


def fingerprint(platform: str, object_id: str, publish_time: str, content: str) -> str:
    """无原生评价ID时的稳定键：平台+对象+发布时间+规范化全文。"""
    norm = re.sub(r"\s+", "", content or "")
    return "fp_" + hashlib.md5(f"{platform}|{object_id}|{str(publish_time)[:10]}|{norm}".encode()).hexdigest()[:20]


def norm_date(v: Any) -> str:
    """平台时间 → ISO。毫秒/秒时间戳、'2026-12-01 10:00'、'2026/12/1'、'2026年12月1日' 均可。保留到秒（有的话）。"""
    if v is None or v == "":
        return ""
    if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()):
        x = float(v)
        if x > 1e12:
            x /= 1000
        if x < 1e8:
            return ""
        return dt.datetime.fromtimestamp(x, CST).isoformat(timespec="seconds")
    s = str(v).strip()
    m = re.match(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?", s)
    if m:
        y, mo, d, hh, mm, ss = m.groups()
        base = f"{y}-{int(mo):02d}-{int(d):02d}"
        return base + (f"T{int(hh):02d}:{mm}:{ss or '00'}" if hh else "")
    m = re.match(r"^(\d{1,2})[-/.月](\d{1,2})日?$", s)   # 只有月日：按当前年，晚于今天则视为去年
    if m:
        t = now().date()
        x = dt.date(t.year, int(m.group(1)), int(m.group(2)))
        if x > t:
            x = x.replace(year=t.year - 1)
        return x.isoformat()
    return s[:19]


_ENT = None


def _entities():
    global _ENT
    if _ENT is None:
        with open(os.path.join(ROOT, "sentinel", "config", "entities.yaml"), encoding="utf-8") as f:
            E = yaml.safe_load(f)
        rows = []
        for b, d in E["brands"].items():
            for ship, al in (d.get("ships") or {}).items():
                names = [re.sub(r"\(.*\)", "", ship)] + list(al)
                rows.append((b, re.sub(r"\(.*\)", "", ship), sorted(set(names), key=len, reverse=True)))
        aliases = [(b, sorted(set(d.get("aliases") or []), key=len, reverse=True)) for b, d in E["brands"].items()]
        _ENT = (rows, aliases)
    return _ENT


# 平台常见的公司名写法 → 监测品牌
COMPANY_MAP = {"世纪游轮": "世纪", "冠达": "世纪", "重庆冠达": "世纪", "长江黄金游轮": "黄金", "美国维多利亚": "美维", "维多利亚": "美维",
               "总统游轮": "总统", "长航": "长航", "楚天": "楚天", "星际游轮": "星际", "重庆大美": "华夏", "长江行": "长江行", "长江探索": "长江探索"}


def infer_brand_ship(*texts: Any) -> tuple[str, str]:
    """从标题/船名/公司名推断（品牌, 船）。船名优先（船名比品牌词更具体）；多个品牌冲突时返回空品牌。"""
    t = " ".join(str(x or "") for x in texts)
    rows, aliases = _entities()
    ships = [(b, s) for b, s, names in rows if any(n and n in t for n in names)]
    if ships:
        brands = {b for b, _ in ships}
        if len(brands) == 1:
            return ships[0][0], "|".join(dict.fromkeys(s for _, s in ships))
        return "", "|".join(dict.fromkeys(s for _, s in ships))
    found = {b for b, al in aliases if any(a and a.lower() in t.lower() for a in al)}
    found |= {v for k, v in COMPANY_MAP.items() if k in t}
    return (found.pop(), "") if len(found) == 1 else ("", "")


def apply_mapping(platform: str, object_id: str, title: str = "", ship_text: str = "", company: str = "", on_date: Optional[str] = None) -> dict:
    """商品/门店 → 品牌、船。优先用 targets.yaml 中有效期内的人工映射（已核验），否则按标题推断（自动识别，待核验）。"""
    on = on_date or today()
    T = load_yaml("targets.yaml").get(platform) or {}
    for m in T.get("mapping") or []:
        if str(m.get("object_id")) != str(object_id):
            continue
        vf, vt = str(m.get("valid_from") or "0000"), str(m.get("valid_to") or "9999")
        if vf <= on <= vt:
            return dict(brand=m.get("brand", ""), ship=m.get("ship", ""), mapping_status="已核验",
                        self_operated=m.get("self_operated"), note=m.get("note", ""))
    b, s = infer_brand_ship(title, ship_text, company)
    return dict(brand=b, ship=s, mapping_status="自动识别" if b else "未核验", self_operated=None, note="")
