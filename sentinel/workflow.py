#!/usr/bin/env python3
"""预警 → 企业微信推送 → 动态跟踪 → 工单（建档/分配/处理/核实/跟踪/归档）（品牌部需求 一.4、一.5）
用法:
  python3 sentinel/workflow.py sync [--asof D]            # 根据最新 events 生成预警、推送、建档、写跟踪快照
  python3 sentinel/workflow.py cases [--status S] [--dept D] [--type T] [--ship X] [--voyage V]   # 查询工单
  python3 sentinel/workflow.py show CASE_ID
  python3 sentinel/workflow.py assign CASE_ID --dept 客服 --owner 张三
  python3 sentinel/workflow.py update CASE_ID [--progress 处理中] [--measures "..."] [--verify 属实|夸大|不实|待核实] [--note "..."] [--actor 名]
  python3 sentinel/workflow.py archive CASE_ID --result "..." [--actor 名]
  python3 sentinel/workflow.py export                     # 导出工单与处理记录 xlsx
  python3 sentinel/workflow.py test-wecom                 # 发送测试消息（需 wecom.local.json）
  python3 sentinel/workflow.py retry                      # 重试未送达的预警（建议每10分钟一次；失败超限/一级超时自动升级）
"""
import os, re, sys, json, hashlib, sqlite3, argparse, datetime as dt
import pandas as pd, requests, yaml
S = os.path.dirname(os.path.abspath(__file__)); DB = os.path.join(S, "data", "sentinel.db")
RISK = yaml.safe_load(open(os.path.join(S, "config", "risk_rules.yaml")))
OUTBOX = os.path.join(S, "outbox"); os.makedirs(OUTBOX, exist_ok=True)
LV = {1: "一级｜重大舆情", 2: "二级｜重点关注", 3: "三级｜一般评价"}
PROGRESS = ["待分配", "处理中", "已回应", "跟踪中", "已归档"]
VERIFY = ["属实", "夸大", "不实", "待核实"]
def now(): return dt.datetime.now().astimezone().isoformat(timespec="seconds")

SCHEMA = """
create table if not exists alerts(alert_id text primary key, event_id text, created_at text, level int, reason text, payload text, channel text, send_status text, sent_at text, error text);
create table if not exists tracking(event_id text, ts text, n_items int, total_engagement real, platforms text, last_date text, risk_level int, primary key(event_id, ts));
create table if not exists cases(case_id text primary key, event_id text unique, created_at text, updated_at text, risk_level int, brand text, category text, subtype text,
  problem_type text, ship text, route text, product text, voyage text, platforms text, rep_url text, rep_text text, rep_date text, snapshot text, dept text, owner text,
  progress text, verification text, ai_verification text, measures text, follow_up text, heat_change text, new_complaints int, result text, archived_at text, origin text);
create table if not exists case_log(id integer primary key autoincrement, case_id text, ts text, actor text, action text, note text);
"""
def con():
    c = sqlite3.connect(DB); c.executescript(SCHEMA); migrate(c); return c

def wecom_cfg():
    p = os.path.join(S, "config", "wecom.local.json")
    return json.load(open(p)) if os.path.exists(p) else {}

def fmt_alert(ev, items, level, reason, kind="新预警"):
    """企业微信 markdown（≤4096字节）。字段按需求：平台、原文链接、发布时间、核心问题、传播数据、风险等级、关联产品。"""
    color = "warning"   # 一、二级标题都用醒目色（企微只有绿/灰/橙三色；2026-12-16 前二级是灰色，看起来像备注）；级别看标题文字，一级另外 @所有人
    top = items.sort_values("engagement", ascending=False).head(3)
    lines = [f"## <font color=\"{color}\">【舆情{kind}】{LV[level]}</font>",
             f"> 核心问题：**{ev['category']}·{ev['subtype']}**",
             f"> 关联产品：{ev['ship'] or '未指明船舶'}｜航线：{ev['route'] or '—'}",
             f"> 涉及平台：{ev['platforms'].replace('|', '、')}（{int(ev['n_items'])}条，合计互动 {int(ev['total_engagement'])}）",
             f"> 首次/最近发布：{ev['first_date']} / {ev['last_date']}",
             f"> 判定依据：{reason}", f"> 建议责任部门：{ev['dept']}", ""]
    for r in top.itertuples():
        snippet = (str(r.title or '') + ' ' + str(r.text or '')).strip().replace("\n", " ")[:80]
        stats = f"赞{int(r.likes)} 评{int(r.comments)} 转{int(r.shares)}" + (f" 播放{int(r.views)}" if r.views else "")
        lines.append(f"- [{r.platform}·{r.date}]({r.url}) {snippet}…（{stats}）")
    lines.append(f"\n<font color=\"comment\">事件编号 {ev['event_id']}｜AI初判，需业务核实；公开回复与用户联系由业务人员确认执行</font>")
    md = "\n".join(lines)
    while len(md.encode()) > 4000: md = md[:-200]
    return md

