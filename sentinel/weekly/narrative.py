"""周报的分析文字。分四步调用模型，每步输出都要过校验；不合格的部分丢弃，由 build.py 用数据写的兜底文字代替。

1. 复核：世纪本周需要看的条目逐条判断（确有不满 / 咨询 / 误判 / 正面 / 中性），给出五大类、子话题、内容意图和一句话问题概括。
   对应定稿周报的“人工复核”列；报告里写作“复核”。
2. 核心发现：风险 TOP3、机会 TOP3、判断、风险事项（时间线只挑原帖编号，日期/平台/船/原文/互动由程序从数据填）、行业外溢提示。
3. 竞品：逐家竞品的高频吐槽、亮点与营销动作、与世纪对比、表 4 的“本周要点”，以及对标结论。
4. 总结与洞察：一句话结论、读数、各表说明、世纪营销动作、分项评分、出游类型、评论区。
2026-12-16 业主要求：周报不写建议、选题、行动计划和责任部门，判断与规划交给业务部门。

校验规则：数字必须能在事实或所引原帖里找到；「」里的原话必须逐字出现在对应原帖中；编号必须存在；
责任部门只能从 DEPTS 里选；字数超限、出现技术用语或空话的丢弃。
"""
from __future__ import annotations

import json
from collections import Counter
import re
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import brief_writer as BW  # noqa: E402

from data import CATS, THEMES, norm  # noqa: E402

DEPTS = ["品牌部", "市场部", "产品部", "销售部", "客服中心", "船上服务部", "岸上运营部", "法务部", "人力资源部", "工程部", "财务部", "国际业务部", "董事会办公室"]
VERDICTS = {"不满", "咨询", "正面", "中性", "误判"}
INTENTS = {"攻略/选购", "种草/体验分享", "咨询提问", "吐槽/不满", "官方发布", "其他"}
TECH = re.compile(r"字段|JSON|json|编号|id\b|样本量不足|模型|DeepSeek|系统判定为|(?<![A-Za-z0-9])[iprcsbhkvo]\d{1,3}(?![0-9])")
EMPTY = re.compile(r"持续关注|加强监测|密切关注|保持关注")
ADVICE = BW.ADVICE        # 2026-12-16：简报与周报都不写建议（含变相建议），口径统一放在 brief_writer
LOWN = re.compile(r"高频|普遍|集中爆发|大量")
QUOTE = re.compile(r"「([^」]{2,})」")
QUOTE2 = re.compile(r"[“\"]([^”\"]{2,})[”\"]")
STYLE = ("你是冠达世纪游轮品牌部的资深舆情分析师，写的是给品牌、市场、产品、船上服务、岸上运营、客服、销售等部门看的内部周报。"
         "文风：正式、克制、具体；先结论后依据；用数字和原话说话；不渲染情绪；不写“持续关注”“加强监测”这类空话；"
         "不提字段、JSON、编号、模型等技术用语；只根据给定事实和原帖写，原帖里没有的事实不写。"
         "只做事实呈现与研判，不写任何建议、整改措施、行动计划或责任部门——判断和规划由业务部门自己做；也不用“可对照、可借鉴、值得关注、可沉淀”这类变相建议。"
         "区分官方账号发布与消费者、达人的内容，不把官方自发内容当作市场声量或用户口碑。"
         "样本少于 3 条时不用“高频、普遍、大量”等词，单条写“个别反馈”“单条提及”；同一条轻微反馈全文不要反复提。"
         "结论限定在可见数据和监测窗口内（如“本周样本中”“采集范围内未见”），不作全网判断；事实与推断分开写。"
         "“未扩散”“已平息”只能限定在已采集的平台和监测窗口内写（如“在本周携程样本中未见后续”）；商家已回复不等于问题已解决，不写“已平息”。"
         "不推断企业内部原因（采购、菜单执行、地接管理、客服流程等），只写消费者把不满指向哪个环节。"
         "引用原话按完整分句截取，不在半句处截断。不要逐行复述表格里的数字，说明只写结构、变化、异常及其原因。"
         "“数据说明”里社交媒体“本周已采集”为 false 时，不写任何社交媒体内容、互动或营销动作的结论（既不说“无动作”也不说“为0”），只写“社交媒体本周未采集”。"
         "只引用给出的数字，不要自己计算差值、比例、倍数或变化幅度；"
         "“数据说明”里社交媒体某周不完整（false）时，不得据该周社交媒体条目或互动的多少判断涨跌、回落或差距，只描述内容本身；携程点评可以正常比较。")


def clip_sentence(t, n):
    t = re.sub(r"\s+", " ", str(t or "")).strip()
    if len(t) <= n:
        return t
    cut = max(t.rfind(ch, 0, n) for ch in "。！？；!?;，,")
    return (t[:cut] if cut >= n * 0.4 else t[:n]) + "…"


def chat(system, payload, max_tokens=6000, timeout=180):
    return BW.chat_json(system, json.dumps(payload, ensure_ascii=False, default=str), timeout=timeout, max_tokens=max_tokens)


