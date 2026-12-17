"""周报生成（sentinel/weekly）：合成数据 + 假模型。检查评分、表格、校验（编造原话/越权部门/错误编号被丢弃）、Word 与摘要产出、历史记录。"""
import json
import os
import sqlite3
import sys

import pandas as pd
import pytest

S = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(S, "weekly"))
sys.path.insert(0, S)

COLS = ["item_id", "source_type", "platform", "primary_brand", "brands", "ships", "date", "title", "text", "url", "rating", "rating_star", "likes",
        "engagement", "sentiment", "category", "subtype", "risk_level", "dup_of", "account_type", "reply_text", "needs_review", "promo", "brand_event"]


def _r(i, date, brand, ship, rating, text, platform="携程", st="商品评价", sent=None, cat="", sub="", eng=0, acct=""):
    sent = sent or ("负面" if rating is not None and rating < 3 else "正面")
    return dict(item_id=f"x{i}", source_type=st, platform=platform, primary_brand=brand, brands=brand, ships=ship, date=date, title="", text=text,
                url=f"https://example.invalid/{i}", rating=rating, rating_star=rating, likes=0, engagement=eng, sentiment=sent, category=cat, subtype=sub,
                risk_level=3 if cat else 0, dup_of="", account_type=acct, reply_text="", needs_review=0, promo=0, brand_event=0)


@pytest.fixture
def env(tmp_path, monkeypatch):
    rows, i = [], 0
    for m in range(1, 12):                                   # 年内：世纪 44 条、长江行 33 条
        for k in range(4):
            i += 1
            rows.append(_r(i, f"2026-{m:02d}-1{k}", "世纪", "世纪远航号", 5.0 if k else 4.0, f"年内点评{i}，管家服务很好"))
        for k in range(3):
            i += 1
            rows.append(_r(i, f"2026-{m:02d}-2{k}", "长江行", "长江行·揽月", 4.0 if k else 3.0, f"长江行年内点评{i}"))
    for k in range(6):                                       # 上周 11-30～12-06
        i += 1
        rows.append(_r(i, f"2026-12-0{k + 1}", "世纪", "世纪荣耀号", 5.0, f"上周好评{i}，船很新"))
    week = [("2026-12-08", "世纪远航号", 2.5, "每天餐食千篇一律，又咸又油，调料倒是摆满桌", "产品体验", "餐饮品质"),
            ("2026-12-09", "世纪远航号", 4.0, "整体不错，唯一美中不足的就是隔音有点差", "", ""),
            ("2026-12-10", "世纪凯歌号", 5.0, "管家陈先婷尽职尽责，服务用心周到", "", ""),
            ("2026-12-11", "世纪凯歌号", 5.0, "带父母出行很省心，房间自带阳台", "", ""),
            ("2026-12-12", "世纪远航号", 5.0, "演出很精彩，NPC互动有意思", "", ""),
            ("2026-12-13", "世纪荣耀号", 4.0, "餐饮丰盛，岸上景点安排紧凑", "", "")]
    for d, sh, r, t, c, s in week:
        i += 1
        rows.append(_r(i, d, "世纪", sh, r, t, cat=c, sub=s))
    for d, r, t in (("2026-12-09", 2.0, "揽月餐厅人太多，吃饭要靠抢"), ("2026-12-10", 5.0, "陪父母出行，省心"), ("2026-12-11", 4.0, "收费项目过多，照相KTV都要钱"),
                    ("2026-12-12", 5.0, "新船很大很新"), ("2026-12-13", 5.0, "服务好")):
        i += 1
        rows.append(_r(i, d, "长江行", "长江行·揽月", r, t))
    i += 1
    rows.append(_r(i, "2026-12-10", "世纪", "", None, "带爸妈过春节，三峡游轮到底省心在哪？", "小红书", "内容", "中性", eng=57, acct="官方"))
    i += 1
    rows.append(_r(i, "2026-12-11", "世纪", "世纪梦想号", None, "坐了世纪梦想号，全程不换船，带老人很合适", "抖音", "内容", "正面", eng=669))
    df = pd.DataFrame(rows)[COLS]
    s, c = tmp_path / "sentinel.db", tmp_path / "collect.db"
    con = sqlite3.connect(s)
    df.to_sql("items", con, index=False)
    pd.DataFrame([dict(event_id="E9", brand="长江行", category="重大风险", subtype="安全隐患与人身伤害", ship="长江行·极光", platforms="携程", n_items=1, n_negative=1,
                       first_date="2026-12-09", last_date="2026-12-09", total_engagement=0, risk_level=2, risk_reasons="敏感类型", rep_platform="携程",
                       rep_text="主餐厅爆满、地面油腻易滑倒", rep_date="2026-12-09", dept="品牌")]).to_sql("events", con, index=False)
    pd.DataFrame(columns=["case_id", "created_at", "progress"]).to_sql("cases", con, index=False)
    pd.DataFrame(columns=["watch_id", "date"]).to_sql("watch_hits", con, index=False)
    con.close()
    con = sqlite3.connect(c)
    con.execute("create table runs(platform text, status text, started_at text, finished_at text, error text)")
    con.execute("insert into runs values('携程','ok_new','2026-11-01T07:30','2026-11-01T07:40','')")
    con.execute("insert into runs values('携程','ok_no_new','2026-12-14T07:30','2026-12-14T07:40','')")
    con.commit(); con.close()
    monkeypatch.setenv("CRUISE_SENTINEL_DB", str(s)); monkeypatch.setenv("CRUISE_COLLECT_DB", str(c))
    import build as WB
    monkeypatch.setattr(WB, "HIST", str(tmp_path / "hist"))
    return tmp_path