def send_wecom(md, level, cfg):
    url = (cfg.get("groups") or {}).get("alert") or cfg.get("webhook_url")   # 预警群；与 push.py 的分群配置一致
    tgt = (cfg.get("aibot") or {}).get("alert") if not cfg.get("dry_run") else ""
    if tgt:   # 同时经 dsh 助手绑定的企业微信智能机器人发送（官方 wecom-cli）；任一渠道送达即算送达
        import push
        st_a, info_a = push._aibot(tgt, "--markdown", push.plain_md(md))
        if not url: return st_a, info_a
        st_w, info_w = send_wecom(md, level, {k: v for k, v in cfg.items() if k != "aibot"})
        return ("sent" if "sent" in (st_a, st_w) else "failed"), f"aibot:{st_a} webhook:{st_w} {info_w}"[:200]
    if not url or cfg.get("dry_run"): return "dry_run", "未配置企业微信 Webhook，已写入 outbox"
    try:
        r = requests.post(url, json={"msgtype": "markdown", "markdown": {"content": md}}, timeout=15)
        ok = r.status_code == 200 and r.json().get("errcode") == 0
        m = cfg.get("mention_by_level", {}).get(f"L{level}") or []
        if ok and m: requests.post(url, json={"msgtype": "text", "text": {"content": f"{LV[level]}舆情，请及时查看", "mentioned_list": m}}, timeout=15)
        return ("sent" if ok else "failed"), r.text[:200]
    except Exception as e: return "failed", str(e)[:200]

DELIVERED = ("sent", "dry_run")   # dry_run = 未配置机器人、已写入 outbox，视为已送达（不会因重试刷屏）

def migrate(c):
    """老库补列（2026-12-15）：预警送达重试、工单缺失跟踪。"""
    have = {r[1] for r in c.execute("pragma table_info(alerts)")}
    for col, typ in (("attempts", "int default 0"), ("next_retry_at", "text"), ("escalated", "int default 0"), ("kind", "text")):
        if col not in have: c.execute(f"alter table alerts add column {col} {typ}")
    have = {r[1] for r in c.execute("pragma table_info(cases)")}
    for col, typ in (("missing_since", "text"), ("missing_syncs", "int default 0")):
        if col not in have: c.execute(f"alter table cases add column {col} {typ}")
    c.commit()

def _later(minutes):
    return (dt.datetime.now().astimezone() + dt.timedelta(minutes=minutes)).isoformat(timespec="seconds")

def deliver(c, aid, md, level, cfg):
    """发送一次并记录结果。失败时按 delivery.backoff_minutes 设定下次可重试时间。"""
    D = RISK.get("delivery") or {}; bo = D.get("backoff_minutes") or [0, 10, 30, 120]
    row = c.execute("select attempts from alerts where alert_id=?", (aid,)).fetchone()
    n = int((row[0] if row else 0) or 0) + 1
    st, err = send_wecom(md, level, cfg)
    ts = now()
    c.execute("update alerts set send_status=?, sent_at=?, error=?, attempts=?, next_retry_at=? where alert_id=?",
              (st, ts if st in DELIVERED else "", err, n, "" if st in DELIVERED else _later(bo[min(n - 1, len(bo) - 1)]), aid))
    return st