def quotes_ok(s: str, texts: list[str], curly: bool = False) -> bool:
    pool = [norm(t) for t in texts]
    found = QUOTE.findall(str(s)) + ([q for q in QUOTE2.findall(str(s)) if len(norm(q)) >= 6] if curly else [])
    for q in found:
        for part in re.split(r"……|…|\.\.\.", q):
            p = norm(part)
            if len(p) >= 2 and not any(p in t for t in pool):
                return False
    return True


SECTIONS = {f"{a}.{b}" for a in range(1, 7) for b in range(1, 7)} | {str(n) for n in range(1, 7)}   # 报告章节号（如“3.1 远航餐饮”）


DIR = re.compile(r"低于|高于|不及")


def direction_ok(s: str) -> bool:
    """“A（4.56）低于B（4.40）”这类比较的方向必须对（Gemini 两轮复审：模型两次把分项评分高低写反）。只核对带小数的评分。"""
    for clause in re.split(r"[。；;！？\n]", str(s)):
        for m in DIR.finditer(clause):
            left = re.findall(r"\d+\.\d+", clause[max(0, m.start() - 30):m.start()])
            if not left:
                continue
            seg = re.split(r"[，,]", clause[m.end():m.end() + 60])[0]      # 只看到下一个逗号（“餐饮4.64高于4.20，住宿4.67…”是两组比较）
            n2 = DIR.search(seg)
            seg = seg[:n2.start()] if n2 else seg
            right = [float(x) for x in re.findall(r"\d+\.\d+", seg)]
            a = float(left[-1])
            if right and ((m.group(0) != "高于" and any(r <= a for r in right)) or (m.group(0) == "高于" and any(r >= a for r in right))):
                return False
    return True


def ok_text(s, cap, pool, texts=(), allow_empty=False) -> str:
    pool = pool | SECTIONS
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    if not s:
        return ""
    if len(s) > cap and cap >= 100:        # 长段落超长：截到上限内最后一个句号，仍有一半以上内容才保留
        cut = max(s.rfind("。", 0, cap), s.rfind("；", 0, cap))
        if cut >= cap * 0.5:
            s = s[:cut].rstrip("；") + "。"
    bare = QUOTE2.sub("", QUOTE.sub("", s))       # 引号里的消费者原话不算
    why = ("超长" if len(s) > cap else "技术用语" if TECH.search(s) else "空话" if EMPTY.search(s) else "建议类表述" if ADVICE.search(bare) else
           "数字不在数据里" if not BW.nums_ok(s, pool) else "原话对不上" if not quotes_ok(s, list(texts)) else "比较方向写反" if not direction_ok(s) else "")
    if why:
        print(f"[周报写作] 丢弃（{why}）：{s[:60]}", file=sys.stderr)
        return ""
    return s


def depts_ok(s: str) -> str:
    s = str(s or "").strip()
    used = [d for d in DEPTS if d in s]
    rest = re.sub("|".join(map(re.escape, DEPTS)), "", s)
    return s if used and not re.search(r"[一-龥]{2,}部|中心", rest) else ""


# ---------------------------------------------------------------- 1. 复核
REVIEW_SYS = STYLE + """
现在做“复核”：对每条与世纪游轮相关的条目逐条判断，输出 {"items":[{"id":"i1","判定":"…","大类":"…","子话题":"…","意图":"…","概括":"…"}]}，每个输入条目都要有一行。
判定只能是：不满（文字明确写出对世纪的产品或服务的不满、抱怨或待改进，含高分评价里的“美中不足”）、咨询（提问求助，没有不满）、误判（被标了负面或问题类别，但其实不是对世纪的不满，例如攻略、反问式标题、吐槽别家、与世纪无关）、正面、中性。
大类只在判定为不满时填，只能是：行程履约、产品体验、服务投诉、交易纠纷、重大风险。
子话题只在不满时填，只能从给定列表选一个，都不合适写“其他”。
意图只对 type 为“内容”或“评论区”的条目填，只能是：攻略/选购、种草/体验分享、咨询提问、吐槽/不满、官方发布、其他。
概括：不满写具体问题，写清对象和问题（不超过 30 字，如“肉类海鲜不新鲜，似冷冻很久”“携程送站信息漏列宜昌北站”），只写原文里有的内容，咨询写问的是什么，其余可为空。"""


def review(items: list[dict], batch=40) -> dict:
    out = {}
    for i in range(0, len(items), batch):
        chunk = [{k: x[k] for k in ("id", "platform", "type", "date", "ship", "rating", "sentiment", "category", "account", "text")} for x in items[i:i + batch]]
        j = chat(REVIEW_SYS, {"子话题列表": list(THEMES), "items": chunk}, max_tokens=4000)
        for r in (j or {}).get("items") or []:
            rid = str(r.get("id") or "")
            if rid not in {x["id"] for x in chunk}:
                continue
            v = str(r.get("判定") or "")
            if v not in VERDICTS:
                continue
            cat = str(r.get("大类") or "") if v == "不满" else ""
            sub = str(r.get("子话题") or "") if v == "不满" else ""
            out[rid] = dict(判定=v, 大类=cat if cat in CATS else ("产品体验" if v == "不满" else ""),
                            子话题=sub if sub in THEMES or sub == "其他" else ("其他" if v == "不满" else ""),
                            意图=str(r.get("意图") or "") if str(r.get("意图") or "") in INTENTS else "",
                            概括=re.sub(r"\s+", "", str(r.get("概括") or ""))[:34])
    return out


