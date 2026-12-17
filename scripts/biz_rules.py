# -*- coding: utf-8 -*-
"""业务口径共用模块（依据 sentinel/config/business_rules.yaml 与 entities.yaml，业务答复 2026-11）。
- brand_of(平台品牌, 船名) → 监测品牌简称（船名优先：总统二号/六号 → 楚天；总统七号/八号 → 总统（名单外））
- to_double(price, occupancy) → 平台人均价折算为双人入住每人价
"""
import os, re, yaml
R = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = os.path.join(R, "sentinel", "config")
RULES = yaml.safe_load(open(os.path.join(CFG, "business_rules.yaml"), encoding="utf-8"))
ENT = yaml.safe_load(open(os.path.join(CFG, "entities.yaml"), encoding="utf-8"))
PLATFORM_BRAND = {"世纪游轮(冠达)": "世纪", "长江行游轮": "长江行", "美维(美国维多利亚系列)": "美维", "长江黄金游轮": "黄金", "总统游轮": "总统"}
LABEL = {"世纪": "世纪", "长江行": "长江行", "美维": "美维", "黄金": "长江黄金", "楚天": "楚天", "总统": "总统", "长江探索": "长江探索", "长航": "长航", "重轮": "重轮", "华夏": "华夏", "星际": "星际"}
_SHIP = []
for b, bd in ENT["brands"].items():
    for s, al in (bd.get("ships") or {}).items():
        _SHIP.append((b, re.compile("|".join(re.escape(a) for a in al), re.I)))
def brand_key(platform_brand, ship=""):
    s = str(ship or "")
    if s and s != "nan":
        for b, rx in _SHIP:
            if rx.search(s): return b
    return PLATFORM_BRAND.get(platform_brand, platform_brand)
def brand_of(platform_brand, ship="", labels=LABEL):
    return labels.get(brand_key(platform_brand, ship), brand_key(platform_brand, ship))
OCC = {"2大1小，1小无床": 2.5 / 3, "双人房": 1.0, "第三人加床": 2.75 / 3, "2大2小，1小加床1小无床": None}
def to_double(price, occupancy):
    """平台“每人起价”→ 双人入住每人价；未知入住方式返回 None。"""
    f = OCC.get(str(occupancy))
    return None if (f is None or price != price) else round(price / f)
LIST_PRICE = RULES["list_price"]