def escalate(c, aid, md, level, cfg, why):
    """预警送不出去时的升级通道：备用机器人（escalation_webhook_url）+ outbox 留档，并标记已升级。"""
    url = cfg.get("escalation_webhook_url")
    body = f"【预警送达失败·升级】{why}\n\n" + md
    st = "dry_run"
    if url:
        st, _ = send_wecom(body, level, dict(webhook_url=url, mention_by_level=cfg.get("escalation_mention_by_level", {})))
    open(os.path.join(OUTBOX, f"ESCALATE_{aid}_{dt.datetime.now():%Y%m%d%H%M%S}.md"), "w").write(body)
    c.execute("update alerts set escalated=1 where alert_id=?", (aid,))
    return st

def retry_pending(c, cfg):
    """重试未送达的预警；超过次数或一级预警超时仍未送达则升级。返回 (重试数, 升级数)。"""
    D = RISK.get("delivery") or {}; mx = int(D.get("max_attempts", 4)); l1min = float(D.get("escalate_l1_after_minutes", 15))
    nowts = now(); n_retry = n_esc = 0
    for aid, md, lv, att, nxt, created, esc in c.execute(
            "select alert_id, payload, level, coalesce(attempts,1), coalesce(next_retry_at,''), created_at, coalesce(escalated,0) from alerts where send_status='failed'").fetchall():
        if att < mx and (not nxt or nxt <= nowts):
            n_retry += 1
            if deliver(c, aid, md, int(lv), cfg) in DELIVERED: continue
            att += 1
        age = (pd.Timestamp(nowts) - pd.Timestamp(created)).total_seconds() / 60 if created else 0
        if not esc and (att >= mx or (int(lv) == 1 and age >= l1min)):
            escalate(c, aid, md, int(lv), cfg, f"已尝试{att}次未送达" if att >= mx else f"一级预警{age:.0f}分钟未送达"); n_esc += 1
    c.commit()
    return n_retry, n_esc

