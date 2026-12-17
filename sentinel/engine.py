#!/usr/bin/env python3
"""世纪游轮舆情识别引擎（品牌部需求 一.1–一.4、二.2）
数据源 → 统一条目表 → 品牌/船舶/航线识别（含未点名关联）→ 情感 → 五大类负面分类 → 问题类型/责任部门 →
信息状态 → 单条风险 → 事件归并 → 事件级风险（聚集/增速/硬触发）→ 写入 SQLite（data/sentinel.db）与 CSV。
用法: python3 sentinel/engine.py run [--asof 2026-11-26]
"""
import os, re, sys, json, glob, hashlib, sqlite3, argparse, datetime as dt
import pandas as pd, yaml
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S = os.path.join(ROOT, "sentinel"); DATA = os.path.join(S, "data"); os.makedirs(DATA, exist_ok=True)
sys.path.insert(0, os.path.join(ROOT, "scripts")); sys.path.insert(0, S)
DB = os.path.join(DATA, "sentinel.db")
import watch as W_   # 个案专项盯防（sentinel/watch.py）
Y = lambda n: yaml.safe_load(open(os.path.join(S, "config", n)))
ENT, TAX, RISK, FACT = Y("entities.yaml"), Y("taxonomy.yaml"), Y("risk_rules.yaml"), Y("facts.yaml")
PF_NAME = {"xhs": "小红书", "douyin": "抖音", "zhihu": "知乎", "weibo": "微博", "bilibili": "B站", "wechat_channels": "视频号",
           "wechat_mp": "微信公众号", "kuaishou": "快手", "mafengwo": "马蜂窝"}
CAT_PRIORITY = ["重大风险", "交易纠纷", "服务投诉", "行程履约", "产品体验"]

def h(*a): return hashlib.md5("|".join(str(x) for x in a).encode()).hexdigest()[:16]
def num(x):
    try:
        v = float(x); return 0.0 if v != v else v
    except Exception: return 0.0

# ---------------- 实体识别 ----------------
def _alt(words): return "|".join(re.escape(w) for w in sorted(set(words), key=len, reverse=True))
BRAND_RX, SHIP_RX, ALIAS_RX = {}, {}, {}
for b, bd in ENT["brands"].items():
    words = list(bd.get("aliases", []))
    for ship, al in (bd.get("ships") or {}).items():
        SHIP_RX[ship] = (b, re.compile(_alt(al), re.I)); words += al
    BRAND_RX[b] = re.compile(_alt(words), re.I); ALIAS_RX[b] = re.compile(_alt(bd.get("aliases", [])), re.I)
CTX = re.compile(ENT["cruise_context"])
IMPL = ENT["brands"]["世纪"]["implicit"]
IMPL_RX = re.compile(_alt(IMPL["bare_ship"] + IMPL["product"]))
# 裸船名的排他：其他品牌同名词（如“长江传说/长江神话”“海洋神话号”）
IMPL_EXCL = re.compile(r"(?:海洋|皇家|长江|总统|星际|华夏|美维|凯)(?:梦想|远航|荣耀|凯歌|绿洲|传奇)号?")
ROUTE_RX = {k: re.compile(v) for k, v in ENT["routes"].items()}
OTA_BRAND = {"世纪游轮(冠达)": "世纪", "美维(美国维多利亚系列)": "美维", "长江黄金游轮": "黄金", "长江行游轮": "长江行", "总统游轮": "总统"}
def ota_brand(brand, ship=""):
    """平台商品页品牌 → 监测品牌；船名命中实体库中其他品牌的船时以船为准（业务答复：总统6号/2号属楚天系列）。"""
    b = OTA_BRAND.get(brand, brand if brand in ENT["brands"] else "")
    s = str(ship or "")
    if s and s != "nan":
        for nm, (bb, rx) in SHIP_RX.items():
            if rx.search(s): return bb
    return b

# 2026-12-14 增补：海上邮轮语境下的同名船（如「梦想号邮轮」日韩航线、MSC荣耀号）不推断为世纪；「医美」中的「美维」不计为美维品牌
SEA_RX = re.compile(r"MSC|地中海邮轮|歌诗达|皇家加勒比|日韩|韩日|日元|韩元|济州|福冈|长崎|冲绳|釜山|成真邮轮|蓝梦|天海邮轮|上海邮轮|邮轮港|吴淞|公主号|星梦邮轮|招商伊敦|爱达|鼓浪屿|海上农家乐|海洋邮轮|出海|公海", re.I)
# 2026-12-17：裸船名（梦想号、荣耀号…）必须同时有长江语境才推断为世纪——小红书“12.15梦想号取消…日元韩元换了”（海上邮轮）被算成世纪梦想号，写进了周报负面议题
YANGTZE_RX = re.compile(r"三峡|长江|宜昌|重庆|丰都|奉节|巫山|巫峡|瞿塘|西陵|白帝城|神女|鬼城|三峡大坝|石宝寨|小三峡|神农溪|万州|荆州|渝沪")
def detect_brands(text):
    t = re.sub(r"医美", "医_", text or ""); found = {b for b, rx in ALIAS_RX.items() if rx.search(t)}
    if CTX.search(t): found |= {b for s_, (b, rx) in SHIP_RX.items() if rx.search(t)}
    ships = sorted({s for s, (b, rx) in SHIP_RX.items() if rx.search(t) and (b in found)})
    implicit = False
    if "世纪" not in found and CTX.search(t) and YANGTZE_RX.search(t):
        m = [x for x in IMPL_RX.findall(t)]
        if m and not IMPL_EXCL.search(t) and not SEA_RX.search(t): found.add("世纪"); implicit = True
    return found, ships, implicit

def detect_route(text): return "|".join(k for k, rx in ROUTE_RX.items() if rx.search(text or ""))

