"""简报的文字部分：把当期事实和原帖摘录交给模型，写成业务人员读的要点、重点舆情、竞品动态、世纪动态和 AI 解读。

写法依据 research/brief_format.md（2026-12-16 调研）：先结论后细节；竞品一条写一个“动作”（主体+动作+卖点/价格/日期）；
研判判断阶段与影响；不写内部代码、工单、数据缺口这类系统用语。
2026-12-16 业主要求：简报只做事实呈现与研判，不写建议、责任部门、时限和“对我方的启示”，判断和规划由业务部门自己做。

模型输出逐项校验，不合格的项目单独丢弃，不影响其他部分：
- 出现的每个数字都必须能在事实或所引原帖里找到；
- 重点舆情只能写给定的风险条目，竞品动态的来源必须是该品牌的原帖；
- 只有品牌官方号的帖子能写成品牌自己的动作；分销商（旅行社、订票中心）的帖子必须写明是分销商报价（2026-12-18 晨报把 4 条分销商报价写成了“重轮推出”“美维发力低价”）；
- 初稿交给 dsh 再校对一遍（语病、与原帖不符、把渠道写成品牌、无依据推断），校对稿再走同样的校验（2026-12-18 晨报出现“抢占总价12月至1月市场”这样的病句）；
- 字数超限、出现技术用语、空话或建议类表述的丢弃（AI 解读只删掉含建议的那一句）。
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Optional

NUM = re.compile(r"\d+(?:\.\d+)?")
BANNED = re.compile(r"字段|JSON|json|数据缺口|未采到|DeepSeek|deepseek|模型|系统判定|样本量|id\b|c\d+\b|r\d+\b|s\d+\b")
EMPTY = re.compile(r"持续关注|加强监测|密切关注|保持关注")
ADVICE = re.compile(r"(?<!用户)(?<!游客)(?<!网友)(?<!博主)(?<!达人)(?<!选房)(?<!选船)(?<!出行)(?<!攻略)(?<!给出)(?<!提出)(?<!费者)(?<!乘客)(?<!客人)(?<!过来)(?<!的)建议(?!类|选|带|提前|早|订|买|坐|住)|[应需要](?:尽快|当天|今天|当日|立即|立刻|及时|马上)|应当|务必|责任部门|牵头|整改|宜(?:尽快|及时)|可考虑|需要(?:加强|优化|改进|提升)|"
                    r"(?:世纪|我方|我们|品牌方?)(?:可以?|应|需要?|宜|要|不妨)(?!能)|可借鉴|值得(?:借鉴|关注|警惕)|可沉淀|沉淀为|提示世纪|赋能|抓手|转化流失")  # 简报与周报都不写建议（含变相建议）
QUOTED = re.compile(r"「[^」]*」|“[^”]*”|\"[^\"]*\"")


def advice(s: str) -> bool:
    """去掉引号里的原话后，是否含建议类表述。"""
    return bool(ADVICE.search(QUOTED.sub("", str(s or ""))))


def drop_advice(s: str) -> str:
    """长段落：删掉含建议的句子，其余保留。"""
    return "".join(x for x in re.findall(r"[^。！？]+[。！？]?", s) if not advice(x)).strip()


def deepseek_key() -> str:
    if os.environ.get("DEEPSEEK_API_KEY"):
        return os.environ["DEEPSEEK_API_KEY"]
    for p in (os.environ.get("CRUISE_DEEPSEEK_ENV", ""), "/srv/cruise-monitor/assistant.env", os.path.expanduser("~/.config/dsh/deepseek.env")):
        if p and os.path.exists(p):
            for ln in open(p, encoding="utf-8"):
                if ln.strip().startswith("DEEPSEEK_API_KEY="):
                    return ln.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


ENGINE = {"dsh": 0, "direct": 0, "failed": 0, "last_error": ""}     # 本进程里各引擎完成的调用次数（周报结束时把“退回直连”报给运维群）
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _json_in(text: str) -> Optional[dict]:
    t = str(text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    i, j = t.find("{"), t.rfind("}")
    if i < 0 or j <= i:
        return None
    try:
        return json.loads(t[i:j + 1])
    except ValueError:
        return None


def dsh_json(system: str, user: str, timeout: int = 600) -> Optional[dict]:
    """分析引擎：交给服务器上的 dsh（DeepSeek Harness 0.3，assistant/bin/analyze.sh，cruise-writer 预设）做，答案为一个 JSON 对象。
    CRUISE_LLM=direct 时不用 dsh；脚本不存在（开发机）时返回 None。"""
    if os.environ.get("CRUISE_LLM", "dsh") != "dsh":
        return None
    script = os.environ.get("CRUISE_DSH_ANALYZE") or os.path.join(ROOT, "assistant", "bin", "analyze.sh")
    if not os.path.exists(script):
        return None
    import subprocess
    task = system + "\n\n只输出一个 JSON 对象，不要输出其他任何文字。\n\n数据（JSON）：\n" + user
    try:
        p = subprocess.run([script], input=task, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        ENGINE["last_error"] = f"dsh 超时（{timeout} 秒）"
        return None
    if p.returncode != 0:
        ENGINE["last_error"] = "dsh 退出码 %s：%s" % (p.returncode, (p.stderr.strip().splitlines() or [""])[-1][:200])
        return None
    j = _json_in(p.stdout)
    if j is None:
        ENGINE["last_error"] = "dsh 输出不是 JSON：" + p.stdout.strip()[:120]
    return j


def chat_json(system: str, user: str, timeout: int = 90, max_tokens: int = 2000, model: str = "") -> Optional[dict]:
    """分析调用：先走 dsh（服务的分析引擎），不可用时退回直接调用 DeepSeek（JSON 输出）。都失败返回 None。"""
    j = dsh_json(system, user)
    if j is not None:
        ENGINE["dsh"] += 1
        return j
    if os.environ.get("CRUISE_LLM", "dsh") == "dsh" and os.path.exists(os.environ.get("CRUISE_DSH_ANALYZE") or os.path.join(ROOT, "assistant", "bin", "analyze.sh")):
        print(f"[分析引擎] dsh 不可用，退回直接调用 DeepSeek：{ENGINE['last_error']}", file=__import__("sys").stderr)
    j = _direct(system, user, timeout, max_tokens, model)
    ENGINE["direct" if j is not None else "failed"] += 1
    return j


def _direct(system: str, user: str, timeout: int = 90, max_tokens: int = 2000, model: str = "") -> Optional[dict]:
    """直接调用 DeepSeek（JSON 输出）。没有密钥、网络失败或输出不是 JSON 时返回 None。"""
    key = deepseek_key()
    if not key:
        return None
    import requests
    try:
        r = requests.post(os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com") + "/chat/completions", timeout=timeout,
                          headers={"Authorization": f"Bearer {key}"},
                          json={"model": model or os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"), "temperature": 0.2, "max_tokens": max_tokens,
                                "response_format": {"type": "json_object"},
                                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}).json()
        return json.loads(r["choices"][0]["message"]["content"])
    except Exception:
        return None


def num_pool(*objs: Any) -> set:
    s = json.dumps(objs, ensure_ascii=False, default=str).replace(",", "").replace("，", "")
    pool = set(NUM.findall(s))
    pool |= {n.rstrip("0").rstrip(".") for n in pool if "." in n}
    pool |= {n.lstrip("0") or "0" for n in pool if "." not in n}      # 日期“12-08”在文字里写作“12月8日”
    return pool


def nums_ok(text: str, pool: set) -> bool:
    for n in NUM.findall(str(text).replace(",", "")):
        if n not in pool and n.rstrip("0").rstrip(".") not in pool:
            return False
    return True


def clean(s: Any, cap: int) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if 0 < len(s) <= cap and not BANNED.search(s) else ""


SYSTEM = """你是长江游轮品牌“世纪游轮”的舆情分析师，为市场、销售、客服、船上服务、产品等业务部门写简报的文字部分。
只根据用户给的 JSON 事实和原帖摘录写作，不得编造事件、数字、价格、日期、船名或链接；原帖里没有的信息不写。
输出一个 JSON 对象，键如下（没有内容的键给空列表或空字符串）：
{"要点":["…"],
 "重点舆情":[{"id":"r1","事件":"…","传播":"…","研判":"…"}],
 "竞品动态":[{"品牌":"…","动态":"…","来源":["c1"]}],
 "世纪动态":[{"动态":"…","来源":["s1"]}],
 "AI解读":"…"}