STAFF_SYS = STYLE + """
从每条点评或评论里找出被消费者点名表扬的员工。输出 {"items":[{"id":"p1","员工":[{"姓名":"余潇","岗位":"管家"}]}]}，没有点名的条目不用输出。
姓名必须在原文里逐字出现（只写原文出现的称呼，如“余潇”“小李”）；岗位按原文（管家、领班、服务员、导游、经理、演艺等），原文没写岗位就写空字符串。
只输出明确在表扬工作人员的姓名；节目或游戏里的角色名（如“王昭君”“NPC 某某”）、景点名、船名都不是员工。"""


def staff(items: list[dict]) -> list[dict]:
    """员工点名表扬：返回 [{姓名, 岗位, ids}]，姓名逐字校验。"""
    if not items:
        return []
    j = chat(STAFF_SYS, {"items": [{k: x[k] for k in ("id", "platform", "ship", "rating", "text")} for x in items]}, max_tokens=2000)
    by = {x["id"]: x for x in items}
    out = {}
    for r in (j or {}).get("items") or []:
        x = by.get(str(r.get("id") or ""))
        if not x:
            continue
        for e in r.get("员工") or []:
            name = re.sub(r"\s+", "", str(e.get("姓名") or ""))
            if 1 < len(name) <= 5 and name in norm(x["text"]) and not re.search(r"服务|工作|人员|大家|所有|他们|我们", name):
                o = out.setdefault(name, {"姓名": name, "岗位": str(e.get("岗位") or "")[:6], "ids": []})
                o["ids"].append(x["id"])
    return sorted(out.values(), key=lambda o: -len(o["ids"]))


# ---------------------------------------------------------------- 2. 核心发现
CORE_SYS = STYLE + """
根据复核后的世纪“不满”条目（含其中社交媒体帖子下的评论）、正面亮点、各表数据、子话题的历史对照和上周事项，写本周核心发现与重点舆情事件详情。输出：
{"风险TOP3":[{"风险":"不超过28字的风险标题","ids":["i3","i7"],"原话":[{"id":"i3","text":"从该条原文逐字摘录，不超过60字"}]}],
 "机会TOP3":[{"机会":"不超过28字","ids":["p1"],"原话":[{"id":"p1","text":"逐字摘录"}]}],
 "判断":"不超过220字：本周风险在哪、亮点在哪、与上周相比是否反复出现",
 "事项":[{"标题":"不超过24字，如“远航、凯歌餐饮口碑分化”；只有一条反馈时用“××反馈”命名，不要用“风险”“事件”等拔高的词",
          "类别":"大类—子类；三级（一句话理由，如单条点评、未扩散）",
          "概述":"不超过180字：事件来龙去脉——何时、哪个平台、哪条船或哪个环节、消费者具体说了什么、涉及几条",
          "状态":"阶段性平息/未平息/基本平息/首次出现，加一句说明（不超过60字）",
          "时间线":[{"节点":"首发","id":"i3"},{"节点":"扩散","id":"i5"}],
          "评论区观点":"不超过150字：仅当所涉帖子下有评论时写，概括评论区的主要观点及其分布，可用「」逐字引用评论；没有评论写空字符串",
          "可能原因":"不超过160字：只有两条及以上反馈时写，写消费者把不满具体指向哪个环节或现象（如食材新鲜度、菜品重复、口味偏咸辣），并写明依据（用“10月24日远航4.2分点评”这样的说法指代，不写编号）；不推断内部原因；只有一条时写空字符串",
          "研判":"不超过220字：①历史对照（用“历史对照”里该子话题的年内与近4周数字说明是偶发还是反复）；②阶段（首发、扩散、峰值、回落）与走势；③影响面（哪些船、客群或产品环节）。只写可见数据能支持的判断"}],
 "行业外溢":[{"event_id":"…","提示":"不超过200字：竞品这件事说明了什么行业共性问题、世纪是否存在同类情形（只做判断，不写建议）"}]}
要求：
- 风险按影响排序，最多 3 项，只用“不满”条目（ids 用 i 编号），把同一体验问题合并为一项；实际有几类就写几项，不要凑。没有任何不满时给空列表。
- 亮点（输出键仍叫“机会TOP3”）最多 3 项，用正面亮点（p 编号），写消费者具体认可了什么（员工被点名、某项体验、某类客群的口碑），只描述事实，不写“可沉淀、可复用”之类；只用消费者和达人的声音（account 不是“官方”的条目）。
- 事项只能把“同一子话题”的反馈合并（复核给出的子话题相同），不同子话题不要拼成一个事项；评分在 4 分以上、只顺带提一句的零星反馈（如“唯一美中不足是隔音有点差”）不单列事项，留在重点评论里。
- 事项最多 4 项，与风险对应；时间线节点按日期先后，只能用该事项涉及的 i 编号，同一事项内每个编号只用一次（一条点评同时写了两类问题时可以分别出现在两个事项里），把该事项的相关条目都放进时间线；没有不满时给空列表。
- 原话的 text 必须逐字来自对应条目原文，可以截取，不要改写。
- 行业外溢只对给出的竞品二级事项写，没有就给空列表。"""