def sync(asof):
    c = con(); items = pd.read_sql("select * from items", c); ev = pd.read_sql("select * from events", c); ts = now()
    asof_d = pd.Timestamp(asof); cfg = wecom_cfg(); W = RISK["windows"]
    # 1) 跟踪快照
    prev = pd.read_sql("select * from tracking", c)
    last = prev.sort_values("ts").groupby("event_id").tail(1).set_index("event_id") if len(prev) else pd.DataFrame()
    for e in ev.itertuples():
        c.execute("insert or replace into tracking values(?,?,?,?,?,?,?)", (e.event_id, ts, e.n_items, e.total_engagement, e.platforms, e.last_date, e.risk_level))
    # 2) 先重试上次没送达的预警
    n_retry, n_esc = retry_pending(c, cfg)
    # 3) 新预警：本品牌 L1/L2；新事件或升级或热度增长≥50%/新增条目。“已预警”只认送达成功的记录
    al = pd.read_sql("select event_id, level, send_status, coalesce(attempts,0) attempts from alerts", c)
    ok = al[al.send_status.isin(DELIVERED)]
    sent = ok.groupby("event_id")["level"].agg(lv="max", best="min") if len(ok) else pd.DataFrame(columns=["lv", "best"])
    pending = set(al[(al.send_status == "failed") & (al.attempts < int((RISK.get("delivery") or {}).get("max_attempts", 4)))].event_id)
    n_new = 0; md_all = []
    for e in ev[(ev.brand == "世纪") & (ev.risk_level <= 2)].itertuples():
        if e.event_id in pending: continue          # 有未送达的预警在重试队列里，不重复生成
        ld = pd.to_datetime(e.last_date, errors="coerce")
        window_days = 1 if e.risk_level == 1 else W["cluster_days"]
        initial = len(al) == 0  # 首次运行：回溯近30天作为待办基线，不推送历史
        fresh = ld == ld and ld >= asof_d - pd.Timedelta(days=(W["case_auto_days"] if initial else window_days))
        kind = None
        if e.event_id not in sent.index:
            if fresh: kind = "新预警"
        else:
            if e.risk_level < sent.loc[e.event_id, "best"]: kind = "等级上调"
            elif e.event_id in last.index and (e.n_items > last.loc[e.event_id, "n_items"] or e.total_engagement >= 1.5 * max(1, last.loc[e.event_id, "total_engagement"])): kind = "持续发酵"
        if not kind: continue
        aid = f"A-{e.event_id}-{kind}-L{int(e.risk_level)}" + (f"-{int(e.n_items)}" if kind == "持续发酵" else "")
        if c.execute("select 1 from alerts where alert_id=?", (aid,)).fetchone(): continue
        its = items[items.item_id.isin(str(e.item_ids).split("|"))]
        md = fmt_alert(e._asdict(), its, int(e.risk_level), e.risk_reasons, kind)
        c.execute("insert into alerts(alert_id, event_id, created_at, level, reason, payload, channel, send_status, sent_at, error, attempts, next_retry_at, escalated, kind)"
                  " values(?,?,?,?,?,?,?,?,?,?,0,'',0,?)", (aid, e.event_id, ts, int(e.risk_level), kind, md, "企业微信", "pending", "", "", kind))
        deliver(c, aid, md, int(e.risk_level), cfg)
        md_all.append(md); n_new += 1
    if md_all: open(os.path.join(OUTBOX, f"wecom_{asof}_{dt.datetime.now():%H%M}.md"), "w").write("\n\n---\n\n".join(md_all))
    # 4) 个案专项盯防：新命中推送并建档（负责人取规则 owner）
    n_watch = sync_watch(c, items, cfg, ts)
    # 4b) 热榜命中（TikHub 热榜快照）：世纪品牌/船名上榜立即推送；含风险词按一级
    n_hot = sync_hotlist(c, cfg, ts)
    # 5) 工单建档：本品牌 L1/L2（近365天）与 L3（近30天）
    have = {r[0] for r in c.execute("select event_id from cases")}
    n_case = 0
    for e in ev[ev.brand == "世纪"].itertuples():
        ld = pd.to_datetime(e.last_date, errors="coerce")
        if ld != ld: continue
        horizon = 365 if e.risk_level <= 2 else W["case_auto_days"]
        if ld < asof_d - pd.Timedelta(days=horizon) or e.event_id in have: continue
        its = items[items.item_id.isin(str(e.item_ids).split("|"))]
        if relink(c, e, ts): have.add(e.event_id); continue     # 同一批原文换了事件编号：接回原工单，不新建
        snap = its[["item_id", "platform", "source_type", "date", "url", "title", "text", "likes", "comments", "shares", "collects", "views", "rating", "account_type", "ai_verification", "verification_note"]].to_dict("records")
        r0 = its.iloc[0]
        cid = f"C{str(e.first_date or asof).replace('-', '')[:8]}-{e.event_id[-5:]}"
        c.execute("insert into cases(" + CASE_COLS + ") values(" + ",".join("?" * 30) + ")", (cid, e.event_id, ts, ts, int(e.risk_level), e.brand, e.category, e.subtype, e.problem_type, e.ship or "", e.route or "",
            str(r0.get("product") or ""), "|".join(sorted({str(v) for v in its.get("voyage", pd.Series(dtype=str)).dropna() if str(v) not in ("", "nan", "None")})), e.platforms, e.rep_url, e.rep_text, e.rep_date,
            json.dumps(snap, ensure_ascii=False, default=str), e.dept, "", "待分配", "待核实", its.ai_verification.mode().iloc[0] if its.ai_verification.notna().any() else "待核实",
            "", "", "", 0, "", "", "系统自动建档"))
        c.execute("insert into case_log(case_id, ts, actor, action, note) values(?,?,?,?,?)", (cid, ts, "系统", "建档", f"{LV[int(e.risk_level)]}；{e.risk_reasons}"))
        n_case += 1
    # 6) 对账：事件在本期数据里暂时找不到时，不自动归档（可能是采集缺口、去重或规则调整），只标“待核对”并提醒人工确认
    n_missing = reconcile(c, set(ev.event_id), ts)
    # 7) 持续跟踪：已有工单写入热度变化与新增投诉
    for cs in c.execute("select case_id, event_id from cases where progress != '已归档'").fetchall():
        h_ = pd.read_sql("select * from tracking where event_id=? order by ts", c, params=(cs[1],))
        if len(h_) >= 2:
            d_items = int(h_.n_items.iloc[-1] - h_.n_items.iloc[-2]); d_eng = h_.total_engagement.iloc[-1] - h_.total_engagement.iloc[-2]
            c.execute("update cases set heat_change=?, new_complaints=new_complaints+?, follow_up=? where case_id=? and coalesce(missing_since,'')=''",
                      (f"互动{d_eng:+.0f}", max(0, d_items), ("用户仍在发声" if d_items > 0 else "未见新增"), cs[0]))
    c.commit(); c.close()
    print(f"alerts={n_new} retried={n_retry} escalated={n_esc} watch={n_watch} hotlist={n_hot} new_cases={n_case} missing_events={n_missing}")