写法要求：
总原则（2026-12-18 业主）：动态不是复述“谁发了什么、有几条分享”，而是分析这些内容说了什么、说明了什么、出现了什么值得业务留意的信号。每条先写判断，再写依据。
1. 要点：1–3 条，每条不超过 40 字，写结论性判断：世纪的负面与风险优先，其次是世纪口碑面有没有新信号、竞品最重要的变化。不写“有N条分享”这类流水账。没有需要处置的负面时，用一句话说明口碑平稳及原因。时间范围按 facts.window 写（晨报是“昨天以来”），不要写成“当日”。
2. 重点舆情：只写 risks 里给出的条目，用它的 id，按风险高低排序。事件不超过 40 字，写清平台、船或主体、发生了什么；传播写互动数和评论区主要诉求（原帖里有才写）；研判判断处于首发、扩散还是回落、会不会变大、影响谁。
3. 竞品动态：最多 4 条，按对世纪的影响大小排序（负面事件、价格与促销、新船与航期优先）。每条是一个判断，不是帖子摘要：写清动作的实质（价格档位、卖点、档期、航线）和它与世纪相关的地方（同航线、同档期、同客群）；竞品的口碑问题写清游客在抱怨什么。同类动作可以跨品牌合成一条，品牌写成列表，例如多家同时开放2027春节航次。没有实质内容的品牌不写，不要罗列帖子标题。动态不超过 60 字；来源列出依据的原帖 id（只能用所列品牌的 c 编号）。平台和日期会自动附在句末，动态里不写。
   每条原帖带 poster（发帖方：品牌官方/分销商/达人/网友/媒体）。只有“品牌官方”的帖子能写成品牌自己的动作（主语是品牌或船）；同一品牌既有官方帖又有其他帖时优先用官方帖。分销商（旅行社、订票中心）的帖子是渠道报价，动态以“分销商”开头，写成“分销商报价…”“分销商挂出…”，不能写成品牌推出、发布、主打；达人、网友、媒体的帖子分别以“达人”“网友”“媒体”开头。