def core(dissat: list[dict], positives: list[dict], tables: dict, prev_issues: list, comp_l2: list[dict], history: dict | None = None) -> dict:
    j = chat(CORE_SYS, {"不满条目": dissat, "正面亮点": positives, "数据": tables, "历史对照": history or {}, "上周事项": prev_issues, "竞品二级事项": comp_l2}, max_tokens=7000)
    out = {"风险TOP3": [], "机会TOP3": [], "判断": "", "事项": [], "行业外溢": []}
    if not isinstance(j, dict):
        return out
    byid = {x["id"]: x for x in dissat + positives}
    pool = BW.num_pool(tables, dissat, positives, comp_l2, history or {})
    texts = [x["text"] for x in dissat + positives]

    def quotes(lst, prefix):
        q = []
        for o in lst or []:
            i, t = str(o.get("id") or ""), re.sub(r"\s+", " ", str(o.get("text") or "")).strip()
            if i in byid and i.startswith(prefix) and 4 <= len(t) <= 80 and quotes_ok(f"「{t}」", [byid[i]["text"]]):
                q.append(dict(id=i, text=t))
        return q[:2]

    for key, lab, prefix in (("风险TOP3", "风险", "i"), ("机会TOP3", "机会", "p")):
        for r in (j.get(key) or [])[:3]:
            ids = [i for i in (r.get("ids") or []) if i in byid and i.startswith(prefix)]
            title = ok_text(r.get(lab), 32, pool)
            q = quotes(r.get("原话"), prefix)
            if ids and title and q:
                out[key].append(dict(title=title, ids=list(dict.fromkeys(ids)), quotes=q))
    out["判断"] = ok_text(j.get("判断"), 260, pool, texts)
    for e in (j.get("事项") or [])[:4]:
        tl, used = [], set()          # 同一条点评可以同时属于两个事项（如一条同时写餐饮和岸上），但同一事项内不重复
        for n in e.get("时间线") or []:
            i = str(n.get("id") or "")
            if i in byid and i.startswith("i") and i not in used:
                used.add(i)
                tl.append(dict(node=str(n.get("节点") or "")[:4] or "—", id=i))
        ctexts = texts + [c["text"] for x in tl for c in byid[x["id"]].get("comments", [])]
        item = dict(title=ok_text(e.get("标题"), 28, pool), cat=ok_text(e.get("类别"), 60, pool), summary=ok_text(e.get("概述"), 220, pool, texts),
                    state=ok_text(e.get("状态"), 80, pool, texts), timeline=tl, comments_view=ok_text(e.get("评论区观点"), 180, pool | BW.num_pool(ctexts), ctexts),
                    root=ok_text(e.get("可能原因"), 200, pool, texts) if len(tl) >= 2 else "", judge=ok_text(e.get("研判"), 260, pool, texts))
        topics = Counter(byid[t["id"]].get("子话题") for t in tl if byid[t["id"]].get("子话题"))
        if len(topics) > 1:              # 只有同一子话题才合并（两轮评审一致意见；实跑曾把岸上、隔音、WiFi 拼成一个“事件”）
            main = topics.most_common(1)[0][0]       # 保留主话题的条目，以及正文明确写到主话题的条目（一条点评同时写了岸上和餐饮）
            pat = THEMES.get(main)
            kept = [t for t in tl if byid[t["id"]].get("子话题") == main or (pat and re.search(pat, byid[t["id"]]["text"]))]
            print(f"[周报写作] 事项跨{len(topics)}个子话题，只保留「{main}」{len(kept)}/{len(tl)}条：{item['title']}", file=sys.stderr)
            if len(kept) < len(tl):          # 去掉了条目：模型写的标题、概述、原因、研判可能提到被去掉的点评，改用数据拼写
                ships = list(dict.fromkeys(re.sub(r"^世纪|号$", "", str(byid[t["id"]].get("ship") or "").split("|")[0]) for t in kept))
                item.update(title=f"{'、'.join(s for s in ships if s)}{main}反馈", summary="", root="", judge="", comments_view="")
            tl = kept
            item["timeline"] = tl
            if not tl:
                continue
        if item["title"] and tl:
            its = sorted([byid[t["id"]] for t in tl], key=lambda x: x["date"])
            own = [x["text"] for x in its] + [c["text"] for x in its for c in x.get("comments", [])]
            for k in ("summary", "judge", "root"):       # 只能引用本事项自己的条目（实跑：概述引用了另一事项的点评）
                if item.get(k) and not quotes_ok(item[k], own, curly=True):
                    print(f"[周报写作] 改用数据拼写（{k}引用了本事项以外的原话）：{item['title']}", file=sys.stderr)
                    item[k] = ""
            if not item["summary"]:       # 模型的概述没过校验：用原帖拼一段（不丢掉整个事项）
                item["summary"] = "；".join(f"{int(x['date'][5:7])}月{int(x['date'][8:10])}日{x['platform']}"
                                           + (f"·{x['ship'].split('|')[0]}" if x.get("ship") else "")
                                           + (f"{x['rating']:g}分点评" if x.get("rating") is not None else "内容") + f"：「{clip_sentence(x['text'], 70)}」" for x in its[:3]) + "。"
            if not item["judge"]:
                subs = Counter(x.get("子话题") for x in its if x.get("子话题"))
                th = subs.most_common(1)[0][0] if subs else ""
                h = (history or {}).get(th) or {}
                item["judge"] = ((f"历史对照：「{th}」话题年内携程提及{h.get('年内提及', 0)}条，其中低分{h.get('年内低分', 0)}条；近4周提及{h.get('近4周提及', 0)}条。" if h else "")
                                 + f"本周样本中{len(its)}条，" + ("单条反馈，" if len(its) == 1 else "")
                                 + ("采集范围内未见社交媒体转述。" if not any(x["platform"] not in ("携程", "同程", "飞猪", "美团", "大众点评", "去哪儿") for x in its) else "涉及社交媒体内容。"))
            out["事项"].append(item)
    ids = {str(x.get("event_id")) for x in comp_l2}
    for x in j.get("行业外溢") or []:
        t = ok_text(x.get("提示"), 240, pool | BW.num_pool(comp_l2), [c.get("rep_text", "") for c in comp_l2])
        if str(x.get("event_id")) in ids and t:
            out["行业外溢"].append(dict(event_id=str(x.get("event_id")), text=t))
    return out