CASE_COLS = ("case_id, event_id, created_at, updated_at, risk_level, brand, category, subtype, problem_type, ship, route, product, voyage, platforms, rep_url, rep_text, rep_date,"
             " snapshot, dept, owner, progress, verification, ai_verification, measures, follow_up, heat_change, new_complaints, result, archived_at, origin")

def _case_items(snapshot):
    try: return {str(r.get("item_id")) for r in json.loads(snapshot or "[]")}
    except Exception: return set()

def relink(c, e, ts):
    """新事件与某个“待核对”工单的原文有重叠 → 把工单接到新事件编号上，留痕。"""
    new_items = set(str(e.item_ids).split("|"))
    for cid, eid, snap in c.execute("select case_id, event_id, snapshot from cases where progress != '已归档' and coalesce(missing_since,'')!=''").fetchall():
        if _case_items(snap) & new_items:
            c.execute("update cases set event_id=?, missing_since='', missing_syncs=0, updated_at=? where case_id=?", (e.event_id, ts, cid))
            c.execute("insert into case_log(case_id, ts, actor, action, note) values(?,?,?,?,?)", (cid, ts, "系统", "事件重新归并", f"原事件 {eid} → {e.event_id}（原文重叠）"))
            return True
    return False

def reconcile(c, live, ts):
    remind = int((RISK.get("case_reconcile") or {}).get("remind_after_syncs", 3)); n = 0
    for cid, eid, ms, k in c.execute("select case_id, event_id, coalesce(missing_since,''), coalesce(missing_syncs,0) from cases where progress != '已归档' and origin='系统自动建档'").fetchall():
        if eid in live:
            if ms:
                c.execute("update cases set missing_since='', missing_syncs=0, follow_up='事件重新出现', updated_at=? where case_id=?", (ts, cid))
                c.execute("insert into case_log(case_id, ts, actor, action, note) values(?,?,?,?,?)", (cid, ts, "系统", "事件恢复", "事件重新出现在本期数据中"))
            continue
        n += 1
        c.execute("update cases set missing_since=?, missing_syncs=?, follow_up=?, updated_at=? where case_id=?",
                  (ms or ts, k + 1, "事件暂未出现在本期数据中（采集缺口/去重/规则调整），待核对；未自动归档", ts, cid))
        if not ms or k + 1 == remind:
            c.execute("insert into case_log(case_id, ts, actor, action, note) values(?,?,?,?,?)", (cid, ts, "系统", "待核对",
                      f"对应事件 {eid} 本期未出现（第{k + 1}次）。确认不成立请用 archive --result 写明撤销原因；数据恢复后会自动解除"))
    return n

def sync_watch(c, items, cfg, ts):
    """专项盯防新命中：推送（送达后才标记已通知）并以“专项盯防”来源建档，负责人取规则 owner。"""
    if not c.execute("select name from sqlite_master where name='watch_hits'").fetchone(): return 0
    hits = pd.read_sql("select h.*, coalesce(l.notified_at,'') notified_at from watch_hits h left join watch_log l on l.watch_id=h.watch_id and l.item_id=h.item_id", c)
    n = 0
    for h in hits[hits.notified_at == ""].itertuples():
        lv = int(h.level)
        md = "\n".join([f"## <font color=\"warning\">【专项盯防命中】{h.watch_id}｜{LV[lv]}</font>", f"> 命中依据：{h.basis}", f"> 平台/类型：{h.platform}·{h.source_type}｜发布：{h.date}",
                        f"> 负责人：{h.owner}", f"> 原文：[{h.platform}]({h.url}) {h.snippet[:80]}…", "", "<font color=\"comment\">内部资料，勿外传；不在对外材料中出现当事人信息</font>"])
        st, err = send_wecom(md, lv, cfg)
        if st in DELIVERED:
            c.execute("update watch_log set notified_at=? where watch_id=? and item_id=?", (ts, h.watch_id, h.item_id)); n += 1
        eid = f"W:{h.watch_id}:{h.item_id}"
        if not c.execute("select 1 from cases where event_id=?", (eid,)).fetchone():
            cid = f"W{str(h.date).replace('-', '')[:8]}-{h.item_id[-6:]}"
            c.execute("insert into cases(" + CASE_COLS + ") values(" + ",".join("?" * 30) + ")", (cid, eid, ts, ts, lv, "世纪", "重大风险", "专项盯防", "品牌", "", "", "", "",
                      h.platform, h.url, h.snippet, h.date, "[]", h.owner, "", "待分配", "待核实", "待核实", "", "", "", 0, "", "", "专项盯防"))
            c.execute("insert into case_log(case_id, ts, actor, action, note) values(?,?,?,?,?)", (cid, ts, "系统", "建档", f"专项盯防 {h.watch_id}：{h.basis}"))
    return n