4. 世纪动态：只有 self_items 非空时写，1–3 条，每条回答“大家在说世纪什么、说明了什么”。依据 self_items 的正文和“评论区”，以及 facts.self_comments（评论区里的提问、吐槽、比价是重点）：
   - 评价了什么（服务、餐饮、行程节奏、船况、价格），问了什么，有什么新出现的说法或苗头；
   - 内容只有风景、话题标签、没有评价时，直接写出这个判断，例如“游客内容以日出、红叶旅拍为主，未涉及服务和餐饮评价”，不要写成“网友分享了某某内容”；
   - 分销商推广用一句话写清在推哪条船、什么卖点或价格，它不算口碑。
   每条不超过 60 字，先判断后依据，不能以“网友分享”“官方发布”“分销商推广”这类动作开头。同一类的多条合成一条，来源列出全部 s 编号。平台和互动数会自动附在句末，动态里不写。
5. AI解读：2–3 句，不超过 150 字。写研判，不复述条数：世纪口碑面这期有什么新信号（或为什么没有新信号），声量由什么驱动（facts.self_mix 是发帖方构成：分销商推广不算口碑），竞品动作对世纪意味着什么（同档期竞争、价格带对照）。世纪与竞品比多少、比高低只能按“对比结论”的方向写，用自然的话说。不要从分销商报价推断品牌策略（如“发力”“抢占市场”“打价格战”）。
6. 全文只做事实呈现与研判，不写任何建议、措施、责任部门或时限，也不写“对世纪的启示”“可借鉴”“值得关注”这类变相建议——判断和规划由业务部门自己做。
7. 不要出现“持续关注”“加强监测”等空话；不要提字段、JSON、编号、数据缺口、模型等技术用语；数字用阿拉伯数字，与事实里的写法一致。
8. 每句话要通顺、成分完整，不生造词组，不写原帖里没有的形容和推断；原帖没写的事（如官方有没有回复）不写。"""

PROOF = """你是舆情简报的校对。输入是一份简报草稿（JSON 对象）和它依据的事实与原帖（原帖带 poster：发帖方）。逐句检查并修改：
1. 语句不通、成分残缺、生造词组（例如“抢占总价12月至1月市场”）：改成通顺的话；
2. 与原帖不符的内容：按原帖改正；
3. 分销商、达人、网友、媒体的帖子被写成了品牌自己的动作：改成以“分销商”“达人”“网友”“媒体”开头的写法，如“分销商报价…”；
4. 原帖和事实里没有依据的推断（如“发力”“抢占市场”“打价格战”）、写成“当日”但范围是昨天以来的：删掉或改正；
   世纪动态、竞品动态只是在复述“谁发布/分享了什么”的：按原帖正文和评论区改写成分析（说了什么、说明什么）；
