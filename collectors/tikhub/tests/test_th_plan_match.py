"""查询计划与识别：竞品清单、歧义名消歧、分层、热榜打标。"""
import re

import th_common as C
import th_plan
from th_match import Matcher

EXPECTED = {   # 业务给的竞品清单（2026-12-15 任务说明）
    "长江探索": ["长江探索号"], "长江行": ["揽月", "极光"], "长航": ["长江壹号", "长江贰号", "长江叁号"], "重轮": ["长江云帆"],
    "美维": ["凯璇", "凯悦", "凯娜", "凯珍", "凯蒂", "凯蕾"], "黄金": ["长江奇迹", "长江记忆", "黄金2号", "黄金3号", "黄金5号", "黄金6号", "黄金8号"],
    "华夏": ["华夏二号", "华夏三号", "华夏五号", "华夏六号"], "楚天": ["长江如歌", "长江神话", "长江发现", "长江传说", "总统二号", "总统六号"],
    "星际": ["星际阿波罗", "雅典娜", "水晶", "领航", "长江印象"], "总统": ["总统七号", "总统八号"],
    "世纪": ["世纪梦想", "世纪远航", "世纪荣耀", "世纪凯歌", "世纪绿洲", "世纪传奇", "世纪神话", "江山如诗", "世纪之星"],
}


def test_entities_match_competitor_list():
    ent = C.entities()
    for b, ships in EXPECTED.items():
        assert b in ent["brands"], b
        names = " ".join(list(ent["brands"][b]["ships"]) + [a for al in ent["brands"][b]["ships"].values() for a in al])
        for s in ships:
            assert s in names, (b, s)
    assert ent["self_brand"] == "世纪"


def test_plan_tiers_and_qualification():
    st = C.settings()
    plan = th_plan.build_plan()
    qs = plan["queries"]
    t1 = [q for q in qs if q["tier"] == 1]
    assert {"世纪游轮", "世纪游轮 投诉", "三峡游轮 避雷"} <= {q["q"] for q in t1}
    assert all(q["brand"] == "世纪" or q["kind"] == "risk" for q in t1)
    assert {q["q"] for q in qs if q["tier"] == 3} == {"三峡游轮", "长江游轮", "长江三峡游轮"}
    amb = set(st["ambiguous_terms"]) | {"黄金2号", "华夏二号", "总统六号", "揽月", "极光", "凯悦", "雅典娜", "水晶", "领航"}
    for q in qs:
        assert q["q"].replace(" ", "") not in amb, q
        if q["kind"] == "ship":
            assert th_plan.is_qualified(q["q"], st), q
    qset = {q["q"] for q in qs}
    assert "美维凯悦" in qset and "星际雅典娜" in qset and "长江行揽月" in qset and "黄金2号游轮" in qset
    # 每个竞品至少一个品牌词
    for b in EXPECTED:
        if b != "世纪":
            assert any(q["brand"] == b and q["kind"] == "brand" for q in qs), b


def test_qualify_rules():
    st = C.settings()
    assert th_plan.qualify("凯悦", st) == "凯悦游轮"
    assert th_plan.qualify("美维凯悦", st) == "美维凯悦"
    assert th_plan.qualify("长江行·极光", st) == "长江行极光"
    assert th_plan.qualify("黄金2号", st) == "黄金2号游轮"
    assert th_plan.qualify("世纪之星", st) == "世纪之星游轮"      # 歧义词即使有前缀也加“游轮”
    assert not th_plan.is_qualified("水晶", st) and not th_plan.is_qualified("黄金3号", st)


def test_cadence_and_rotation():
    st = C.settings()
    plan = th_plan.build_plan()
    import datetime as dt
    now = C.now()
    recent = (now - dt.timedelta(hours=1)).isoformat()
    old = (now - dt.timedelta(hours=7)).isoformat()
    # 1 小时前刚采过：fast 平台主查询未到期
    sel = th_plan.select(plan, "1", ["douyin"], st, last_ok=lambda pf, q: recent, now=now)
    assert sel["douyin"] == []
    # 7 小时前：主查询 + 次查询到期，船名（24h）未到期
    sel = th_plan.select(plan, "1", ["douyin", "wechat_mp"], st, last_ok=lambda pf, q: old, now=now)
    kinds = {q["kind"] for q in sel["douyin"]}
    assert "ship" not in kinds and {"brand", "risk"} <= kinds
    assert all(q["q"] != "世纪邮轮" for q in sel["wechat_mp"])             # slow 平台的次查询 12 小时一次
    # 从未采过：船名按每次 4 个轮转
    sel = th_plan.select(plan, "1", ["douyin"], st, last_ok=lambda pf, q: "", now=now)
    assert len([q for q in sel["douyin"] if q["kind"] == "ship"]) == st["tiers"][1]["rotate_per_run"]
    sel = th_plan.select(plan, "1", ["douyin"], st, last_ok=lambda pf, q: "", force=True)
    assert len([q for q in sel["douyin"] if q["kind"] == "ship"]) == 11


def test_matcher_brands_and_hot():
    m = Matcher()
    assert m.brands("坐美维凯悦号游三峡")[0] == {"美维"}
    assert m.brands("住了凯悦酒店")[0] == set()
    assert m.brands("测试：世纪游轮服务")[0] == {"世纪"}
    assert m.hot("世纪游轮测试热词") == ("世纪", "世纪游轮")
    assert m.hot("美维凯悦首航测试")[0] == "美维"
    assert m.hot("凯悦酒店测试") == ("", "")
    assert m.hot("极光出现了") == ("", "")
    assert m.hot("某地游船测试新闻") == ("行业", "游船")
    r = m.relevance("三峡游轮 避雷 退款太慢")
    assert r["worth"] and r["risk"] and not r["brands"]
    assert not m.relevance("今天的晚饭")["worth"]


def test_parse_time_variants():
    ref = C.now().replace(year=2026, month=12, day=15, hour=12, minute=0, second=0, microsecond=0)
    assert C.parse_time("12月14日 14:25", ref).startswith("2026-12-14T14:25")
    assert C.parse_time("今天 10:00", ref).startswith("2026-12-15T10:00")
    assert C.parse_time("3小时前", ref).startswith("2026-12-15T09:00")
    assert C.parse_time("Mon Dec 14 14:25:30 +0800 2026", ref).startswith("2026-12-14T14:25:30")
    assert C.parse_time(1797305713).startswith("2026-12-1")
    assert C.parse_time(1797305713000) == C.parse_time(1797305713)
    assert C.parse_time("2025-01-02 03:04") .startswith("2025-01-02T03:04")
    assert C.to_int("933 万热度") == 9330000 and C.to_int("30.7万") == 307000 and C.to_int("1,234") == 1234


def test_item_id_matches_legacy_formula():
    import hashlib
    assert C.item_id("douyin", "123") == hashlib.md5("douyin|123".encode()).hexdigest()[:16]
    assert C.item_id("douyin", "123", "9") == hashlib.md5("douyin|123|9".encode()).hexdigest()[:16]
    assert re.fullmatch(r"[0-9a-f]{12}", C.author_hash("测试")) and C.author_hash("") == ""