# ---------------- 情感 ----------------
# 2026-12-16：“值不值/值不值得”是正反问句，不算“不值”（小红书“船票一万多值不值？”被判负面并上了晨报）
NEG_WORDS = r"(?<![就还相])差(?![别距异不多点个价旅])|坑|失望|后悔|垃圾|难吃|恶心|糟糕|(?<!值)不值|骗|投诉|退款|避雷|踩雷|劝退|吐槽|无语|气愤|生气|离谱|敷衍|冷漠|态度差|脏|臭|吵|霉|不推荐|别去|千万别|一般般|不满意|不行|太累|上当|被宰|强制|乱收费|维权|曝光|不舒服|遭罪|拉胯|拉跨|翻车|崩溃|郁闷|憋屈"
POS_WORDS = r"好|棒|赞|满意|推荐|喜欢|舒服|舒适|干净|热情|贴心|周到|美味|好吃|值得|惊喜|难忘|完美|愉快|开心|不错|超值|划算|专业|耐心|漂亮|震撼|安心|省心|五星|一流"
NEGATE = re.compile(r"(?:不|没|没有|毫不|一点也不|一点都不|并不|不会|无|绝不|不算|不太)(?:太|是很|很|那么|算)?(?=" + NEG_WORDS + r")")
NEG_RX, POS_RX = re.compile(NEG_WORDS), re.compile(POS_WORDS)
POS_NEGATED = re.compile(r"(?:不|没|没有|不太|不怎么|并不|一点也不|不够)(?:太|很|那么|是很)?(?:好|满意|推荐|舒服|干净|热情|值得|好吃|专业|划算)")

def neutralize(t):
    """去掉否定后的负面词（如“不脏”“一点不累”）及反问（“难道不值得…吗”），避免误判。"""
    t = re.sub(r"难道不[^。！？?]{0,20}[吗？?]", "", t or "")
    t = re.sub(r"(?:好像|像|仿佛|感觉|如同)[^，。,\s]{0,8}(?:要|会)?(?:撞船|沉船|翻船|着火|起火)(?:一样|似的)", "", t)   # 比喻不是事故
    t = re.sub(r"不踩(?:坑|雷)|避开[^，。\s]{0,6}(?:的)?坑|避坑(?:指南|攻略|手册)", "", t)
    t = t.replace("入坑", "").replace("坑位", "")   # 粉丝用语“入坑”不是负面
    t = re.sub(r"河南[^\s]{0,12}火灾事故[^\s。]{0,30}遇难", "", t)   # 转载的无关新闻标题（河南火灾）不应触发游轮安全事件
    return re.sub(r"(?:不|没|没有|毫不|一点也不|一点都不|并不|不会|绝不)(?:太|是很|很|那么|算)?(?:" + NEG_WORDS + r"|累|晕|赶|贵|冷|潮|旧|骨折|受伤|摔伤)", "", t or "")

def sentiment(text, rating=None):
    t = text or ""; nt = neutralize(t)
    pn = len(POS_NEGATED.findall(t)); n = len(NEG_RX.findall(nt)) + pn; p = max(0, len(POS_RX.findall(nt)) - pn)
    if rating is not None and rating == rating:
        r = float(rating)
        if r <= 2: return "负面"
        if r < 3: return "负面"    # 携程/同程/飞猪评分低于3分即中差评（审计20261127：此前2.x分评价被判中性，漏报约三分之一）
        if r <= 3: return "负面" if n >= 1 else "中性"
        if r >= 4: return "负面" if n >= 3 and n > p else ("中性" if n >= 2 and n >= p else "正面")
    if re.search(r"[?？]|[吗呢么]$|[吗呢][~～。！!]?$", t.strip()) and n <= 1 and not re.search(r"避雷|踩雷|垃圾|投诉|失望|后悔", t): return "中性"
    if n == 0 and p == 0: return "中性"
    if n > p: return "负面"
    if p > n: return "正面"
    return "中性"

# ---------------- 分类 ----------------
SUB_RX = []
for cat, cd in TAX["categories"].items():
    for sub, sd in cd["subtypes"].items():
        SUB_RX.append((cat, sub, re.compile(sd["kw"], re.I), sd["dept"], cd["problem_type"]))
TOPIC_RX = {k: re.compile(v) for k, v in TAX["topics"].items()}
BRAND_EVT = re.compile(TAX["brand_event_kw"]); PROMO = re.compile(TAX["promo_kw"])
ACC = {k: re.compile(v, re.I) for k, v in TAX["account_types"].items()}
FACT_RX = [(f, re.compile(f["pattern"])) for f in FACT["facts"]]
EXAG = re.compile(FACT["exaggeration_kw"]); DETAIL = re.compile(FACT["detail_kw"])

INST_RX = re.compile(r"座谈会|应急演练|安全演练|警示教育|安全生产月|专项检查|隐患排查|经验交流|山西调集|全力救援")
GENERIC_RX = re.compile(TAX["categories"]["产品体验"]["subtypes"]["综合体验差"]["kw"])

# ---------------- 风险信号（2026-12-15：与整体情感分开判断） ----------------
# 伤害、食品安全、群体投诉、维权是“事实陈述”，不能因为整条评价是中性或五星就漏掉（如“服务好，但母亲在甲板滑倒骨折”）。
# 逐个分句判断；以下分句不算：演练/培训/通稿、否定（没有受伤）、假设/提醒（小心别滑倒）、设备介绍（有急救箱）、放心类正面表述。
SIGNAL_SUBS = ["游轮安全", "安全隐患与人身伤害", "食品安全", "群体性投诉", "维权曝光"]
SIGNAL_RX = {s: re.compile(TAX["categories"]["重大风险"]["subtypes"][s]["kw"]) for s in SIGNAL_SUBS}
SIG_HYPO = re.compile(r"万一|如果|假如|假设|要是|担心|害怕|怕(?:会|摔|滑)|会不会|小心|注意|当心|谨防|防止|防滑|以免|避免|提醒|是否会|可能会|容易(?:摔|滑)")
SIG_DRILL = re.compile(r"演练|演习|培训|讲解|演示|须知|说明会|座谈会|安全教育|安全检查|隐患排查|应急预案|模拟")
SIG_EQUIP = re.compile(r"急救(?:箱|包|设备|药品|培训|知识|措施|站)|有医务室|医务室(?:齐全|很好|方便|24)|救生衣|报警(?:器|装置|系统|按钮)|烟感|消防设施")
SIG_NEG = re.compile(r"(?:没有?|未|无人|毫发无|并没有|不会|不至于|幸好没|好在没)(?:人)?(?:受伤|摔伤|摔倒|跌倒|滑倒|骨折|中毒|拉肚子|落水|事故|出事)")
SIG_OK = re.compile(r"放心|有保障|很安全|非常安全|特别安全|安全感|安全性(?:高|好)|很卫生|没(?:有)?问题")
def risk_signals(text):
    out = []
    for sn in re.split(r"[。！？!?\n；;，,]", neutralize(text or "")):
        if not sn.strip() or SIG_DRILL.search(sn) or SIG_HYPO.search(sn) or SIG_NEG.search(sn) or SIG_EQUIP.search(sn) or SIG_OK.search(sn):
            continue
        for s, rx in SIGNAL_RX.items():
            if s not in out and rx.search(sn): out.append(s)
    return out

