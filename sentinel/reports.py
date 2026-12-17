#!/usr/bin/env python3
"""正式文档生成（内部资料）：
  standard  → 舆情分类与风险分级预警基线标准（首期测试版）
  weekly    → 舆情与竞品周报（按需求文档 三.2）
  brand     → 品牌力监测与传播节点评估报告（四）
  xlsx      → 监控明细与指标数据表
用法: python3 sentinel/reports.py all --asof 2026-11-26
注意：对外文档不出现平台链接与技术实现用语。
"""
import os, re, json, sqlite3, argparse, datetime as dt
import pandas as pd, yaml
from docx import Document
from docx.shared import Pt, RGBColor, Cm
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.oxml import OxmlElement
S = os.path.dirname(os.path.abspath(__file__)); DATA = os.path.join(S, "data"); OUT = os.path.join(S, "reports"); os.makedirs(OUT, exist_ok=True)
Y = lambda n: yaml.safe_load(open(os.path.join(S, "config", n)))
NAVY = RGBColor(0x1B, 0x36, 0x5D); FONT = "Noto Sans CJK SC"
BANNED = re.compile(r"爬虫|抓取|验证码|账号|登录|导出|截图|API|接口|https?://|www\.|\.com|\.cn")
PFN = {"xhs": "小红书", "douyin": "抖音", "kuaishou": "快手", "weibo": "微博", "bilibili": "B站", "zhihu": "知乎", "wechat_channels": "视频号", "wechat_mp": "微信公众号", "mafengwo": "马蜂窝", "ota": "OTA评价"}

def doc_new(title, sub):
    d = Document(); st = d.styles["Normal"]; st.font.name = FONT; st.font.size = Pt(10.5); st.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
    for s in d.sections: s.left_margin = s.right_margin = Cm(2.2)
    hp = d.sections[0].header.paragraphs[0]; hp.text = "内部资料　注意保密"; hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT; hp.runs[0].font.size = Pt(9); hp.runs[0].font.color.rgb = RGBColor(0x8B, 0x3A, 0x3A)
    p = d.add_paragraph(); r = p.add_run("内部资料"); r.bold = True; r.font.color.rgb = RGBColor(0x8B, 0x3A, 0x3A)
    p = d.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER; r = p.add_run(title); r.bold = True; r.font.size = Pt(18); r.font.color.rgb = NAVY
    p = d.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER; r = p.add_run(sub); r.font.size = Pt(10); r.font.color.rgb = RGBColor(0x5C, 0x65, 0x70)
    return d
def H(d, t, lvl=1):
    p = d.add_heading(level=lvl); r = p.add_run(t); r.font.color.rgb = NAVY; r.font.name = FONT; r._element.rPr.rFonts.set(qn("w:eastAsia"), FONT); r.font.size = Pt(14 if lvl == 1 else 12)
def P(d, t): d.add_paragraph(t)
def B(d, t): d.add_paragraph(t, style="List Bullet")
def shade(cell, hexc):
    tcPr = cell._element.get_or_add_tcPr(); s = OxmlElement("w:shd"); s.set(qn("w:val"), "clear"); s.set(qn("w:fill"), hexc); tcPr.append(s)
def T(d, df, widths=None, max_rows=40):
    df = df.head(max_rows).fillna("")
    t = d.add_table(rows=1, cols=len(df.columns)); t.style = "Table Grid"
    for i, c in enumerate(df.columns):
        cell = t.rows[0].cells[i]; cell.text = str(c); shade(cell, "1B365D"); run = cell.paragraphs[0].runs[0]; run.font.color.rgb = RGBColor(255, 255, 255); run.bold = True; run.font.size = Pt(9)
    for row in df.itertuples(index=False):
        cells = t.add_row().cells
        for i, v in enumerate(row):
            v = f"{v:,.1f}".rstrip("0").rstrip(".") if isinstance(v, float) else str(v)
            cells[i].text = v
            for pr in cells[i].paragraphs:
                for r in pr.runs: r.font.size = Pt(9)
    d.add_paragraph()