# ---------------------------------------------------------------- 3. 竞品
COMP_SYS = STYLE + """
写“竞品动态与品牌对标”。输入是各品牌本周携程等点评与内容平台原帖、以及品牌对标表的数字。输出：
{"对标结论":"不超过260字：世纪本周携程平均分与哪些竞品相比高低（按表中排名字段），本周点评少于5条的品牌不排名并改看年内数据；世纪的相对长项与短项（可用分项评分）",
 "竞品":[{"品牌":"长江行","高频吐槽":"不超过130字：本周主要吐槽，引用原话用「」逐字摘录","亮点与营销动作":"不超过130字，可引用原话","与世纪对比":"不超过100字，写与世纪的事实对照（同类反馈世纪本周有没有、分项评分谁高谁低），不写建议","本周要点":"不超过22字，用于对标表"}]}
要求：谁高谁低、谁最好只能按表中“排名”字段写，不要自己比较；“与世纪对比”只写世纪落后的分项或差值不小于0.3分的分项，以及双方吐槽是否同类，不要把六个分项逐一念一遍；“竞品”只写“重点竞品”列表里的品牌；吐槽条数少于 3 条时写“个别反馈”，不写“高频”；没有点评也没有内容的品牌写“本周无新增点评与内容”并其余留空；比较高低只能按表中数字；原话必须逐字来自该品牌的原帖。"""


def competitors(brand_rows: list[dict], material: list[dict], flags: dict | None = None, active: list | None = None, subs: list | None = None) -> dict:
    j = chat(COMP_SYS, {"数据说明": flags or {}, "重点竞品": active or [], "对标表": brand_rows, "分项评分": subs or [], "竞品原帖": material}, max_tokens=6000)
    out = {"对标结论": "", "竞品": {}}
    if not isinstance(j, dict):
        return out
    pool = BW.num_pool(brand_rows, subs or [])
    texts_all = [x["text"] for m in material for x in m["items"]]
    out["对标结论"] = ok_text(j.get("对标结论"), 300, pool, texts_all)
    by = {m["name"]: m for m in material} | {m["brand"]: m for m in material}
    for c in j.get("竞品") or []:
        m = by.get(str(c.get("品牌") or ""))
        if not m:
            continue
        p = pool | BW.num_pool(m["items"])
        tx = [x["text"] for x in m["items"]]
        row = {k: ok_text(c.get(k), cap, p, tx) for k, cap in (("高频吐槽", 190), ("亮点与营销动作", 190), ("与世纪对比", 150), ("本周要点", 30))}
        br = next((r for r in brand_rows if r.get("品牌") == m["name"]), {})
        okn = {str(br.get(k)) for k in ("携程点评", "内容条目", "低分点评", "条目") if br.get(k) is not None}
        for k, v in list(row.items()):     # “本周N条”必须与对标表一致（评审：写成“长江行本周5条”，表中是10条）
            if v and any(n not in okn for n in re.findall(r"本周(?:携程)?(?:共|有)?(\d+)条", v)):
                print(f"[周报写作] 丢弃（条数与对标表不符）：{v[:50]}", file=sys.stderr)
                row[k] = ""
        if any(row.values()):
            out["竞品"][m["brand"]] = row
    return out