def classify(text, senti, source_type="", rating=None):
    nt = neutralize(text)
    hits = [(c, s, d, pt) for c, s, rx, d, pt in SUB_RX if rx.search(nt)]
    signals = risk_signals(text)
    # 重大风险允许在非负面情感下命中（如中性陈述的事故/维权），其余类仅对负面内容生效
    mixed = []
    cue = re.search(r"但是?|不过|唯一|美中不足|可惜|遗憾|就是|缺点|不足", text or "")
    if senti != "负面" and source_type == "商品评价" and cue and not (rating is not None and rating == rating and float(rating) >= 5):
        # 混合评价只看转折词之后的内容，避免把“前半句夸奖”里的设施/餐饮词当成问题（审计20261127：此前误判率约四分之一）
        tail = neutralize(text[cue.start():])
        mixed = [x for x in hits if x[1] != "综合体验差" and x[0] != "重大风险" and any(h_[2].search(tail) for h_ in SUB_RX if h_[1] == x[1] and h_[0] == x[0])]
    if senti != "负面":
        if INST_RX.search(text or ""): hits = [x for x in hits if x[0] != "重大风险"]   # 座谈会/演练/他地救援等机构新闻不是品牌事件
        # 中性/正面文本里的重大风险：只保留逐句确认过的风险陈述（risk_signals），不看整体情感，进入人工复核
        hits = [x for x in hits if x[0] == "重大风险" and x[1] in signals]
    if senti != "负面" and not hits and mixed: hits = mixed
    spec = [x for x in hits if x[1] != "综合体验差"]
    if spec: hits = spec
    elif hits and source_type == "内容" and len(GENERIC_RX.findall(nt)) < 2: hits = []
    if not hits: return None
    hits.sort(key=lambda x: CAT_PRIORITY.index(x[0]))
    cats = sorted({x[0] for x in hits}, key=CAT_PRIORITY.index); subs = list(dict.fromkeys(x[1] for x in hits))
    depts = list(dict.fromkeys(x[2] for x in hits))
    return dict(category=hits[0][0], subtype=hits[0][1], categories="|".join(cats), subtypes="|".join(subs),
                problem_type=hits[0][3], dept=depts[0], depts="|".join(depts))

def topics(text): return "|".join(k for k, rx in TOPIC_RX.items() if rx.search(text or ""))

def account_type(author, engagement, text=""):
    a = author if isinstance(author, str) else ""
    if ACC["官方"].search(a): return "官方"
    if ACC["媒体"].search(a): return "媒体"
    if engagement >= 5000 or ACC["达人_kw"].search(a) or re.search(r"合作|邀请体验|受邀|探船|#广告|商务合作", text or ""): return "达人"
    return "普通用户"

def verify_hint(text, source_type):
    for f, rx in FACT_RX:
        if rx.search(text or ""): return f["judgement"], f"{f['id']}:{f['fact']}"
    if EXAG.search(text or ""): return "可能夸大", "含绝对化/情绪化表述"
    if source_type == "商品评价" and DETAIL.search(text or ""): return "倾向属实", "交易平台已购评价且含具体细节"
    return "待核实", ""

# ---------------- 数据装载 ----------------
_TARGETS = None
def _fliggy_mapping():
    global _TARGETS
    if _TARGETS is None:
        p = os.path.join(ROOT, "collectors", "ota", "config", "targets.yaml")
        _TARGETS = ((yaml.safe_load(open(p, encoding="utf-8")) or {}).get("fliggy") or {}).get("mapping") or [] if os.path.exists(p) else []
    return _TARGETS

def fliggy_brand(product_id, title="", ships_mentioned=(), on_date=""):
    """飞猪商品 → 监测品牌。返回 (品牌, 映射状态)：已核验（人工映射表）/ 自动识别（标题或船名）/ 未核验（留空）。"""
    on = on_date or dt.date.today().isoformat()
    for m in _fliggy_mapping():
        if str(m.get("object_id")) == str(product_id) and str(m.get("valid_from") or "0000") <= on <= str(m.get("valid_to") or "9999"):
            return m.get("brand", ""), "已核验"
    bs = {b for s in ships_mentioned for b in [ota_brand("", s)] if b}
    tb, _, _ = detect_brands(title or "")
    if len(tb) == 1 and (not bs or bs == tb): return tb.pop(), "自动识别"
    if not tb and len(bs) == 1: return bs.pop(), "自动识别"
    return "", "未核验"

# 评分口径：只有真实星级（5 分制/10 分制）进入“平均评分”；同程好/中/差标志位、途牛满意度三档只用于情感判断，不并入星级均分。
STAR_PLATFORMS = {"携程", "飞猪", "美团", "大众点评"}
LEGACY_SCALE = {"同程": "tc_flag_mapped", "途牛": "grade3_mapped"}
TC_FLAG = {"1": 5.0, "2": 3.0, "3": 1.0}   # 同程 rating 标志位 1好/2中/3差（以采集器实测为准，见 collectors/ota/platforms/tongcheng.py）
def rating_fields(x):
    """返回 (情感判断用评分, 星级均分用评分, 评分口径)。"""
    scale = str(x.get("rating_scale") or "").strip()
    r = x.get("rating")
    r = None if r is None or r != r or str(r).strip() in ("", "nan", "None") else float(r)
    if not scale:
        scale = LEGACY_SCALE.get(x.get("platform"), "5star" if r is not None and x.get("platform") in STAR_PLATFORMS else "")
    if scale == "tc_flag" and r is None:
        r = TC_FLAG.get(str(x.get("rating_raw") or "").split(".")[0])
    star = r if scale in ("5star", "10point") else None
    return r, star, scale