HOT_RISK = re.compile(r"事故|落水|起火|着火|受伤|死亡|遇难|中毒|投诉|维权|曝光|退款|被困|停航|延误|滞留|搁浅|碰撞|翻船|欠薪|处罚|通报")

def sync_hotlist(c, cfg, ts):
    """读 collect.db 的 hotlist_snapshots（collectors/tikhub 写入）：世纪品牌/船名上榜 → 预警（同一词同一天只推一次，送达失败按 alerts 重试）。
    竞品与行业词上榜不预警，进晨报/动态。"""
    p = os.environ.get("CRUISE_COLLECT_DB", os.path.join(S, "data", "collect.db"))
    if not os.path.exists(p): return 0
    h = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    try:
        if not h.execute("select 1 from sqlite_master where name='hotlist_snapshots'").fetchone(): return 0
        since = (dt.datetime.now() - dt.timedelta(hours=6)).isoformat(timespec="seconds")
        hits = pd.read_sql("select platform, board, rank, word, hot_value, url, matched_brand, matched_term, ts from hotlist_snapshots "
                           "where ts>=? and matched_brand='世纪' order by rank", h, params=(since,))
    finally: h.close()
    n = 0
    for r in hits.drop_duplicates(["platform", "word"]).itertuples():
        lv = 1 if HOT_RISK.search(str(r.word)) else 2
        aid = f"H-{r.platform}-{hashlib.md5(str(r.word).encode()).hexdigest()[:10]}-{str(r.ts)[:10]}"
        if c.execute("select 1 from alerts where alert_id=?", (aid,)).fetchone(): continue
        md = "\n".join([f"## <font color=\"warning\">【热榜命中】{LV[lv]}</font>", f"> {r.platform}{r.board or ''} 第 {int(r.rank)} 位：**{r.word}**",
                        f"> 命中词：{r.matched_term}｜热度 {r.hot_value or '—'}｜采集 {str(r.ts)[:16]}", (f"> [查看榜单]({r.url})" if str(r.url or '').startswith('http') else ""),
                        "", "<font color=\"comment\">请品牌部立即核实内容与传播情况；内部资料，勿外传</font>"])
        c.execute("insert into alerts(alert_id, event_id, created_at, level, reason, payload, channel, send_status, sent_at, error, attempts, next_retry_at, escalated, kind)"
                  " values(?,?,?,?,?,?,?,?,?,?,0,'',0,?)", (aid, f"HOT:{r.platform}:{r.word}", ts, lv, "热榜命中", md, "企业微信", "pending", "", "", "热榜命中"))
        deliver(c, aid, md, lv, cfg); n += 1
    return n

def retry_cmd(a):
    c = con(); r = retry_pending(c, wecom_cfg()); c.close(); print(f"retried={r[0]} escalated={r[1]}")

def q_cases(a):
    c = con(); sql = "select case_id, risk_level, progress, verification, dept, owner, category, subtype, problem_type, ship, voyage, platforms, rep_date, substr(rep_text,1,40) as 摘要 from cases where 1=1"; p = []
    for col, v in (("progress", a.status), ("dept", a.dept), ("problem_type", a.type), ("ship", a.ship)):
        if v: sql += f" and {col}=?"; p.append(v)
    if a.voyage: sql += " and voyage like ?"; p.append(f"%{a.voyage}%")
    print(pd.read_sql(sql + " order by risk_level, rep_date desc", c, params=p).to_string(index=False))