def save(d, name):
    txt = "\n".join(p.text for p in d.paragraphs) + "\n".join(c.text for t in d.tables for r in t.rows for c in r.cells)
    bad = sorted(set(BANNED.findall(txt)))
    if bad: raise SystemExit(f"{name} 含禁用词 {bad}")
    p = os.path.join(OUT, name); d.save(p); print(p); return p

# ---------------------------------------------------------------- 标准
def standard(asof):
    R, X = Y("risk_rules.yaml"), Y("taxonomy.yaml")
    d = doc_new("世纪游轮舆情分类与风险分级预警基线标准", f"首期测试版｜{asof}｜试运行中按实际情况调整")
    H(d, "一、制定依据与适用范围")
    P(d, "本标准依据品牌部《世纪游轮品牌侧舆情及竞品监控需求》第一部分第3、4、5条制定，参照市面主流舆情监测系统（新浪舆情通、清博舆情、识微商情、蚁坊鹰击等）的通行做法：敏感事件类型触发、单条传播量分平台阈值、同类问题聚集、热度增速与发布主体影响力加权五类规则组合判断。阈值为首期测试基线，试运行四周后按误报、漏报情况复盘调整。")
    P(d, "适用于世纪游轮（含未直接提及品牌、但可通过船名、航线、产品名关联的内容）在主要社交媒体、OTA及旅游交易平台、资讯平台的公开内容、评论区、商品评价区及用户追评。竞品内容执行同一分类，仅用于对比分析，不触发预警。")
    H(d, "二、自动分类口径")
    P(d, "1. 情感倾向：正面、负面、中性。交易平台评价结合评分与文本；评分4分以上但含“但是/唯一不足”等转折并指出具体问题的，标记为“混合评价·含负面点”，纳入负面问题统计但不单独触发二级以上预警。")
    P(d, "2. 负面问题五大类及子类（问题类型与默认责任部门）：")
    rows = []
    for cat, cd in X["categories"].items():
        for sub, sd in cd["subtypes"].items(): rows.append(dict(大类=cat, 子类=sub, 问题类型=cd["problem_type"], 默认责任部门=sd["dept"]))
    T(d, pd.DataFrame(rows), max_rows=60)
    P(d, "注：“安全隐患与人身伤害”“行程安排与节奏”“综合体验差”为在文档所列子类基础上的补充子类，便于归集无法归入具体子类的问题；如品牌部不需要，可合并回上级大类。")
    P(d, "3. 关联对象：船舶、航线（渝宜下水、宜渝上水、渝沪全程、渝汉/宜汉、奉节—茅坪观光）、产品（交易平台商品与套餐）、航次（评价中的出发日期）、责任部门。")
    P(d, "4. 信息状态：新发现（本期首次发现）、持续传播（多次监测到且互动增长20%以上）、重复内容（与已有内容高度相似，如跨平台转载）、已处理（关联工单已归档）、历史收录（早于本期的存量内容）。")
    P(d, "5. 事实真伪初判：沿用“属实、夸大、不实、待核实”。系统依据品牌事实库（如不在运营的船舶、二销项目、儿童计价表述）与表述特征给出初判，最终以责任部门核实结果为准。")
    H(d, "三、三级风险分级标准")
    T(d, pd.DataFrame([
        dict(等级="一级｜重大舆情", 判定条件="①涉及游轮安全、食品安全、群体性投诉的负面内容，命中即定级，不以条数或传播量为前提；②媒体曝光；③单条负面达到平台一级传播阈值；④7天内同类负面≥10条，或72小时内≥3个平台出现同一事件；⑤单日新增≥20条且为前7日日均10倍以上", 处置要求="立即预警，推送企业微信并提醒负责人"),
        dict(等级="二级｜重点关注", 判定条件="①单条负面达到平台二级传播阈值；②7天内同类负面≥3条；③单日新增≥5条且为前7日日均3倍以上；④维权曝光、实际体验与宣传不符、安全隐患与人身伤害、品牌声誉突发事件等敏感类型；⑤媒体类发布主体的负面内容上调一级", 处置要求="及时推送并持续跟踪"),
        dict(等级="三级｜一般评价", 判定条件="普通差评、个别服务投诉、混合评价中的负面点，尚未形成明显传播", 处置要求="纳入日常监控与周报汇总")]))
    H(d, "四、各平台单条内容传播阈值（首期测试基线）")
    P(d, "互动量=点赞+评论+转发/分享+收藏；平台不提供的指标按0计。统计周期：单条内容取最近一次监测值；增速按24小时；聚集按滚动7天；基线按前7日日均。")
    rows = []
    for k, v in R["platform_thresholds"].items():
        def f(a): return f"{v[a]:,}" if a in v else "—"
        rows.append({"平台": v["name"], "二级·互动": f("l2_engagement"), "一级·互动": f("l1_engagement"), "二级·播放/阅读": f("l2_views"), "一级·播放/阅读": f("l1_views"),
                     "二级·转发": f("l2_shares"), "一级·转发": f("l1_shares"), "二级·评论": f("l2_comments"), "一级·评论": f("l1_comments")})
    T(d, pd.DataFrame(rows))
    P(d, f"OTA评价：有用数≥{R['platform_thresholds']['ota']['l2_useful']}为二级、≥{R['platform_thresholds']['ota']['l1_useful']}为一级；评论区单条负面评论点赞≥{R['comment_thresholds']['l2_likes']}为二级、≥{R['comment_thresholds']['l1_likes']}为一级。")
    P(d, "对于安全等重大风险，不单纯以发文数量判断：命中安全事故、食品安全、群体性投诉的本品牌负面内容直接定为一级；假设性、提问式表述（如“万一”“会不会”）及新闻会议通稿语境降为二级，由人工研判。")
    H(d, "五、预警推送、跟踪与响应时效（建议）")
    T(d, pd.DataFrame([dict(等级=k, 推送=v["push"], 跟踪=v["track"], 处置=v["handle"]) for k, v in R["response_sla"].items()]))
    P(d, "预警内容包含：平台、原文链接、发布时间、核心问题、传播数据、风险等级、关联产品、判定依据及建议责任部门。同一事件跨平台多条内容归并为一个事件编号；已推送事件仅在等级上调、新增内容或互动增长50%以上时再次提醒。")
    P(d, R["collection_frequency_advice"])
    H(d, "六、闭环处理流程")
    P(d, "舆情发现 → 风险判断 → 责任部门分配 → 问题核实及处理 → 持续跟踪 → 结果归档。二级及以上事件（近一年）与三级事件（近30天）自动建档，记录原始内容与传播数据；处理进度分为待分配、处理中、已回应、跟踪中、已归档。用户联系、公开回复及重大舆情处置由业务人员确认执行。")
    H(d, "七、试运行调整机制")
    B(d, "每周统计预警条数、人工确认的误报与漏报，误报率高于30%的规则上调阈值，出现漏报的类型补充关键词或下调阈值。")
    B(d, "品牌部可补充关键词、船名、产品名和事实库条目；补充后次日生效。")
    B(d, "平台返回粉丝数后，启用“粉丝≥10万的发布主体负面内容上调一级”规则。")
    return save(d, f"世纪游轮舆情分类与风险分级预警基线标准_{asof.replace('-', '')}.docx")