# ---------------------------------------------------------------- 4. 总结与洞察
SUM_SYS = STYLE + """
写周报的总结与洞察部分。输入包括综合评分、各表数据、复核结果统计、核心发现、竞品对标结论、世纪官方与高互动内容、消费者提问。输出：
{"一句话结论":"不超过80字：只写口碑判断与本周主要问题（如“不满集中在远航、凯歌餐饮与远航岸上安排，另有凯歌失物寄送投诉”），不写综合评分和均分（程序会在前面补上数字）；评分或均分下降时不用“平稳、稳定”",
 "读数":"不超过200字：不要逐个平台复述表格里的条数和互动数；写结构特征（声量集中在哪、官方与非官方各占多少）、由哪几条具体内容带动、和上周比的变化；平台缺数据时写明",
 "平台说明":{"携程":"不超过22字","小红书":"…"},
 "五类说明":"不超过200字：系统归类与复核的差异、增量来自哪类、有无安全卫生类",
 "子话题说明":"不超过200字：行业内容平台最热的话题与世纪的对应",
 "子话题要点":{"餐饮":"不超过30字：概括用户在这个话题上说了什么（好评点与不满点），用自己的话概括，不加「」，不要复述条数"},
 "分船说明":"不超过200字：不要逐船复述条数和互动数；写讨论最集中的两三条船分别由什么具体内容驱动（被夸什么、被吐槽什么），不含官方发布",
 "分船要点":{"世纪远航号":"不超过40字：这条船本周口碑的具体内容（被夸什么、被吐槽什么），依据分船原话用自己的话概括，不加「」，不要复述条数和均分"},
 "意图说明":"不超过160字：内容与评论的意图结构说明了什么；评论条数为 0 时不分析评论，只写本周未采到评论",
 "世纪营销动作":"不超过220字：世纪官方本周的内容选题打法，与重点竞品本周的内容主题对照；不要逐个品牌报条数和互动数",
 "分项评分说明":"不超过200字：世纪携程分项评分哪项高、哪项低，并与本周具体点评内容挂钩；和竞品比高低只能按“分项对比”给出的结论写，不要自己比较数字，不要逐项复述表格",
 "出游类型说明":"不超过160字：各类客群的口碑差异，和本周具体好评、差评内容挂钩，不要照抄表格的占比和均分",
 "评论区说明":"不超过180字：世纪帖子评论区的主要关注点与情绪，可用「」逐字引用评论；评论区热门评论为空时写空字符串",
 "商家回复说明":"不超过120字：世纪回复率在各品牌中的位置（用排名和区间，不要逐个品牌报数）、本周低分与待改进点评有没有被回复（只陈述事实）",
 "热度说明":"不超过140字：热榜命中情况；抖音第三方热度、小红书搜索热度只写方向和幅度（如较上周回落约两成）以及世纪与行业词、竞品的相对位置，不要逐项复述表里的数字；没有热榜命中就写本周未命中"}
要求：子话题要点覆盖每个本周提及数大于 0 的子话题；分船要点覆盖每条有分船原话的船；不写任何建议、选题或行动计划。"""


SUM_TEXT = ("一句话结论", "读数", "五类说明", "子话题说明", "分船说明", "意图说明", "世纪营销动作", "分项评分说明", "出游类型说明", "评论区说明", "商家回复说明", "热度说明")


def empty_summary() -> dict:
    out = {k: "" for k in SUM_TEXT}
    out.update({"平台说明": {}, "子话题要点": {}, "分船要点": {}})
    return out


SCORE_RX = re.compile(r"综合评分[^0-9，。；]{0,6}(\d+(?:\.\d+)?)")


def score_ok(t: str, total_i, prev_i) -> bool:
    """文中出现的“综合评分 N”必须等于本周或上周的取整分（2026-12-16 实跑：把年内均分 4.77 写成了综合评分）。"""
    ok = {str(v) for v in (total_i, prev_i) if v is not None}
    return all(n in ok for n in SCORE_RX.findall(str(t)))


def summary(payload: dict, texts: list[str]) -> dict:
    j = chat(SUM_SYS, payload, max_tokens=7000)
    out = empty_summary()
    if not isinstance(j, dict):
        return out
    pool = BW.num_pool(payload)
    caps = {"一句话结论": 130, "读数": 300, "五类说明": 240, "子话题说明": 240, "分船说明": 240, "意图说明": 200, "世纪营销动作": 300,
            "分项评分说明": 240, "出游类型说明": 200, "评论区说明": 220, "商家回复说明": 180, "热度说明": 150}
    sc = payload.get("综合评分") or {}
    ti, pi = (sc.get("本周") or {}).get("total_i"), (sc.get("上周") or {}).get("total_i")
    for k in SUM_TEXT:
        out[k] = ok_text(j.get(k), caps[k], pool, texts)
        if out[k] and not score_ok(out[k], ti, pi):
            print(f"[周报写作] 丢弃（综合评分数字不符）：{out[k][:60]}", file=sys.stderr)
            out[k] = ""
    for k, cap in (("平台说明", 26), ("子话题要点", 50), ("分船要点", 50)):
        out[k] = {str(a): t for a, b in (j.get(k) or {}).items() if (t := ok_text(b, cap + 6, pool, texts))}
    return out