def fake_chat(system, user, **kw):
    u = json.loads(user)
    if "子话题列表" in u:
        out = []
        for x in u["items"]:
            v = "不满" if ("千篇一律" in x["text"] or "美中不足" in x["text"]) else ("正面" if x["sentiment"] == "正面" else "中性")
            out.append({"id": x["id"], "判定": v, "大类": "产品体验" if v == "不满" else "", "子话题": "餐饮" if "餐" in x["text"] else ("客房/隔音" if v == "不满" else ""),
                        "意图": "官方发布" if x["platform"] != "携程" and x.get("account") == "官方" else ("种草/体验分享" if x["platform"] != "携程" else ""),
                        "概括": "餐食重复油腻" if "千篇一律" in x["text"] else ""})
        return {"items": out}
    if "items" in u:      # 员工点名
        return {"items": [{"id": x["id"], "员工": [{"姓名": "陈先婷", "岗位": "管家"}, {"姓名": "王编造", "岗位": "管家"}]} for x in u["items"] if "陈先婷" in x["text"]]}
    if "舆情议题" in u:   # 报告摘要
        return {"总体判断": "本周口碑总体稳定，主要扣分来自远航餐饮重复油腻的单条低分点评R1（见3.1）。",
                "舆情焦点": "消费者讨论集中在餐饮和船上服务。", "问题与风险": "建议船上服务部尽快整改餐饮。",
                "亮点": "管家陈先婷被点名表扬。", "竞品": "数据采集显示竞品无异常。"}
    if "不满条目" in u:
        food = next(x["id"] for x in u["不满条目"] if "千篇一律" in x["text"])
        noise = next(x["id"] for x in u["不满条目"] if "隔音" in x["text"])
        pos = next(x["id"] for x in u["正面亮点"] if "陈先婷" in x["text"])
        return {"风险TOP3": [{"风险": "远航餐饮重复油腻", "ids": [food], "原话": [{"id": food, "text": "每天餐食千篇一律，又咸又油"}]},
                            {"风险": "编造原话的风险项", "ids": [noise], "原话": [{"id": noise, "text": "船上发生了严重安全事故"}]}],
                "机会TOP3": [{"机会": "管家被点名表扬", "ids": [pos], "原话": [{"id": pos, "text": "管家陈先婷尽职尽责"}]}],
                "判断": "本周问题集中在餐饮细节，亮点在员工口碑。",
                "事项": [{"标题": "远航餐饮重复油腻反馈", "类别": "产品体验—餐饮品质；三级（单条点评，未扩散）", "概述": "12月8日携程一条远航2.5分点评称餐食重复、偏咸油。",
                          "状态": "首次出现，暂无扩散", "时间线": [{"节点": "首发", "id": food}], "可能原因": "菜单轮换执行不稳定。",
                          "研判": "年内同类反馈有记录，本周为单条，处于首发阶段，影响远航餐饮口碑。"},
                         {"标题": "带建议的事项", "类别": "产品体验", "概述": "隔音反馈。", "状态": "未平息", "时间线": [{"节点": "首发", "id": noise}],
                          "研判": "建议船上服务部尽快整改隔音。"}],
                "行业外溢": [{"event_id": "E9", "提示": "长江行新船「主餐厅爆满、地面油腻易滑倒」，说明餐厅高峰拥挤与地面湿滑是行业共性情形。"}]}
    if "竞品原帖" in u:
        return {"对标结论": "世纪本周携程均分高于长江行。", "竞品": [
            {"品牌": "长江行", "高频吐槽": "揽月「餐厅人太多，吃饭要靠抢」；「收费项目过多」", "亮点与营销动作": "「陪父母出行，省心」", "与世纪对比": "餐厅拥挤反馈世纪本周未见。", "本周要点": "餐厅拥挤、收费多"},
            {"品牌": "重轮", "高频吐槽": "「这句话不存在于任何原帖」", "亮点与营销动作": "", "与世纪对比": "世纪可对照其做法。", "本周要点": ""}]}
    if "综合评分" in u:
        return {"一句话结论": "世纪年内口碑稳居第一阵营，本周远航出现餐饮与隔音不满。", "读数": "携程点评为主，官方发布另计。",
                "平台说明": {"携程": "远航餐饮低分1条"}, "五类说明": "不满集中在产品体验。", "子话题说明": "餐饮最受关注。", "子话题要点": {"餐饮": "好评餐饮丰盛，差评菜品重复"},
                "分船说明": "远航承接主要不满。", "分船要点": {"世纪远航号": "演出获赞，餐饮与隔音被吐槽"}, "意图说明": "以体验分享为主。", "世纪营销动作": "官方发布春节带父母内容。",
                "分项评分说明": "餐饮分项低于服务。", "出游类型说明": "陪同父母类点评较多。", "评论区说明": "", "商家回复说明": "世纪本周低分点评未见商家回复。",
                "热度说明": "本周未命中热榜。"}
    return None