def load_ota():
    rows = []
    # 历史携程/飞猪数据文件不在仓库里；新部署的机器上没有时跳过（不报错），由登录采集与 TikHub 的数据接上
    rp = os.path.join(ROOT, "reviews.csv")
    r = pd.read_csv(rp) if os.path.exists(rp) else pd.DataFrame(columns=["review_text"])
    if not os.path.exists(rp): print("WARN 未找到历史携程点评 reviews.csv，跳过", file=sys.stderr)
    for x in r.itertuples(index=False):
        text = str(x.review_text or "") if x.review_text == x.review_text else ""
        rows.append(dict(item_id=h("携程", x.ship, x.review_date, text[:100]), source_type="商品评价", platform="携程", platform_key="ota",
            brand_hint=ota_brand(x.brand, x.ship), ship_hint=str(x.ship), title="", text=text, author="", date=str(x.review_date)[:10],
            url=x.ship_url, rating=num(x.rating_5) if x.rating_5 == x.rating_5 else None, likes=num(x.useful_votes), comments=0, shares=0, collects=0, views=0,
            product=str(x.route or ""), voyage=str(x.depart_date)[:10] if x.depart_date == x.depart_date else "", query="", theme="OTA评价", parent_id="", collected_at="2026-11-26"))
    fp = os.path.join(ROOT, "fliggy_reviews.csv")
    f = pd.read_csv(fp) if os.path.exists(fp) else pd.DataFrame(columns=["review_text"])
    seen = set()
    for x in f.itertuples(index=False):
        text = str(x.review_text) if x.review_text == x.review_text else ""
        iid = h("飞猪", text[:100], x.review_date); seen.add(iid)
        rows.append(dict(item_id=iid, source_type="商品评价", platform="飞猪", platform_key="ota", brand_hint=ota_brand(x.brand, x.ship if x.ship == x.ship else ""), ship_hint=str(x.ship) if x.ship == x.ship else "",
            title="", text=text, author="", date=str(x.review_date)[:10], url=x.listing_url, rating=num(x.rating_5) if x.rating_5 == x.rating_5 else None,
            likes=num(x.useful_votes), comments=0, shares=0, collects=0, views=0, product=str(x.tags or "").split("|")[0].strip(), query="", theme="OTA评价", parent_id="", collected_at="2026-11-21"))
    for wk in sorted(glob.glob(os.path.join(ROOT, "fliggy_weekly", "*"))):
        pp = os.path.join(wk, "products.jsonl"); rp = os.path.join(wk, "reviews.jsonl")
        if not os.path.exists(rp) or not os.path.exists(pp): continue
        prods = {}
        for l in open(pp):
            p = json.loads(l); prods[str(p["id"])] = p
        for l in open(rp):
            v = json.loads(l); p = prods.get(str(v.get("id")), {})
            text = v.get("text") or ""; iid = h("飞猪", text[:100], v.get("date"))
            if iid in seen: continue
            seen.add(iid)
            # 2026-12-15：不再按商品序号区间猜品牌（缺序号时会被归到世纪）。先查 targets.yaml 的“商品ID→品牌”映射（有效期内），
            # 再按商品标题/评价提到的船名推断；都判断不了的留空，进入“待核验”，不计入任何品牌。
            sm = [s for s in (v.get("ship_mentioned") or []) if s]
            bh, map_status = fliggy_brand(str(v.get("id") or p.get("id") or ""), p.get("title", ""), sm, str(v.get("date") or "")[:10])
            rows.append(dict(item_id=iid, source_type="商品评价", platform="飞猪", platform_key="ota", brand_hint=bh, ship_hint="|".join(v.get("ship_mentioned") or []), mapping_status=map_status,
                title=p.get("title", ""), text=text, author="", date=str(v.get("date") or "")[:10], url=p.get("url", ""), rating=v.get("stars"),
                likes=0, comments=0, shares=0, collects=0, views=0, product=v.get("package") or "", query="", theme="OTA评价", parent_id="", collected_at=str(p.get("collected_at", ""))[:10]))
    return rows

def load_social():
    import monitor_social_llm as M
    rows = []; dirs = [os.path.join(ROOT, "social", "raw_20261122"), os.path.join(ROOT, "social", "raw"), os.path.join(S, "raw_social")]
    for d in dirs:
        for f in sorted(glob.glob(os.path.join(d, "*.json"))):
            try: J = json.load(open(f))
            except Exception: continue
            m = J["meta"]; job = J.get("job") or {}; res = job.get("result") or {}
            per = res.get("results") or ({res.get("platform"): res} if res.get("platform") else {})
            for pf, rr in per.items():
                for p in (rr or {}).get("posts") or []:
                    title, text = M.clean(p.get("title")), M.clean(p.get("content"))
                    if not text and pf == "xhs": text = M.clean(M.dig(p, "raw_response", "search", "note", "desc"))
                    au, d8, nc = M.post_meta(pf, p, m.get("collected_at") or "")
                    pid = f"{pf}:{p.get('post_id')}"
                    rows.append(dict(item_id=h(pid), source_type="内容", platform=PF_NAME.get(pf, pf), platform_key=pf, brand_hint="", ship_hint="",
                        title=title[:300], text=text[:4000], author=au or "", date=d8 or "", url=p.get("url") or "", rating=None,
                        likes=num(p.get("likes")), comments=num(nc if nc is not None else len(p.get("comments") or [])), shares=num(p.get("shares")),
                        collects=num(p.get("favs")), views=num(p.get("views")), product="", query=m.get("query", ""), theme=m.get("theme", ""), parent_id="",
                        collected_at=m.get("collected_at", "")))
                    for c in p.get("comments") or []:
                        ct = M.clean(c.get("content"))
                        if not ct: continue
                        rows.append(dict(item_id=h(pid, c.get("comment_id") or ct[:60]), source_type="评论区", platform=PF_NAME.get(pf, pf), platform_key=pf,
                            brand_hint="", ship_hint="", title="", text=ct[:2000], author=str(c.get("author") or ""), date=str(c.get("time") or "")[:10] if not str(c.get("time") or "").isdigit() else M.ts2d(c.get("time")),
                            url=p.get("url") or "", rating=None, likes=num(c.get("likes")), comments=num(c.get("replies")), shares=0, collects=0, views=0,
                            product="", query=m.get("query", ""), theme=m.get("theme", ""), parent_id=h(pid), parent_text=(title + " " + text)[:600], collected_at=m.get("collected_at", "")))
    return rows