# ---------------------------------------------------------------- 周报
def collect_runs(since=None):
    """采集台账：(本系统最早一次采集日期, 本期采集成功的渠道)。只读 collect.db。"""
    path = os.environ.get("CRUISE_COLLECT_DB", os.path.join(DATA, "collect.db"))
    if not os.path.exists(path):
        return None, []
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        first = c.execute("select min(started_at) from runs").fetchone()[0]
        ok = [r[0] for r in c.execute("select distinct platform from runs where status in ('ok_new','ok_no_new') and started_at>=? order by 1", (since or "",))]
    except sqlite3.Error:
        first, ok = None, []
    finally:
        c.close()
    return (str(first)[:10] if first else None), ok


def weekly(asof):
    D = json.load(open(os.path.join(DATA, "dashboard.json")))
    ws, ps = D["week_senti"], D["prev_senti"]
    first, ok_channels = collect_runs(D["week"][0])
    prev_ok = not first or first <= D["prev_week"][0]      # 2026-12-16：系统刚开始采集时“上周”只有搜索回溯到的少量内容，不做环比
    d = doc_new("世纪游轮舆情与竞品监测周报", f"监测周期 {D['week'][0]} 至 {D['week'][1]}" + (f"｜对比上周 {D['prev_week'][0]} 至 {D['prev_week'][1]}" if prev_ok else f"｜系统 {first} 开始采集，本期不做环比"))
    H(d, "一、本周要点")
    def chg(a, b): return f"{(a - b) / b * 100:+.0f}%" if b else "—"
    B(d, f"本周世纪游轮相关内容与评价共{ws['合计']}条" + (f"（上周{ps['合计']}条，环比{chg(ws['合计'], ps['合计'])}）" if prev_ok else "") + f"，正面{ws['正面']}条（{ws['正面占比']}%），中性{ws['中性']}条，负面{ws['负面']}条（{ws['负面占比']}%）。")
    B(d, f"高风险舆情：本周新增一级{D['n_hi']['L1_week']}起、二级{D['n_hi']['L2_week']}起；累计在册二级及以上事件{D['n_hi']['L1'] + D['n_hi']['L2']}起。工单状态：" + "、".join(f"{k}{v}件" for k, v in D["case_stat"].items()) + "。")
    if D["sub_week"]: B(d, "本周负面问题集中在：" + "、".join(f"{k}{v}条" for k, v in D["sub_week"].items()) + "。")
    if D.get("data_gaps"):   # 2026-12-15：未采到的渠道如实写明，不当作“无新增/零负面”
        B(d, "数据完整性：本期以下渠道未采到，相关口碑变化无法判断，不按“无新增”处理——" + "；".join(f"{g['渠道']}（{g['原因']}）" for g in D["data_gaps"]) + "。")
    if D.get("review_queue"):
        B(d, f"待人工复核：{len(D['review_queue'])}条评价语气中性或评分不低，但写到受伤、食品安全、群体投诉或维权，已列入复核清单。")
    H(d, "二、舆情情况")
    H(d, "1. 正面、负面、中性评价数量及占比", 2)
    T(d, pd.DataFrame([dict(周期="本周", **{k: ws[k] for k in ("正面", "中性", "负面", "合计")}, 正面占比=f"{ws['正面占比']}%", 负面占比=f"{ws['负面占比']}%")]
                      + ([dict(周期="上周", **{k: ps[k] for k in ("正面", "中性", "负面", "合计")}, 正面占比=f"{ps['正面占比']}%", 负面占比=f"{ps['负面占比']}%")] if prev_ok else [])))
    H(d, "2. 主要负面问题分类、重点案例及变化趋势", 2)
    cats = ["行程履约", "产品体验", "服务投诉", "交易纠纷", "重大风险"]
    T(d, pd.DataFrame([dict(大类=c, 本周=D["cat_week"].get(c, 0), **({"上周": D["cat_prev"].get(c, 0)} if prev_ok else {})) for c in cats]))
    wk = pd.DataFrame(D["weeks"]).tail(8)
    if first and len(wk):
        wk = wk[wk["周"].astype(str) >= first[5:]] if wk["周"].astype(str).str.len().max() <= 5 else wk[wk["周"].astype(str) >= first]
    if len(wk) >= 2: T(d, wk.rename(columns={"周": "周止"}))
    rn = pd.DataFrame(D["recent_neg"])
    if len(rn):
        P(d, "本周重点案例：")
        for r in rn.head(8).itertuples():
            B(d, f"[{r.platform}｜{r.date}｜{r.ships or '未指明船舶'}｜{r.category}·{r.subtype}｜{['','一级','二级','三级'][int(r.risk_level or 3)]}] {str(r.text)[:110]}")
    H(d, "3. 高风险舆情数量、处理进度及未解决事项", 2)
    hi = pd.DataFrame(D["hi_events"])
    if len(hi):
        hi["等级"] = hi.risk_level.map({1: "一级", 2: "二级"})
        T(d, hi[["等级", "category", "subtype", "ship", "platforms", "n_items", "last_date", "dept"]].rename(columns={"category": "大类", "subtype": "问题", "ship": "船舶", "platforms": "平台", "n_items": "条数", "last_date": "最近发布", "dept": "建议部门"}).head(12))
    todo = pd.DataFrame(D["todo"])
    if len(todo):
        P(d, f"未解决事项（未归档工单{len(todo)}件，列示前10件）：")
        T(d, todo[["case_id", "risk_level", "progress", "dept", "subtype", "ship", "rep_date"]].rename(columns={"case_id": "工单", "risk_level": "等级", "progress": "进度", "dept": "部门", "subtype": "问题", "ship": "船舶", "rep_date": "发布"}).head(10))
    if not len(hi) and not len(todo): P(d, "本周无一级、二级事件，无未解决工单。")
    H(d, "4. 用户集中关注的产品服务问题与改进建议", 2)
    if D["improve"]: T(d, pd.DataFrame(D["improve"]).rename(columns={"条数": "累计条数"}))
    else: P(d, "本周未出现集中反映的问题。")
    if D["pos_highlights"]: P(d, "用户普遍认可的亮点（正面评价提及次数）：" + "、".join(f"{k}{v}" for k, v in D["pos_highlights"].items()) + "。")
    H(d, "三、竞品情况")
    H(d, "1. 品牌声量及传播表现对比（近90天公开内容）", 2)
    v = pd.DataFrame(D["volume"]); v["品牌"] = v.apply(lambda r: r["品牌"] + ("（名单外）" if not r["名单内"] else ""), axis=1)
    vcols = ["品牌", "内容量", "内容占比%", "互动量", "互动占比%", "官方", "达人", "媒体", "普通用户"] + [c for c in ("AI提及率", "AI首推率") if pd.to_numeric(v[c], errors="coerce").notna().any()]
    T(d, v[vcols].rename(columns={"官方": "官方发布", "达人": "达人推广", "媒体": "媒体报道", "普通用户": "用户自发", "AI提及率": "AI助手提及率%", "AI首推率": "AI助手首推率%"}))
    P(d, "注：内容量为按品牌与船名关键词检索得到的样本量，用于相对比较；发布主体类型按名称与互动特征自动识别，供参考。")
    off = v[pd.to_numeric(v["官方"], errors="coerce").fillna(0) > 0]
    if len(off) and len(off) < len(v):   # 2026-12-16：只接入了部分品牌官方号时，互动占比会严重偏向这些品牌
        P(d, "提示：官方发布内容目前只覆盖" + "、".join(off["品牌"].astype(str)) + "，其余竞品的官方号还在核验，"
             "所以互动量与互动占比偏向上述品牌，比较竞品传播力时请以“用户自发”列为准。")
    H(d, "2. 竞品本周主要营销动作及热门传播内容", 2)
    cm = pd.DataFrame(D["comp_moves"])
    if len(cm):
        for r in cm.head(10).itertuples(): B(d, f"[{r.primary_brand}｜{r.platform}｜{r.date}｜互动{int(r.engagement)}] {(str(r.title) + ' ' + str(r.text)).strip()[:100]}")
    H(d, "3. 用户关注热点、口碑差异及行业趋势", 2)
    rep = pd.DataFrame(D["reputation"])
    if len(rep):
        pv = rep.pivot_table(index="品牌", columns="维度", values="正面占比").round(1).reset_index()
        T(d, pv)
        P(d, "表中为各品牌在相同体验维度上的好评率（正面÷（正面+负面），%），有倾向样本不足10条的维度不列示。")
    H(d, "四、内容建议（品牌内容生产与GEO优化选题）")
    for r in D["geo"]: B(d, f"{r['选题方向']}（{r['依据']}）")
    H(d, "附：数据说明")
    fr = D.get("freshness", {})
    if fr: P(d, "各渠道最新数据日期：" + "；".join(f"{k} {v}" for k, v in sorted(fr.items(), key=lambda x: x[1], reverse=True) if k in ("携程", "飞猪", "小红书", "抖音", "微博", "B站", "知乎", "视频号")) + "。社交媒体本周数据如未更新至周期末，本周数量偏低，环比仅供参考。")
    P(d, "数据来源：在线旅游平台公开评价与产品页面、社交媒体公开内容（含评论区）、平台热榜与搜索指数。分类与风险等级为系统初判，需业务部门核实。"
         + (f"本期采集成功的渠道：{'、'.join(x for x in (re.sub(r'^TikHub·', '', y) for y in ok_channels) if x not in ('传播追踪', '官方号'))}。" if ok_channels else "")
         + "未列出的渠道本期没有数据，相应结论不适用；未采到的原因见“一、本周要点”中的数据完整性。")
    return save(d, f"世纪游轮舆情与竞品监测周报_{asof.replace('-', '')}.docx")