def test_weekly_build_with_validation(env, monkeypatch):
    import brief_writer as BW
    import build as WB
    monkeypatch.setattr(BW, "chat_json", fake_chat)
    r = WB.build("2026-12-13", ai=True, out_dir=str(env / "out"))
    assert os.path.exists(r["docx"]) and r["docx"].endswith("_20261207_20261213.docx")
    A = r["score"]
    assert A["ev"]["L3"] == 1                            # 带建议的事项被丢弃（研判写了建议）
    assert A["risk"] == 92.0 and A["rel"] == 95.0 and A["total_i"] is not None
    md = r["md"]
    assert "【总体判断】**本周口碑总体稳定" in md and "R1｜" in md and "⟦" not in md       # 摘要由模型写、程序校验；编号与 Word 一致
    assert "建议船上服务部" not in md and "数据采集显示" not in md                         # 建议句、后台用语被丢弃，由程序文字顶上
    assert "编造原话的风险项" not in md and "带建议的事项" not in md
    import docx
    d = docx.Document(r["docx"])
    txt = "\n".join(p.text for p in d.paragraphs) + "\n".join(c.text for t in d.tables for row in t.rows for c in row.cells)
    assert "这句话不存在于任何原帖" not in txt and "餐厅人太多，吃饭要靠抢" in txt and "世纪可对照" not in txt
    assert "主餐厅爆满、地面油腻易滑倒" in txt and "陈先婷" in txt and "王编造" not in txt
    assert "可能原因" not in txt                          # 只有一条反馈：不写原因
    for bad in ("DeepSeek", "JSON", "字段", "责任部门", "行动建议", "GEO", "重点盯防", "应对建议"):
        assert bad not in txt, bad
    assert "报告摘要" in txt and "2.1  综合评分与变化原因" in txt and "2.2  不满与待改进全景" in txt and "⟦" not in txt
    import zipfile
    xml = zipfile.ZipFile(r["docx"]).read("word/document.xml").decode()
    assert 'w:anchor="R1"' in xml and 'w:name="R1"' in xml and 'w:name="S2_2"' in xml     # 编号可点击跳到 4.1 原文
    i_body, i_app = txt.find("一、舆情内容分析"), txt.find("D. 数据来源与覆盖")
    assert 0 <= i_body < i_app and "星级映射" not in txt and "E1  不满与待改进的分层" in txt[i_app:]   # 附录只放数据来源与分类分级（2026-12-17）
    assert "一、舆情内容分析" in txt and "飞猪、美团、大众点评" not in txt and "接口故障" not in txt and "本周概览" not in txt
    h = json.load(open(env / "hist" / "2026-12-13.json", encoding="utf-8"))
    assert h["L3"] == 1 and h["issues"][0]["title"] == "远航餐饮重复油腻反馈"