def load_ext():
    """新增平台（公众号/快手/马蜂窝/美团/点评/去哪儿/同程/途牛）规范化文件：sentinel/data/ext_items.csv（若有）。"""
    p = os.path.join(DATA, "ext_items.csv")
    if not os.path.exists(p): return []
    df = pd.read_csv(p)
    for c in df.columns:
        if c != "rating":
            df[c] = df[c].where(df[c].notna(), "")
    return df.to_dict("records")

# ---------------- 主流程 ----------------
MON = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
def norm_date(d, coll):
    d = str(d or "").strip()
    m = re.match(r"^[A-Z][a-z]{2} ([A-Z][a-z]{2}) (\d{1,2})", d)
    if m and m.group(1) in MON:
        cy = pd.to_datetime(str(coll)[:10], errors="coerce"); y = cy.year if cy == cy else 2026
        x = pd.Timestamp(year=y, month=MON[m.group(1)], day=int(m.group(2)))
        if cy == cy and x > cy + pd.Timedelta(days=1): x = x.replace(year=y - 1)
        return x.strftime("%Y-%m-%d")
    m = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})", d)
    if m: return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return d[:10]

def build(asof):
    rows = load_ota() + load_social() + load_ext()
    if not rows:   # 新部署、尚无任何数据：输出空表（列齐全），下游照常运行
        print("WARN 没有任何条目数据", file=sys.stderr)
        return pd.DataFrame(columns=ITEM_COLS), pd.DataFrame(columns=EVENT_COLS)
    df = pd.DataFrame(rows)
    df["date"] = [norm_date(d, c) for d, c in zip(df["date"], df["collected_at"])]
    # 同一条内容多次被不同查询采到：保留互动最高/最近的一次观测，记录首次与末次采集时间
    df["engagement"] = df[["likes", "comments", "shares", "collects"]].fillna(0).sum(axis=1)
    df["collected_at"] = df["collected_at"].fillna("").astype(str)
    obs = df.groupby("item_id").agg(first_seen=("collected_at", "min"), last_seen=("collected_at", "max"), n_obs=("collected_at", "nunique"),
                                    eng_min=("engagement", "min"), eng_max=("engagement", "max"), queries=("query", lambda s: "|".join(sorted(set(str(x) for x in s if x==x and str(x) not in ("", "nan", "None"))))[:300]))
    df = df.sort_values("collected_at").drop_duplicates("item_id", keep="last").set_index("item_id").join(obs).reset_index()
    df["parent_text"] = df.get("parent_text", "").fillna("") if "parent_text" in df else ""
    out = []
    for x in df.to_dict("records"):
        full = f"{x.get('title') or ''} {x.get('text') or ''}"
        if not full.strip(): continue   # 无正文（仅图片/视频/空评论）不入分析
        brands, ships, implicit = detect_brands(full)
        if implicit and SEA_RX.search(str(x.get("parent_text") or "")): brands = brands - {"世纪"}; implicit = False   # 评论所属帖子为海上邮轮语境
        match = "直接提及" if brands else ""
        if implicit: match = "未点名关联"
        hint = str(x.get("brand_hint") or "").strip()
        if hint in ("nan", "None"): hint = ""
        _sh = [s for s in str(x.get("ship_hint") or "").split("|") if s and s != "nan"]
        if hint and hint != "世纪" and _sh:
            _bs = {ota_brand(hint, s_) for s_ in _sh} - {""}   # 多个船名同属一个品牌时同样以船为准（如 总统二号|皇家盛世 → 楚天）
            if len(_bs) == 1: hint = _bs.pop()
        if hint:   # 交易平台商品的品牌来自商品映射；社媒内容带 brand_hint 的是官方账号发布（TikHub 官方号采集）或检索词关联
            brands = {hint} | (brands if x["source_type"] != "商品评价" else set())
            match = "交易平台商品" if x["source_type"] == "商品评价" else ("官方账号" if str(x.get("account_type") or "") == "官方" else "检索词关联")
        if x.get("ship_hint"):
            ships = sorted(set(ships) | {s for s in str(x["ship_hint"]).split("|") if s and s != "nan"})
        if not brands and x["source_type"] == "评论区" and x.get("parent_text"):
            pb, _, pimp = detect_brands(x["parent_text"])
            if pb and (CTX.search(full) or (topics(full) and sentiment(full) == "负面")): brands = pb; match = "帖子语境关联"
        brands = {str(b) for b in brands if b == b and str(b) not in ("", "nan", "None")}
        ships = [str(s) for s in ships if s == s and str(s) not in ("", "nan", "None")]
        x["brands"] = "|".join(sorted(brands)); x["ships"] = "|".join(ships); x["match_type"] = match or "行业/未关联"
        x["primary_brand"] = ("世纪" if "世纪" in brands else (sorted(brands)[0] if len(brands) == 1 else ("多品牌" if brands else "")))
        x["route"] = detect_route(full + " " + str(x.get("product") or ""))
        r_senti, x["rating_star"], x["rating_scale"] = rating_fields(x)
        x["sentiment"] = sentiment(full, r_senti)
        c = classify(full, x["sentiment"], x["source_type"], r_senti) or {}
        sig = [s for s in risk_signals(full) if s in str(c.get("subtypes", "")).split("|")]
        x["risk_signal"] = "|".join(sig)
        x["needs_review"] = 1 if sig and x["sentiment"] != "负面" else 0   # 非负面表述里的伤害/食安/维权陈述：进入人工复核
        if not c and x["source_type"] == "商品评价" and x["sentiment"] == "负面" and brands:   # 低分/负面评价至少归入“综合体验差”，不漏报
            c = dict(category="产品体验", subtype="综合体验差", categories="产品体验", subtypes="综合体验差", problem_type=TAX["categories"]["产品体验"]["problem_type"],
                     dept=TAX["categories"]["产品体验"]["subtypes"]["综合体验差"]["dept"], depts=TAX["categories"]["产品体验"]["subtypes"]["综合体验差"]["dept"])
        for k in ("category", "subtype", "categories", "subtypes", "problem_type", "dept", "depts"): x[k] = c.get(k, "")
        if not x["problem_type"] and BRAND_EVT.search(full): x["problem_type"] = "品牌"
        x["topics"] = topics(full)
        pre = str(x.get("account_type") or "")   # 采集端已识别的账号类型（如 TikHub 官方号、认证媒体）优先
        x["account_type"] = pre if pre in ("官方", "媒体", "达人", "普通用户") else (account_type(x.get("author"), x["engagement"], full) if x["source_type"] != "商品评价" else "已购用户")
        x["brand_event"] = 1 if BRAND_EVT.search(full) else 0
        x["promo"] = 1 if PROMO.search(full) else 0
        vh, vn = verify_hint(full, x["source_type"]); x["ai_verification"] = vh if (x["category"] or vn.startswith("F")) else ""; x["verification_note"] = vn
        x["needs_factcheck"] = 1 if vn.startswith("F") else 0
        out.append(x)
    items = pd.DataFrame(out)
    items = item_risk(items)
    items, events = merge_events(items, asof)
    items = info_status(items, asof)
    return items, events