# ---------------------------------------------------------------- 5. 舆情内容分析（2026-12-17 业主：核心是看舆情表达了什么，图表只是辅助）
VOICE_SYS = STYLE + """
写“舆情内容分析”：本周与世纪游轮相关的消费者、达人与媒体内容到底表达了什么。材料 voices 是非官方内容（社交媒体帖子、评论区评论、携程/同程点评，who 为发布者类型），
official 是世纪官方账号发布及其下的用户评论。输出：
{"议题":[{"名称":"不超过12字，如“春节航次与价格”","倾向":"正面/负面/分化/中性","依据":["v1","v7"],
          "概述":"不超过240字：谁在说（消费者、达人、媒体，哪些平台）、说了什么、正面与负面各是什么、有无分歧；用自己的话概括，可用「」逐字引用原文短句",
          "研判":"不超过120字，不用「」引号（原话放在“原话”里）：这一讨论说明了什么（消费者的真实关切、口碑的强项或短板、价格或产品认知上的问题），与上周议题比是新出现还是延续，影响哪类客群或哪条产品线；只做判断，不写建议",
          "原话":[{"id":"v1","摘录":"从该条原文逐字摘录，不超过60字"}]}],
 "内容结构":"不超过180字：社交媒体上世纪相关内容主要是哪几类（攻略/选购、种草/体验分享、吐槽、咨询、营销转载），互动最高的几条内容讲什么；没有社交媒体内容写空字符串",
 "评论区":"不超过160字：帖子评论区里消费者的主要观点和情绪；没有评论写空字符串",
 "提问":[{"id":"v3","问题":"不超过8字的问题类别，如“适老娱乐”“儿童登船”“价格”“停航赔偿”"}],
 "官方反响":"不超过160字：官方账号本周发布了哪些主题，用户在下面怎么回应；没有官方内容写空字符串",
 "总评":"不超过220字，不用「」引号：本周世纪舆情的整体判断——消费者声音的主调是什么、正负面各集中在哪里、真实消费者声音与渠道推广各占多大分量、和上周比有什么新变化；只做判断，不写建议"}
who 为“分销/营销账号”的是旅行社、分销商发的报价、航次、促销内容，不是消费者的声音：概述里要和消费者、达人的真实体验分开写（如“分销账号集中发布春节报价；消费者则在问……”），
不要把它们的宣传语当成消费者评价，原话优先选消费者、达人的原文；以分销推广为主的议题，倾向写“中性（渠道推广为主）”，不要写“正面”；
以“值不值”“凭什么这么贵”设问开头的帖子多是引流文案，不能当成消费者在质疑。
消费者把世纪和其他品牌比价、比体验的原话（如“感觉还是维京性价比高”）信息量最高，必须写进相关议题并引用；
包船组织（如文旅军团）发的行程打卡要写明是包船渠道与团客；只有1条且不是在评价世纪的内容（如景区通告）不单独成议题。
“上周议题”为空时（首周）不要写“上周无记录、无法比较”之类的话；不用“抓手、赋能、打法”这类行话。
要求：议题3—6个，按讨论量和影响排序，正面与负面议题都要写；同一条内容可以归入多个议题；依据列出与该议题相关的全部条目 id；
原话2—4条，必须是依据里条目的原文逐字摘录，优先选具体、有信息量的句子（说清了什么好、什么不好、为什么）；不罗列数字，不写建议或措施。"""