def test_weekly_build_without_model(env):
    import build as WB
    r = WB.build("2026-12-13", ai=False, out_dir=str(env / "out2"))
    assert os.path.exists(r["docx"]) and "综合评分" in r["md"]


def test_issue_assembly_and_scoring_rule():
    """第二章覆盖全部复核不满；同一子话题≥2条为事件并计分；低分单条计分；高分点评里的待改进意见不计分（两轮评审意见）。"""
    import build as WB
    mk = lambda i, d, r, sub, plat="携程": dict(id=f"i{i}", date=d, rating=r, platform=plat, ship="世纪远航号", text=f"文本{i}，有不满", 子话题=sub, 问题=sub, sentiment="中性", type="商品评价")
    dis = [mk(1, "2026-12-08", 2.5, "餐饮"), mk(2, "2026-12-09", 4.2, "餐饮"), mk(3, "2026-12-10", 3.0, "客服/售后"), mk(4, "2026-12-11", 4.8, "网络/WiFi")]
    byid = {x["id"]: x for x in dis}
    C = {"事项": [{"title": "远航餐饮", "timeline": [{"node": "首发", "id": "i1"}, {"node": "扩散", "id": "i2"}], "summary": "s", "judge": "j"}]}
    iss = WB.assemble_issues(C, dis, byid, {})
    assert {x["id"] for i in iss for x in i["items"]} == {"i1", "i2", "i3", "i4"}
    kinds = {i["title"]: (i["kind"], i["deduct"]) for i in iss}
    assert kinds["远航餐饮"] == ("事件", True)
    assert [v for k, v in kinds.items() if "客服" in k] == [("待改进反馈", True)]          # 3.0 分低分单条
    assert [v for k, v in kinds.items() if "WiFi" in k] == [("待改进反馈", False)]        # 4.8 分顺带一句
    first = dis[0]
    assert WB.node_label(first, first, dis) == "首发" and WB.node_label(dis[1], first, dis) == "后续新增"
    assert WB.node_label(dict(dis[1], date=first["date"]), first, dis) == "同日新增"


def test_numbering_tiers_and_links():
    """不满与待改进三层编号：低分差评在前，层内评分从低到高；事件成员话题统一为事件话题；编号区间可点击（2026-12-17）。"""
    import overview as OV
    from style import plain
    mk = lambda i, d, r, sub, plat="携程", sent="中性": dict(id=f"i{i}", item_id=f"x{i}", date=d, rating=r, platform=plat, ship="世纪远航号", text=f"文本{i}，有不满",
                                                           子话题=sub, sentiment=sent, type="商品评价")
    dis = [mk(1, "2026-12-08", 4.8, "网络/WiFi"), mk(2, "2026-12-09", 4.2, "岸上游览"), mk(3, "2026-12-10", 3.0, "餐饮"), mk(4, "2026-12-11", 2.5, "餐饮"),
           mk(5, "2026-12-12", None, "其他", plat="小红书", sent="负面")]
    ev = dict(title="远航餐饮", items=[dis[2], dis[3], dis[1]], kind="事件", deduct=True, written=True, theme="餐饮")
    single = dict(title="WiFi", items=[dis[0]], kind="待改进反馈", deduct=False, written=False)
    social = dict(title="社媒", items=[dis[4]], kind="待改进反馈", deduct=True, written=False)
    order, cards, rest = OV.number(dis, [ev, social, single])
    assert [x["id"] for x in order] == ["i4", "i3", "i5", "i2", "i1"]
    assert [x["层级"] for x in order] == ["低分差评", "低分差评", "社媒负面", "中分不满", "高分待改进"]
    assert dis[1]["话题"] == "餐饮" and dis[0]["话题"] == "网络/WiFi"          # 并入餐饮事件的岸上点评按事件话题计
    assert ev["sec"] == "3.1" and dis[0]["sec"] == "3.3" and dis[0]["deduct"] is False
    assert plain(OV.rlinks([dis[3], dis[2], dis[1]])) == "R1、R2、R4"
    assert plain(OV.rlinks([dis[3], dis[2], dis[4]])) == "R1–R3"