5. 不是建议的保持不是建议，不要加建议、措施、责任部门。
只改措辞，不新增事实和数字；没有问题的句子原样保留；整条删除只用于与原帖不符又无法改正的内容；id、来源、品牌保持不变。
直接输出改好的简报 JSON 本身：顶层键就是 要点、重点舆情、竞品动态、世纪动态、AI解读，不要外面再包一层“草稿”。"""
KEYS = ("要点", "重点舆情", "竞品动态", "世纪动态", "AI解读")
SUBJECT = {"分销商": re.compile(r"分销|旅行社|订票|票务|渠道"), "达人": re.compile(r"达人|博主"), "网友": re.compile(r"网友|游客|用户|乘客|博主|达人"),
           "媒体": re.compile(r"媒体|报道")}


LEAD_ACT = re.compile(r"^(?:网友|游客|用户|达人|博主|官方|分销商|世纪)(?:们)?(?:分享|发布|发了|晒出?|介绍|推广|推出)")   # 世纪动态不能以“谁做了什么”开头


def subject_ok(text: str, items: list[dict], brand_side: bool) -> bool:
    """非官方帖子不能写成品牌自己的动作：分销商帖必须写明“分销商/旅行社/订票”；竞品的达人、网友、媒体帖必须写明发帖方。"""
    kinds = {x.get("poster") or "网友" for x in items}
    if "品牌官方" in kinds:
        return True
    if "分销商" in kinds:
        return bool(SUBJECT["分销商"].search(text))
    return not brand_side or any(SUBJECT[k].search(text) for k in kinds if k in SUBJECT)


REPAIR = """下面这份简报 JSON（“简报”）里有几条没通过校验，列在“未通过”里，附了原因。只修改这些条目，让它们符合要求：
- 超字数：压缩到上限以内，保留判断和关键依据；
- 数字在原帖和事实里找不到：改用原帖里的数字，或去掉这个数字；
- 以“网友分享”“分销商推广”这类动作开头：改成先写判断（说了什么、说明什么）；
- 分销商的帖子没写明是分销商：加上“分销商”；竞品的达人、网友帖子没写明发帖方：加上“达人”“网友”；
- 含建议类表述或空话：删掉这部分。
其他条目原样保留，不新增事实。直接输出完整的简报 JSON，顶层键是 要点、重点舆情、竞品动态、世纪动态、AI解读。"""


def _why(text: Any, cap: int, pool: set) -> str:
    """一段文字没通过校验的原因；通过返回空串。"""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if not t:
        return "空"
    if len(t) > cap:
        return f"超过{cap}字（现在{len(t)}字）"
    m = BANNED.search(t)
    if m:
        return "出现技术用语或编号：" + m.group()
    bad = [n for n in NUM.findall(t.replace(",", "")) if n not in pool and n.rstrip("0").rstrip(".") not in pool]
    if bad:
        return "数字在原帖和事实里找不到：" + "、".join(bad)
    if advice(t):
        return "含建议类表述"
    if EMPTY.search(t):
        return "空话"
    return ""


def _unwrap(j: Any) -> Optional[dict]:
    if isinstance(j, dict) and not any(k in j for k in KEYS):        # 模型又包了一层（如 {"草稿": {...}}）
        j = next((v for v in j.values() if isinstance(v, dict) and any(k in v for k in KEYS)), None)
    return j if isinstance(j, dict) else None


def _validate(j: dict, facts, risks, comp_items, self_items, comparisons, comp_names) -> tuple[dict, list]:
    """逐项校验，返回（通过的内容，未通过的条目及原因）。"""
    out = {"要点": [], "重点舆情": [], "竞品动态": [], "世纪动态": [], "AI解读": ""}
    rej = []
    base = num_pool(facts, comparisons)
    allpool = base | num_pool(risks, comp_items, self_items)
    byid = {x["id"]: x for x in risks + comp_items + self_items}
    for t in (j.get("要点") or [])[:3]:
        w = _why(t, 48, allpool)
        if w:
            rej.append({"部分": "要点", "原文": t, "原因": w})
        else:
            out["要点"].append(clean(t, 48))
    seen = set()
    for r in j.get("重点舆情") or []:
        rid = str(r.get("id") or "")
        if rid not in byid or not rid.startswith("r") or rid in seen:
            continue
        pool = base | num_pool(byid[rid])
        parts = {k: clean(r.get(k), cap) for k, cap in (("事件", 48), ("传播", 70), ("研判", 70))}
        parts = {k: "" if k != "事件" and (advice(v) or EMPTY.search(v)) else v for k, v in parts.items()}
        w = _why(r.get("事件"), 48, pool) or next((f"{k}：" + _why(r.get(k), cap, pool) for k, cap in (("传播", 70), ("研判", 70))
                                                   if r.get(k) and parts[k] and not nums_ok(parts[k], pool)), "")
        if w:
            rej.append({"部分": "重点舆情", "原文": r, "原因": w})
            continue
        seen.add(rid)
        out["重点舆情"].append(dict(id=rid, **parts))
    brands = set()
    for c in j.get("竞品动态") or []:
        bs = c.get("品牌")
        bs = [str(b).strip() for b in (bs if isinstance(bs, list) else re.split(r"[、,，/]", str(bs or ""))) if str(b).strip()]
        src = [x for x in (c.get("来源") or []) if x in byid and str(x).startswith("c") and byid[x].get("brand") in bs]
        if not bs or any(b not in comp_names or b in brands for b in bs) or {byid[x]["brand"] for x in src} != set(bs):
            continue           # 每个品牌只出现一次；列出的品牌都要有自己的原帖（来源不对的不退回修改）
        if len(out["竞品动态"]) >= 4:
            break
        items = [byid[x] for x in src]
        w = _why(c.get("动态"), 70, base | num_pool(items)) or ("" if subject_ok(str(c.get("动态")), items, True) else "原帖是分销商或网友发的，没写明发帖方")
        if w:
            rej.append({"部分": "竞品动态", "原文": c, "原因": w})
            continue
        brands |= set(bs)
        out["竞品动态"].append(dict(品牌="、".join(bs), 动态=clean(c.get("动态"), 70).rstrip("。"), 来源=src))
    for x in (j.get("世纪动态") or [])[:3]:
        src = [i for i in (x.get("来源") or []) if i in byid and str(i).startswith("s")]
        if not src:
            continue
        items = [byid[i] for i in src]
        d = str(x.get("动态") or "")
        w = (_why(d, 70, base | num_pool(items)) or ("以“谁做了什么”开头，没有先写判断" if LEAD_ACT.search(d.strip()) else "")
             or ("" if subject_ok(d, items, False) else "原帖是分销商发的，没写明是分销商"))
        if w:
            rej.append({"部分": "世纪动态", "原文": x, "原因": w})
            continue
        out["世纪动态"].append(dict(动态=clean(d, 70).rstrip("。"), 来源=src))
    ai = drop_advice(re.sub(r"\s+", " ", str(j.get("AI解读") or "")).strip())
    if ai:
        w = _why(ai, 200, allpool)
        if w:
            rej.append({"部分": "AI解读", "原文": j.get("AI解读"), "原因": w})
        else:
            out["AI解读"] = ai
    return out, rej


def compose(facts: dict, risks: list[dict], comp_items: list[dict], self_items: list[dict], comparisons: list[dict],
            comp_names: set, chat=chat_json) -> dict:
    """返回经过校验的 {要点, 重点舆情, 竞品动态, 世纪动态, AI解读}；模型不可用时各项为空，由调用方用模板写法兜底。
    流程：dsh 写初稿 → dsh 校对 → 程序校验；有条目没通过时把原因退回 dsh 改一次，再校验（2026-12-18：超字数的分析句被整条丢掉）。"""
    payload = {"facts": facts, "risks": risks, "competitor_items": comp_items, "self_items": self_items, "对比结论": comparisons}
    ctx = (facts, risks, comp_items, self_items, comparisons, comp_names)
    j = _unwrap(chat(SYSTEM, json.dumps(payload, ensure_ascii=False, default=str)[:40000]))
    if j is None:
        return {"要点": [], "重点舆情": [], "竞品动态": [], "世纪动态": [], "AI解读": ""}
    fixed = _unwrap(chat(PROOF, json.dumps({"草稿": j, "依据": payload}, ensure_ascii=False, default=str)[:45000]))
    if fixed:            # 校对稿缺的键沿用初稿
        j = {k: fixed.get(k, j.get(k)) for k in set(j) | set(fixed)}
    out, rej = _validate(j, *ctx)
    if not rej:
        return out
    again = _unwrap(chat(REPAIR, json.dumps({"简报": j, "未通过": rej, "依据": payload}, ensure_ascii=False, default=str)[:45000]))
    if not again:
        return out
    out2, _ = _validate({k: again.get(k, j.get(k)) for k in KEYS}, *ctx)
    return out2 if sum(map(bool, out2.values())) >= sum(map(bool, out.values())) else out