def voices(material: dict) -> dict:
    """议题归纳，逐项校验：依据只能是给定条目；原话必须逐字出自所引条目；数字必须在材料里。"""
    out = {"议题": [], "内容结构": "", "评论区": "", "提问": [], "官方反响": "", "总评": ""}
    vs = material.get("voices") or []
    if not vs:
        return out
    payload = {"voices": [{k: x.get(k) for k in ("id", "platform", "type", "who", "date", "ship", "rating", "engagement", "likes", "text")} for x in vs],
               "official": [{k: x.get(k) for k in ("id", "platform", "date", "engagement", "text", "comments")} for x in material.get("official") or []],
               "上周议题": material.get("prev_topics") or []}
    j = chat(VOICE_SYS, payload, max_tokens=5000)
    if not isinstance(j, dict):
        return out
    by = {x["id"]: dict(x, text=x.get("full") or x["text"]) for x in vs}            # 核对原话用完整原文（交给模型的是截断稿）
    texts = [x["text"] for x in by.values()] + [x.get("full") or x["text"] for x in material.get("official") or []] + [c["text"] for x in material.get("official") or [] for c in x.get("comments") or []]
    pool = BW.num_pool(payload)
    for t in (j.get("议题") or [])[:6]:
        ids = [i for i in dict.fromkeys(str(i) for i in (t.get("依据") or [])) if i in by]
        name = re.sub(r"\s+", "", str(t.get("名称") or ""))[:14]
        if not ids or not name or TECH.search(name):
            continue
        quotes = []
        for q in t.get("原话") or []:
            qid, qt = str(q.get("id") or ""), re.sub(r"\s+", " ", str(q.get("摘录") or "")).strip().strip("「」“”\"")
            if qid in by and qt and len(qt) <= 90 and norm(qt) and norm(qt) in norm(by[qid]["text"]) and qid not in {x["id"] for x in quotes}:
                quotes.append(dict(id=qid, text=qt))
        summ = ok_text(t.get("概述"), 270, pool, [by[i]["text"] for i in ids])
        if not quotes and not summ:
            continue
        tend = str(t.get("倾向") or "")
        tend = "渠道推广" if "渠道" in tend or "推广" in tend else next((k for k in ("负面", "分化", "正面", "中性") if k in tend), "")
        judge = ok_text(t.get("研判"), 140, pool, [by[i]["text"] for i in ids])
        out["议题"].append(dict(名称=name, 倾向=tend, ids=ids, 概述=summ, 研判=judge, 原话=quotes[:4]))
    out["内容结构"] = ok_text(j.get("内容结构"), 200, pool, texts)
    out["评论区"] = ok_text(j.get("评论区"), 180, pool, texts)
    out["官方反响"] = ok_text(j.get("官方反响"), 180, pool, texts)
    out["总评"] = ok_text(j.get("总评"), 250, pool, texts)
    for q in (j.get("提问") or [])[:8]:
        qid = str(q.get("id") or "")
        qq = ok_text(q.get("问题"), 12, pool, texts)
        if qid in by and qq:
            out["提问"].append(dict(id=qid, 问题=qq))
    return out


# ---------------------------------------------------------------- 6. 报告摘要（2026-12-17 业主：摘要是完整内容的汇总，看完就知道大概情况；要有分析和归因，不要只堆数字）
ABS_KEYS = ("总体判断", "舆情焦点", "问题与风险", "亮点", "竞品")
ABS_SYS = STYLE + """
写周报开头的“报告摘要”。读者只看摘要就要掌握本周全貌，所以每段都要先下判断、再给最关键的依据（议题、编号、原话短句、一两个关键数字），不要罗列数字。输出：
{"总体判断":"2—3句，不超过170字：本周世纪口碑处于什么状态，与上周比是变好、变差还是持平，最主要的原因是什么（落到具体问题或议题上）",
 "舆情焦点":"2—4句，不超过200字：消费者、达人在讨论什么，情绪如何，哪些是新出现的声音；区分真实消费者声音和旅行社、分销账号的推广",
 "问题与风险":"2—4句，不超过200字：主要问题是什么、集中在哪些船和环节，是偶发还是反复出现，商家回复情况（只陈述事实），对评分的影响；没有问题就说明本周未见负面并给出依据",
 "亮点":"1—2句，不超过120字：被消费者认可的人和事",
 "竞品":"1—3句，不超过150字：竞品本周的重要动作或事件，世纪的相对位置"}
规则：数字只能用事实里给出的；不满条目只能用给定的编号（如R1、R3）；引用小节写作“（见3.1）”，只能用给定的小节号；
与竞品比多少、比高低只能按事实里给出的排名和结论写，不要自己比较；“综合评分不出分”时不要编造分数；
不写建议、措施、责任部门，不用“建议、值得关注、需要”这类说法；不提数据采集、接口、系统、模型、字段等后台用语；
“上周”里没有数据时（首周），不要写“上周无记录、无法判断”之类的话，直接写本周情况；同一句话不要在不同段落重复。"""


def abstract(facts: dict, texts: list, n_r: int) -> dict:
    """模型写摘要五段，逐段校验（数字、编号、小节号、原话、比较方向、建议与后台用语），不合格的段落由程序文字顶上。"""
    j = chat(ABS_SYS, facts, max_tokens=2500)
    out = {k: "" for k in ABS_KEYS}
    if not isinstance(j, dict):
        return out
    pool = BW.num_pool(facts) | {str(i) for i in range(1, n_r + 1)}
    for k in ABS_KEYS:
        t = re.sub(r"\s+", "", str(j.get(k) or ""))
        if any(int(x) > n_r or int(x) < 1 for x in re.findall(r"R(\d+)", t)):
            print(f"[周报写作] 丢弃（编号不存在）：{t[:60]}", file=sys.stderr)
            continue
        if re.search(r"采集|接口|系统|模型|数据源|爬", t):
            print(f"[周报写作] 丢弃（后台用语）：{t[:60]}", file=sys.stderr)
            continue
        out[k] = ok_text(t, 230, pool, texts)
    return out