def _lvl(a, b): return min(a, b)  # 1 最高
HARD_RX = re.compile("|".join(TAX["categories"]["重大风险"]["subtypes"][k]["kw"] for k in ("游轮安全", "食品安全", "群体性投诉")))
def item_risk(items):
    P = RISK["platform_thresholds"]; C = RISK["comment_thresholds"]; HT = RISK["hard_triggers"]
    media_rx = re.compile(HT["media_exposure_kw"])
    lv, why = [], []
    for x in items.to_dict("records"):
        reasons = []; level = 0
        if x["sentiment"] == "负面" or x["category"]:
            if not x["brands"] or not x["category"]:
                lv.append(0); why.append(""); continue
            level = 3; reasons.append("负面内容" if x["sentiment"] == "负面" else ("风险信号·非负面表述（需人工复核）" if x["category"] == "重大风险" else "混合评价·含负面点"))
            subs = set(str(x["subtypes"]).split("|"))
            question = bool(re.search(r"[?？吗]", str(x["text"])[-6:])) and len(str(x["text"])) < 60
            hard = subs & set(HT["subtypes"])
            cooc = x["source_type"] == "商品评价" or any(BRAND_RX[b].search(sn) and HARD_RX.search(sn) for sn in re.split(r"[。！？!?\n]", f"{x['title']}。{x['text']}") for b in str(x["brands"]).split("|") if b in BRAND_RX)
            body = f"{x['title']}。{x['text']}"
            if not cooc and x["match_type"] in ("直接提及", "未点名关联") and len(body) < 400: cooc = True
            news = bool(re.search(r"座谈会|会议|培训|演练|检查|表彰|通报会|发布会|_央广网|新华社|海事局组织", body)) and not re.search(r"我|我们|本人|家人|父母|孩子", body)
            hyp = all(re.search(r"万一|如果|假如|好像|似的|一样|担心|会不会|要是", sn) for sn in re.split(r"[。！？!?\n；;，,]", body) if HARD_RX.search(sn)) if hard else False
            if hard and not question and cooc and not news and not hyp and x["sentiment"] == "负面": level = 1
            if news and x["source_type"] == "内容": level = 3; reasons.append("新闻/会议通稿语境，降为日常监控"); reasons.append("重大风险硬触发:" + "/".join(subs & set(HT["subtypes"])))
            elif (x["sentiment"] == "负面" or x["category"] == "重大风险") and subs & (set(HT["l2_subtypes"]) | set(HT["subtypes"])): level = _lvl(level, 2); reasons.append("敏感类型:" + "/".join(subs & (set(HT["l2_subtypes"]) | set(HT["subtypes"]))) + ("（需人工研判）" if hard else ""))
            if media_rx.search(f"{x['title']} {x['text']}") and "维权曝光" in subs: level = 1; reasons.append("媒体曝光")
            if x["sentiment"] != "负面": pass
            elif x["source_type"] == "评论区":
                if x["likes"] >= C["l1_likes"]: level = 1; reasons.append(f"评论点赞{int(x['likes'])}")
                elif x["likes"] >= C["l2_likes"]: level = _lvl(level, 2); reasons.append(f"评论点赞{int(x['likes'])}")
            else:
                t = P.get(x["platform_key"], {})
                eng = x["engagement"]; views = x["views"] or 0
                if x["platform_key"] == "ota":
                    if x["likes"] >= t.get("l1_useful", 1e18): level = 1; reasons.append("评价有用数高")
                    elif x["likes"] >= t.get("l2_useful", 1e18): level = _lvl(level, 2); reasons.append(f"评价有用数{int(x['likes'])}")
                else:
                    if eng >= t.get("l1_engagement", 1e18) or views >= t.get("l1_views", 1e18) or x["shares"] >= t.get("l1_shares", 1e18) or x["comments"] >= t.get("l1_comments", 1e18):
                        level = 1; reasons.append(f"传播量达一级阈值(互动{int(eng)}/播放{int(views)})")
                    elif eng >= t.get("l2_engagement", 1e18) or views >= t.get("l2_views", 1e18) or x["shares"] >= t.get("l2_shares", 1e18) or x["comments"] >= t.get("l2_comments", 1e18):
                        level = _lvl(level, 2); reasons.append(f"传播量达二级阈值(互动{int(eng)}/播放{int(views)})")
            if x["account_type"] in RISK["influence"]["bump_types"] and level > 1 and x["subtype"] != "综合体验差": level -= 1; reasons.append(f"{x['account_type']}账号加权")
        lv.append(level); why.append("；".join(reasons))
    items["risk_item"] = lv; items["risk_reasons_item"] = why
    return items