# ---------------------------------------------------------------- 品牌力
def brand(asof):
    D = json.load(open(os.path.join(DATA, "dashboard.json")))
    d = doc_new("世纪游轮品牌力监测与传播节点评估报告", f"首期｜数据截至 {asof}")
    H(d, "一、评估框架")
    T(d, pd.DataFrame([
        dict(维度="品牌声量", 指标="提及量、内容发布量、互动量、用户自发量、与竞品声量占比", 当前数据="已具备（公开内容样本）"),
        dict(维度="品牌搜索", 指标="品牌名/船名/航线搜索指数及与竞品搜索份额", 当前数据="需开通百度指数、巨量算数、微信指数等搜索指数服务后接入；暂以AI助手提及率作参考"),
        dict(维度="品牌口碑", 指标="正负面占比、推荐倾向、核心产品与服务评价变化", 当前数据="已具备"),
        dict(维度="品牌知名度", 指标="目标客群提示前/提示后认知度", 当前数据="需问卷或第三方品牌调研；已提供问卷设计"),
        dict(维度="用户偏好", 指标="好感度、选择考虑度、首选品牌比例、推荐意愿", 当前数据="需问卷；暂以AI助手首推率、用户主动推荐与比较讨论倾向作行为参考")]))
    H(d, "二、常态监测：月度趋势")
    bp = pd.DataFrame(D["brandpower_month"])
    if len(bp):
        cen = bp[bp.品牌 == "世纪"].tail(12)[["周期", "提及量", "声量占比%", "内容发布量", "互动量", "用户自发量", "正面占比", "负面占比", "推荐倾向"]]
        T(d, cen.rename(columns={"周期": "月份", "正面占比": "正面%", "负面占比": "负面%"}))
        P(d, "推荐倾向=（含推荐/值得/还会再来的条数－含不推荐/避雷/不值的条数）÷两者之和×100。声量占比为世纪在长江游轮主要品牌合计提及量中的占比。")
    q = pd.DataFrame(D["brandpower_quarter"])
    if len(q):
        pv = q.pivot_table(index="品牌", columns="周期", values="声量占比%").round(1).reset_index(); T(d, pv)
    H(d, "三、节点专项评估（基线=宣发前28天，按日均值比较）")
    ce = pd.DataFrame(D["campaigns"])
    for name, g in ce.groupby("节点", sort=False):
        H(d, name, 2)
        cg = g[g.品牌 == "世纪"][["窗口", "起", "止", "有效天数", "日均提及", "日均提及变化率%", "日均互动", "日均互动变化率%", "正面占比", "正面占比变化pp", "负面占比变化pp"]]
        T(d, cg)
        ctl = g[(g.品牌 != "世纪") & (g.窗口 == "宣发期")][["品牌", "日均提及", "日均提及变化率%"]]
        if len(ctl): P(d, "同期竞品对照（宣发期日均提及及变化率）：" + "；".join(f"{r.品牌} {r.日均提及}（{r._3 if r._3 == r._3 else '—'}%）" for r in ctl.itertuples()))
    P(d, "解读要点：变化率需结合旅游淡旺季、节假日和同期竞品变化判断；若竞品同期同步上升，增量更可能来自季节因素。宣发后30天窗口未满的节点，以已过天数计算日均值。")
    H(d, "四、AI助手中的品牌表现")
    llm = D["llm"]
    if llm: T(d, pd.DataFrame([dict(品牌=b, 提及率=v["提及率"], 首推率=v["首推率"], 样本=v["样本"]) for b, v in llm.items()]))
    H(d, "五、品牌知名度与偏好问卷（建议方案）")
    for t in ["对象：近两年有长线旅游经历、计划未来一年内出游的30—65岁人群及其子女决策者，样本不少于600份，按重庆、成渝周边、长三角、珠三角、京津分层。",
              "提示前认知：“提到长江三峡游轮，您首先想到哪些品牌？”（开放题，记录第一提及与全部提及）。",
              "提示后认知：出示世纪、长江探索、长江行、长航、重轮、美维、黄金、华夏、楚天、星际品牌名称，询问“听说过哪些”。",
              "好感度与考虑度：对听说过的品牌按5分制评价好感；“如果出游，会考虑哪些品牌”；“最可能首选哪个品牌”。",
              "推荐意愿：0—10分推荐可能性（计算净推荐值），并询问原因。",
              "频次：每年两次（旺季前3月、9月），重大节点可加做一次快速调研；与本报告公开数据指标并列对比。"]: B(d, t)
    H(d, "六、数据限制")
    for t in ["公开内容为按关键词检索得到的样本，适合趋势与相对比较，不代表全网总量；曝光量仅部分平台可得。",
              "搜索指数需开通相应服务后接入；知名度与偏好需问卷或第三方调研，本报告未做推断。",
              "部分平台（微信公众号、快手、美团、大众点评）尚未形成常态化数据；去哪儿仅有产品与销量、马蜂窝仅有公开问答，相关结论以此为限。"]: B(d, t)
    return save(d, f"世纪游轮品牌力监测与传播节点评估报告_{asof.replace('-', '')}.docx")