def test_review_in_one_issue_only():
    """一条评论只归一个事项，按复核子话题归位（2026-12-17 实跑：3.3分点评同时进了餐饮事件和岸上反馈，被扣两次分）。"""
    import build as WB
    mk = lambda i, r, sub: dict(id=f"i{i}", date=f"2026-12-0{i}", rating=r, platform="携程", ship="世纪远航号", text=f"文本{i}", 子话题=sub, sentiment="中性", type="商品评价")
    dis = [mk(1, 2.5, "餐饮"), mk(2, 4.2, "餐饮"), mk(3, 3.3, "岸上游览")]
    byid = {x["id"]: x for x in dis}
    C = {"事项": [{"title": "餐饮", "timeline": [{"id": "i1"}, {"id": "i2"}, {"id": "i3"}], "summary": "s", "judge": "j"},
                  {"title": "岸上", "timeline": [{"id": "i3"}], "summary": "s", "judge": "j"}]}
    iss = WB.assemble_issues(C, dis, byid, {})
    where = {x["id"]: i["title"] for i in iss for x in i["items"]}
    assert sum(len(i["items"]) for i in iss) == 3 and where == {"i1": "餐饮", "i2": "餐饮", "i3": "岸上"}


def test_voices_validation(monkeypatch):
    """舆情内容分析：依据只能是给定条目，原话必须逐字出自所引条目，建议类表述丢弃（2026-12-17）。"""
    import brief_writer as BW
    import narrative as NA
    vm = {"voices": [dict(id="v1", item_id="a", platform="小红书", type="内容", who="用户", date="2026-12-15", ship="", rating=None, engagement=30, likes=0,
                          text="世纪传奇号船票人均1万多，到底值不值？房间很大，服务也好"),
                     dict(id="v2", item_id="b", platform="携程", type="商品评价", who="消费者", date="2026-12-16", ship="世纪远航号", rating=3.0, engagement=0, likes=0,
                          text="餐厅人太多，吃饭要靠抢")], "official": []}
    fake = {"议题": [{"名称": "价格与价值", "倾向": "分化", "依据": ["v1", "v9"], "概述": "用户讨论传奇号船票是否值，认为房间大、服务好。",
                      "原话": [{"id": "v1", "摘录": "到底值不值"}, {"id": "v1", "摘录": "这句话原文里没有"}]},
                     {"名称": "餐厅拥挤", "依据": ["v2"], "概述": "建议世纪加开餐厅。", "原话": [{"id": "v2", "摘录": "吃饭要靠抢"}]}],
            "内容结构": "以体验分享为主。", "评论区": "", "提问": [{"id": "v1", "问题": "传奇号是否值这个价"}], "官方反响": ""}
    monkeypatch.setattr(BW, "chat_json", lambda *a, **k: fake)
    out = NA.voices(vm)
    t1, t2 = out["议题"]
    assert t1["ids"] == ["v1"] and [q["text"] for q in t1["原话"]] == ["到底值不值"]
    assert t2["概述"] == "" and t2["原话"][0]["text"] == "吃饭要靠抢"       # 建议句丢弃，原话保留
    assert out["提问"][0]["问题"] == "传奇号是否值这个价"


def test_direction_check():
    """比较方向写反的句子丢弃（Gemini 两轮复审：“玩乐4.56低于长航4.40”）。"""
    import narrative as NA
    assert not NA.direction_ok("世纪邮轮玩乐4.56，低于长航（4.40）、重轮（4.40）")
    assert not NA.direction_ok("世纪住宿4.67高于美维5.00")
    assert NA.direction_ok("世纪邮轮玩乐4.56，低于美维（4.75）、总统（4.67），高于长航（4.40）")
    assert NA.direction_ok("年内低分占比1.7%，排第2")
    assert NA.direction_ok("世纪服务4.77高于长江行4.67，餐饮4.64高于4.20，住宿4.67高于4.07")
    import brief_writer as BW
    assert not BW.advice("用户并建议选阳台房") and BW.advice("建议加强餐饮管理")