def log(c, cid, actor, action, note): c.execute("insert into case_log(case_id, ts, actor, action, note) values(?,?,?,?,?)", (cid, now(), actor or "业务人员", action, note))

def assign(a):
    c = con(); c.execute("update cases set dept=?, owner=?, progress=case when progress='待分配' then '处理中' else progress end, updated_at=? where case_id=?", (a.dept, a.owner or "", now(), a.case_id))
    log(c, a.case_id, a.actor, "分配", f"{a.dept} {a.owner or ''}"); c.commit(); print("ok")

def update(a):
    c = con(); sets, p = [], []
    if a.progress: assert a.progress in PROGRESS, PROGRESS; sets.append("progress=?"); p.append(a.progress)
    if a.verify: assert a.verify in VERIFY, VERIFY; sets.append("verification=?"); p.append(a.verify)
    if a.measures: sets.append("measures=?"); p.append(a.measures)
    sets.append("updated_at=?"); p.append(now())
    c.execute(f"update cases set {', '.join(sets)} where case_id=?", p + [a.case_id])
    log(c, a.case_id, a.actor, "更新", " ".join(x for x in [a.progress and f"进度:{a.progress}", a.verify and f"核实:{a.verify}", a.measures and f"措施:{a.measures}", a.note] if x)); c.commit(); print("ok")

def archive(a):
    if not (a.result or "").strip(): sys.exit("归档必须写明结果或撤销原因（--result）")
    c = con(); c.execute("update cases set progress='已归档', result=?, archived_at=?, updated_at=? where case_id=?", (a.result, now(), now(), a.case_id))
    log(c, a.case_id, a.actor, "归档", a.result); c.commit(); print("ok")

def show(a):
    c = con(); r = pd.read_sql("select * from cases where case_id=?", c, params=(a.case_id,))
    for k, v in r.iloc[0].items():
        if k != "snapshot": print(f"{k}: {v}")
    print(pd.read_sql("select ts, actor, action, note from case_log where case_id=? order by id", c, params=(a.case_id,)).to_string(index=False))

def export(a):
    c = con(); out = os.path.join(S, "reports", f"舆情工单台账_{dt.date.today():%Y%m%d}.xlsx")
    with pd.ExcelWriter(out) as w:
        pd.read_sql("select * from cases", c).drop(columns=["snapshot"]).to_excel(w, sheet_name="工单", index=False)
        pd.read_sql("select * from case_log order by id", c).to_excel(w, sheet_name="处理记录", index=False)
        pd.read_sql("select alert_id, event_id, created_at, level, reason, channel, send_status, attempts, escalated, error from alerts", c).to_excel(w, sheet_name="预警记录", index=False)
    print(out)

def test_wecom(a):
    cfg = wecom_cfg(); print(send_wecom("**世纪游轮舆情监测**：企业微信推送测试消息（内部资料）", 2, cfg))

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); sp = ap.add_subparsers(dest="cmd", required=True)
    x = sp.add_parser("sync"); x.add_argument("--asof", default=dt.date.today().isoformat())
    x = sp.add_parser("cases"); [x.add_argument(f"--{k}") for k in ("status", "dept", "type", "ship", "voyage")]
    x = sp.add_parser("show"); x.add_argument("case_id")
    x = sp.add_parser("assign"); x.add_argument("case_id"); x.add_argument("--dept", required=True); x.add_argument("--owner"); x.add_argument("--actor")
    x = sp.add_parser("update"); x.add_argument("case_id"); [x.add_argument(f"--{k}") for k in ("progress", "verify", "measures", "note", "actor")]
    x = sp.add_parser("archive"); x.add_argument("case_id"); x.add_argument("--result", required=True); x.add_argument("--actor")
    sp.add_parser("export"); sp.add_parser("test-wecom"); sp.add_parser("retry")
    a = ap.parse_args()
    {"sync": lambda a: sync(a.asof), "cases": q_cases, "show": show, "assign": assign, "update": update, "archive": archive, "export": export, "test-wecom": test_wecom, "retry": retry_cmd}[a.cmd](a)
