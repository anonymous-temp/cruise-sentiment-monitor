"""个案专项盯防（risk_rules.yaml 的 case_watch 段）：独立于常规风险分级的检索任务。

对每条内容按规则组（船名/品牌词/伤害/索赔/法律）逐组记录命中词，输出：命中依据、建议等级、负责人。
结果写入 sentinel.db 的 watch_hits（本期全部命中）与 watch_log（历史首次发现时间，不覆盖），由 workflow.py sync 推送新命中。
对外文件不得出现当事人信息：这里只保存命中词与原文链接，不抽取人名。
"""
import json
import re

import pandas as pd

GROUPS = ("ship_terms", "brand_terms", "injury_terms", "claim_terms", "legal_terms")
GROUP_CN = {"ship_terms": "船名", "brand_terms": "品牌", "injury_terms": "伤害", "claim_terms": "索赔", "legal_terms": "法律/维权"}
COLS = ["watch_id", "item_id", "platform", "source_type", "date", "url", "level", "basis", "owner", "rule", "snippet", "groups"]
L1_TERMS_DEFAULT = ["骨折", "法院", "立案", "开庭", "判决", "裁判文书", "记者", "媒体", "报道", "上热搜"]


def match(text, w, neutralize=None):
    """返回 None 或 {groups, level, basis}。伤害词按否定处理后的文本判断（“没有受伤”不算）。"""
    raw = text or ""
    nt = neutralize(raw) if neutralize else raw
    g = {k: [str(t) for t in (w.get(k) or []) if str(t) and str(t) in (nt if k == "injury_terms" else raw)] for k in GROUPS}   # YAML 会把 12315 读成整数
    a = g["ship_terms"] and (g["injury_terms"] or g["claim_terms"] or g["legal_terms"])
    b = g["brand_terms"] and g["injury_terms"] and (g["claim_terms"] or g["legal_terms"])
    if not (a or b):
        return None
    level = int(w.get("baseline_level", 2))
    l1 = [str(t) for t in (w.get("l1_terms") or L1_TERMS_DEFAULT) if str(t) in raw]
    if l1:
        level = 1
    basis = "；".join(f"{GROUP_CN[k]}:{'/'.join(v)}" for k, v in g.items() if v)
    return dict(groups={k: v for k, v in g.items() if v}, level=level, basis=basis + (f"；升级词:{'/'.join(l1)}" if l1 else ""))


def run(items, watches, neutralize=None):
    rows = []
    if items is None or not len(items) or not watches:
        return pd.DataFrame(columns=COLS)
    for x in items.to_dict("records"):
        full = f"{x.get('title') or ''} {x.get('text') or ''} {x.get('ships') or ''}"
        for w in watches:
            m = match(full, w, neutralize)
            if not m:
                continue
            rows.append(dict(watch_id=w["id"], item_id=x["item_id"], platform=x.get("platform", ""), source_type=x.get("source_type", ""),
                             date=str(x.get("date") or ""), url=x.get("url", ""), level=m["level"], basis=m["basis"],
                             owner=w.get("owner", "品牌部"), rule=w.get("match_rule", ""),
                             snippet=re.sub(r"\s+", " ", full)[:160], groups=json.dumps(m["groups"], ensure_ascii=False)))
    return pd.DataFrame(rows, columns=COLS)


def save(con, hits):
    con.execute("create table if not exists watch_log(watch_id text, item_id text, first_seen text, level int, basis text, notified_at text,"
                " primary key(watch_id, item_id))")
    hits.to_sql("watch_hits", con, if_exists="replace", index=False)
    ts = pd.Timestamp.now().isoformat(timespec="seconds")
    for r in hits.itertuples():
        con.execute("insert or ignore into watch_log(watch_id, item_id, first_seen, level, basis, notified_at) values(?,?,?,?,?,'')",
                    (r.watch_id, r.item_id, ts, int(r.level), r.basis))
    con.commit()