def _grams(t):
    t = re.sub(r"\s+", "", t or "")[:300]; return {t[i:i+3] for i in range(max(0, len(t) - 2))}

def _max_window(ds, days):
    """已排序日期列表中，任意连续 days 个自然日窗口内的最大条数及窗口起止。"""
    best, j = (0, None, None), 0
    for i in range(len(ds)):
        while ds[i] - ds[j] >= pd.Timedelta(days=days): j += 1
        if i - j + 1 > best[0]: best = (i - j + 1, ds[j], ds[i])
    return best

def _max_platforms(ind, days):
    """任意连续 days 个自然日内出现的不同平台数（美团/大众点评双端展示同一条评价已在上游标为重复，不重复计平台）。"""
    best = (0, None, None)
    for d0 in ind.d.unique():
        w = ind[(ind.d >= d0) & (ind.d < d0 + pd.Timedelta(days=days))]
        k = w.platform.nunique()
        if k > best[0]: best = (k, pd.Timestamp(d0), w.d.max())
    return best

def merge_events(items, asof):
    """事件归并：同品牌 + 同主子类 + 同船（无船则按品牌）+ 时间相邻（间隔≤cluster_days）；近似文本标记重复。"""
    W = RISK["windows"]["cluster_days"]; CR = RISK["cluster_rules"]; GR = RISK["growth_rules"]
    items["event_id"] = ""; items["dup_of"] = ""
    key = items.text.fillna("").str.replace(r"\s+", "", regex=True).str[:80]
    exact = items[(key.str.len() >= 20)].assign(k=key).sort_values("date").duplicated("k", keep="first")
    items.loc[exact[exact].index, "dup_of"] = "exact"
    # 平台给出的跨端关联ID（如美团/点评同一条评价双端展示）：只保留首条为独立来源，其余标重复
    if "native_link_id" in items:
        nl = items.native_link_id.fillna("").astype(str)
        dupl = items[(nl != "") & (nl != "nan")].sort_values("date")
        firsts = dupl.drop_duplicates("native_link_id").set_index("native_link_id").item_id
        for idx, r in dupl[dupl.duplicated("native_link_id", keep="first")].iterrows():
            if not items.at[idx, "dup_of"]: items.at[idx, "dup_of"] = firsts[r.native_link_id]
    neg = items[(items.risk_item > 0) & (items.category != "") & (items.dup_of != "exact")].copy()
    neg["d"] = pd.to_datetime(neg["date"], errors="coerce")
    # 近似重复（跨平台转载/同一用户多处发布）
    sig = {}
    for iid, t in zip(neg.item_id, neg.text):
        g = _grams(t)
        if len(g) < 15: continue
        for j, gg in sig.items():
            if len(g & gg) / max(1, len(g | gg)) >= 0.6: items.loc[items.item_id == iid, "dup_of"] = j; break
        else: sig[iid] = g
    # 重复内容仍归入事件档案，但不计入升级条数（2026-12-15）
    neg["dup_of"] = neg.item_id.map(dict(zip(items.item_id, items.dup_of))).fillna("")
    pdays = max(1, int(round(CR["l1_platform_hours"] / 24)))   # 多数来源只有发布日期，按“N个自然日”计，不声称精确到小时
    events = []
    for (brand, sub), g in neg.groupby([neg.primary_brand.replace("", "未关联"), "subtype"]):
        g = g.sort_values("d")
        ship_key = g.ships.fillna("").map(lambda s: s.split("|")[0] if s else "")
        for sk, gg in g.groupby(ship_key):
            cur = []; last = None
            def flush(cur):
                if not cur: return
                e = pd.DataFrame(cur); eid = "E" + h(brand, sub, sk, e.item_id.iloc[0])[:10]
                items.loc[items.item_id.isin(e.item_id), "event_id"] = eid
                ds = e.d.dropna(); first, lastd = (ds.min(), ds.max()) if len(ds) else (pd.NaT, pd.NaT)
                plats = sorted(set(e.platform)); n = len(e); n_neg = int((e.sentiment == "负面").sum())
                level = int(e.risk_item.min()); reasons = [r for r in e.risk_reasons_item if r][:3]
                # 升级只看“独立的负面”（排除重复/转载），并按真实滚动窗口统计：事件档案可以跨很多天，但“7天内N条”必须落在同一个7天里
                ind = e[(e.dup_of.fillna("") == "") & (e.sentiment == "负面") & e.d.notna()].sort_values("d")
                n_ind = len(ind)
                cnt, w0, w1 = _max_window(list(ind.d), W)
                if cnt >= CR["l1_count"]: level = 1; reasons.append(f"任意{W}天内同类独立负面最多{cnt}条（{w0:%m-%d}～{w1:%m-%d}）")
                elif cnt >= CR["l2_count"]: level = min(level, 2); reasons.append(f"任意{W}天内同类独立负面最多{cnt}条（{w0:%m-%d}～{w1:%m-%d}）")
                if len(ind):
                    npf, p0, p1 = _max_platforms(ind, pdays)
                    if npf >= CR["l1_platforms"]: level = 1; reasons.append(f"{pdays}个自然日内（{p0:%m-%d}～{p1:%m-%d}，按发布日期）{npf}个平台出现")
                    ds = ind.d; lastn = ds.max()
                    day_new = int((ds == lastn).sum()); base = ((ds < lastn) & (ds >= lastn - pd.Timedelta(days=7))).sum() / 7
                    if day_new >= GR["l1_min"] and day_new >= GR["l1_ratio"] * max(base, 0.1): level = 1; reasons.append(f"单日新增{day_new}条，为前7日日均{base:.1f}的{day_new/max(base,0.1):.0f}倍")
                    elif day_new >= GR["l2_min"] and day_new >= GR["l2_ratio"] * max(base, 0.1): level = min(level, 2); reasons.append(f"单日新增{day_new}条，增速超阈值")
                top = e.sort_values(["risk_item", "engagement"], ascending=[True, False]).iloc[0]
                events.append(dict(event_id=eid, brand=brand, category=top.category, subtype=sub, ship=sk, platforms="|".join(plats), n_items=n, n_negative=n_neg, n_independent=n_ind, max_in_window=cnt,
                    first_date=str(first.date()) if first == first else "", last_date=str(lastd.date()) if lastd == lastd else "",
                    total_engagement=float(e.engagement.sum()), risk_level=level, risk_reasons="；".join(dict.fromkeys(reasons)),
                    dept=top.dept, problem_type=top.problem_type, route=top.route, rep_item_id=top.item_id, rep_url=top.url, rep_platform=top.platform,
                    rep_text=(str(top.title) + " " + str(top.text)).strip()[:300], rep_date=top.date, item_ids="|".join(e.item_id)))
            for r in gg.to_dict("records"):
                if last is not None and r["d"] == r["d"] and last == last and (r["d"] - last).days > W: flush(cur); cur = []
                cur.append(r); last = r["d"] if r["d"] == r["d"] else last
            flush(cur)
    ev = pd.DataFrame(events)
    lvmap = dict(zip(ev.event_id, ev.risk_level)) if len(ev) else {}
    items["risk_level"] = [min(int(r), int(lvmap.get(e, r) or r)) if r else 0 for r, e in zip(items.risk_item, items.event_id)]
    return items, ev