def xlsx(asof):
    c = sqlite3.connect(os.path.join(DATA, "sentinel.db"))
    it = pd.read_sql("select * from items where brands != '' or category != ''", c)
    ren = dict(source_type="内容类型", platform="平台", primary_brand="主品牌", brands="涉及品牌", match_type="关联方式", ships="船舶", route="航线", product="产品/套餐", voyage="航次",
               date="发布日期", title="标题", text="内容", account_type="发布主体类型", rating="评分", likes="点赞/有用", comments="评论", shares="转发", collects="收藏", views="播放/阅读",
               engagement="互动量", sentiment="情感", category="负面大类", subtype="问题子类", problem_type="问题类型", dept="责任部门", risk_level="风险等级", info_status="信息状态",
               ai_verification="真伪初判", event_id="事件编号", topics="关注主题")
    it = it[list(ren)].rename(columns=ren)
    for col in ("内容", "标题"): it[col] = it[col].fillna("").astype(str).str.replace(r"https?://\S+", "", regex=True).str.replace(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", regex=True)
    ev = pd.read_sql("select event_id 事件编号, brand 品牌, category 大类, subtype 问题, ship 船舶, route 航线, platforms 平台, n_items 条数, n_negative 负面条数, first_date 首发, last_date 最近, total_engagement 互动, risk_level 等级, risk_reasons 判定依据, dept 建议部门 from events", c)
    cs = pd.read_sql("select case_id 工单, event_id 事件编号, created_at 建档时间, risk_level 等级, category 大类, subtype 问题, problem_type 问题类型, ship 船舶, voyage 航次, platforms 平台, rep_date 发布, dept 责任部门, owner 负责人, progress 进度, verification 核实结果, ai_verification 真伪初判, measures 处理措施, follow_up 跟踪, result 结果, archived_at 归档时间 from cases", c)
    out = os.path.join(OUT, f"世纪游轮舆情监控明细_{asof.replace('-', '')}.xlsx")
    with pd.ExcelWriter(out) as w:
        it.to_excel(w, sheet_name="监控明细", index=False); ev.to_excel(w, sheet_name="舆情事件", index=False); cs.to_excel(w, sheet_name="处理工单", index=False)
        for n, f in (("品牌力_月", "brandpower_monthly.csv"), ("品牌力_季", "brandpower_quarterly.csv"), ("品牌力_年", "brandpower_annual.csv"), ("节点评估", "campaign_eval.csv")):
            pd.read_csv(os.path.join(DATA, f)).to_excel(w, sheet_name=n, index=False)
    print(out); return out

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("what", choices=["standard", "weekly", "brand", "xlsx", "all"]); ap.add_argument("--asof", default=dt.date.today().isoformat()); a = ap.parse_args()
    for w in (["standard", "weekly", "brand", "xlsx"] if a.what == "all" else [a.what]): globals()[w](a.asof)