def info_status(items, asof):
    """信息状态：新发现（本期首次发现）/持续传播（多次观测且互动增长≥20%或跨查询扩散）/重复内容（近似重复）/已处理（关联工单已归档）/历史收录。"""
    asof_d = pd.Timestamp(asof); win = asof_d - pd.Timedelta(days=7)
    closed = set()
    if os.path.exists(DB):
        try:
            con = sqlite3.connect(DB)
            if con.execute("select name from sqlite_master where name='cases'").fetchone():
                closed = {r[0] for r in con.execute("select event_id from cases where progress='已归档'")}   # 归档原因由 workflow.py archive 强制填写
            con.close()
        except Exception as e: print("WARN info_status 读取工单失败，本次“已处理”状态可能缺失:", e, file=sys.stderr)
    st = []
    for x in items.to_dict("records"):
        d = pd.to_datetime(x["date"], errors="coerce"); fs = pd.to_datetime(str(x.get("first_seen") or "")[:10], errors="coerce")
        if x.get("event_id") and x["event_id"] in closed: st.append("已处理")
        elif x.get("dup_of"): st.append("重复内容")
        elif (x.get("n_obs") or 1) > 1 and (x.get("eng_max") or 0) >= 1.2 * max(1, x.get("eng_min") or 0): st.append("持续传播")
        elif (d == d and d >= win) or (fs == fs and fs >= win and (d != d or d >= asof_d - pd.Timedelta(days=30))): st.append("新发现")
        else: st.append("历史收录")
    items["info_status"] = st
    return items

ITEM_COLS = ["item_id", "source_type", "platform", "platform_key", "primary_brand", "brands", "match_type", "ships", "route", "product", "voyage", "date", "title", "text", "author",
             "account_type", "url", "rating", "likes", "comments", "shares", "collects", "views", "engagement", "sentiment", "category", "subtype", "categories", "subtypes",
             "problem_type", "dept", "depts", "topics", "brand_event", "promo", "needs_factcheck", "ai_verification", "verification_note", "risk_item", "risk_level",
             "risk_reasons_item", "event_id", "dup_of", "info_status", "query", "theme", "parent_id", "first_seen", "last_seen", "n_obs", "collected_at",
             # 2026-12-15 新增：风险信号/复核、评分口径、OTA 原生字段
             "risk_signal", "needs_review", "rating_star", "rating_scale", "rating_raw", "mapping_status", "review_id", "object_id", "reply_text",
             "append_text", "updated_at", "source_channel", "native_link_id", "shop_id", "shop_name", "self_operated"]

EVENT_COLS = ["event_id", "brand", "category", "subtype", "ship", "platforms", "n_items", "n_negative", "n_independent", "max_in_window", "first_date",
              "last_date", "total_engagement", "risk_level", "risk_reasons", "dept", "problem_type", "route", "rep_item_id", "rep_url", "rep_platform",
              "rep_text", "rep_date", "item_ids"]

def save(items, events, watch=None):
    cols = ITEM_COLS
    items = items.copy()
    for c in cols:   # 表结构固定：本期没有 OTA 评价时 voyage 等列也要在（看板 build_dashboard.py 按列名读取，2026-12-16 缺列导致看板失败）
        if c not in items: items[c] = ""
    items = items[cols]
    con = sqlite3.connect(DB)
    items.to_sql("items", con, if_exists="replace", index=False)
    events.to_sql("events", con, if_exists="replace", index=False)
    if watch is not None: W_.save(con, watch)
    con.execute("create index if not exists ix_items_brand on items(primary_brand, date)")
    con.commit(); con.close()
    items.to_csv(os.path.join(DATA, "items_classified.csv"), index=False, encoding="utf-8-sig")
    events.to_csv(os.path.join(DATA, "events.csv"), index=False, encoding="utf-8-sig")

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["run"]); ap.add_argument("--asof", default=dt.date.today().isoformat()); a = ap.parse_args()
    items, events = build(a.asof)
    watch = W_.run(items, RISK.get("case_watch") or [], neutralize)   # 个案专项盯防：独立任务，输出命中依据与负责人
    save(items, events, watch)
    print("case_watch hits", len(watch))
    print("items", len(items), "events", len(events))
    print(items.groupby(["primary_brand", "sentiment"]).size().unstack(fill_value=0))
    print(items[items.category != ""].groupby(["category"]).size())
    print(events.risk_level.value_counts() if len(events) else "no events")
