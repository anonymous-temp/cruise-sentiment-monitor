"""采集编排：分层关键词搜索 + 一级评论、热榜、传播追踪、官方账号发现/抓取。每个平台一条台账（TikHub·抖音 …）。

台账状态（collectors/ota/store.py 的 finish_run）：ok_new（有新增/更新）/ ok_no_new（成功但无新增）/ partial（预算到顶或部分查询失败）/ error。
台账 detail 里写本平台本次花费（spend_usd）与调用次数。
"""
from __future__ import annotations

import datetime as dt
import os
import re
import sqlite3
from typing import Callable, Optional

import yaml

import th_common as C
import th_platforms as PL
import th_plan
from th_client import AuthError, BudgetExhausted, Client, RequestFailed
from th_match import Matcher
from th_store import SocialStore

ACCOUNTS = os.path.join(C.CFG_DIR, "accounts.yaml")
THEME = {"brand": "品牌:{brand}", "ship": "船:{ship}", "risk": "风险", "industry": "行业"}


def _theme(q: dict) -> str:
    return THEME.get(q.get("kind"), "").format(brand=q.get("brand", ""), ship=q.get("ship", "")) or "TikHub"


def _within(p: dict, since: dt.datetime) -> Optional[bool]:
    t = C.iso_to_dt(p.get("publish_time") or "")
    return None if t is None else t >= since


# ================================================================ 账号表
def load_accounts(path: Optional[str] = None) -> list[dict]:
    p = path or os.environ.get("CRUISE_TIKHUB_ACCOUNTS") or ACCOUNTS
    return list((C.load_yaml(p).get("accounts") or []))


def active_accounts(accts: list[dict]) -> list[dict]:
    """每个（品牌, 平台）：有人工核验（verified: true）的用核验过的；否则用 auto: true 的第一名。"""
    out, groups = [], {}
    for a in accts:
        groups.setdefault((a.get("brand"), a.get("platform")), []).append(a)
    for _, g in groups.items():
        ver = [a for a in g if a.get("verified") is True]
        if ver:
            out += ver
        else:
            auto = [a for a in g if a.get("auto") and not a.get("disabled")]      # verified: false = 尚未人工核验；人工否决用 disabled: true
            if auto:
                out.append(sorted(auto, key=lambda a: -float(a.get("score") or 0))[0])
    return [a for a in out if not a.get("disabled")]


def official_ids(accts: list[dict]) -> dict:
    return {(a["platform"], str(a["id"])): a for a in active_accounts(accts)}


def mark_official(p: dict, acc: dict) -> dict:
    p["account_type"] = "官方"
    p["author_name"] = acc.get("name", "") or p.get("author_name", "")
    p["author_verified"] = acc.get("verify_label", "") or p.get("author_verified", "")
    p["brand_hint"] = acc.get("brand", "")
    p.setdefault("extra", {})["official_account"] = acc.get("id")
    return p


# ================================================================ 搜索 + 评论
class Runner:
    def __init__(self, client: Client, store: SocialStore, st: Optional[dict] = None, matcher: Optional[Matcher] = None,
                 log: Callable[[str], None] = print, accounts: Optional[list] = None):
        self.client, self.store = client, store
        self.st = st if st is not None else C.settings()
        self.m = matcher or Matcher(st=self.st)
        self.log = log
        self.official = official_ids(accounts if accounts is not None else load_accounts())

    # ------------------------------------------------------------ 分层搜索
    def run_tier(self, tier: str, platforms: list[str], since_hours: Optional[float] = None, plan: Optional[dict] = None,
                 force: bool = False, limit_queries: int = 0, export: bool = True, out_dir: Optional[str] = None,
                 retry_failed_after: float = 0) -> dict:
        """retry_failed_after > 0：本轮有查询失败（如小红书搜索偶发整段 HTTP 400“请重试”，不扣费）的平台，等这么多秒后只重跑失败的查询一次。
        搜索轮询每天只有两次（2026-12-16 起），一次失败就是 12 小时以上的空档，所以当场补一次。"""
        plan = plan or th_plan.load_plan()
        tiers_cfg = self.st.get("tiers") or {}
        tnum = 1 if tier == "all" else int(tier)
        tc = tiers_cfg.get(tnum) or tiers_cfg.get(str(tnum)) or {}
        since_h = float(since_hours or tc.get("since_hours") or 48)
        max_pages = int(tc.get("max_pages") or 1)
        sel = th_plan.select(plan, tier, platforms, self.st, last_ok=self.store.query_last_ok, force=force, limit_per_platform=limit_queries)
        result = dict(tier=tier, since_hours=since_h, platforms={}, budget_stopped=False)
        stop = False
        for pf in platforms:
            qs = sel.get(pf) or []
            if not qs:
                result["platforms"][pf] = dict(status="skipped", note="没有到期的查询")
                continue
            if stop:
                rid = self.store.start_run(C.LEDGER[pf], "", "")
                self.store.finish_run(rid, "partial", len(qs), "预算已到上限，本平台未执行", dict(tier=tier, spend_usd=0))
                result["platforms"][pf] = dict(status="partial", note="预算已到上限")
                continue
            r = self._platform(pf, qs, since_h, max_pages, tier, export, out_dir)
            result["platforms"][pf] = r
            if r.get("budget_stopped"):
                stop = True
                result["budget_stopped"] = True
        failed = {pf: [q for q in (sel.get(pf) or []) if q["q"] in set(r.get("failed_queries") or [])]
                  for pf, r in result["platforms"].items() if r.get("failed_queries") and not r.get("budget_stopped")}
        if retry_failed_after > 0 and failed and not stop:
            self.log(f"{retry_failed_after:g} 秒后重试失败的查询：" + "；".join(f"{C.NAME[pf]} {len(v)} 个" for pf, v in failed.items()))
            self.client.sleep(retry_failed_after)
            for pf, qs in failed.items():
                r2 = self._platform(pf, qs, since_h, max_pages, tier, export, out_dir)
                result["platforms"][pf]["retry"] = r2
                if r2.get("budget_stopped"):
                    result["budget_stopped"] = True
                    stop = True
                    break
        pgy_cfg = self.st.get("xhs_pgy_fallback") or {}
        xhs_res = result["platforms"].get("xhs")
        if (pgy_cfg.get("enabled", True) and "xhs" in platforms and isinstance(xhs_res, dict)
                and not stop and not result.get("budget_stopped")):
            retried = isinstance(xhs_res.get("retry"), dict)
            last_xhs = xhs_res["retry"] if retried else xhs_res
            last_qs = failed.get("xhs") if retried else (sel.get("xhs") or [])
            if (last_qs and not last_xhs.get("budget_stopped") and last_xhs.get("status") != "auth_expired"
                    and last_xhs.get("posts", 0) == 0 and last_xhs.get("request_failed", 0) > 0
                    and len(last_xhs.get("failed_queries") or []) >= len(last_qs)):
                fb = self._xhs_pgy_fallback(sel.get("xhs") or last_qs, since_h, tier, export, out_dir)
                if fb.get("budget_stopped"):
                    result["budget_stopped"] = True
                xhs_res.update(
                    status=fb["status"],
                    fallback="pgy",
                    fallback_posts=fb["posts"],
                    fallback_comments=fb["comments"],
                    posts=fb["posts"],
                    new=fb["new"],
                    updated=fb["updated"],
                    comments=fb["comments"],
                    comment_posts=fb["comment_posts"],
                    detail_fetched=fb["detail_fetched"],
                    spend_usd=round(float(xhs_res.get("spend_usd") or 0) + float(fb.get("spend_usd") or 0), 4),
                    budget_stopped=fb["budget_stopped"],
                )
                if "csv" in fb:
                    xhs_res.update(csv=fb["csv"], csv_rows=fb["csv_rows"])
        result["spend"] = self.client.summary()
        return result

    def _platform(self, pf: str, qs: list[dict], since_h: float, max_pages: int, tier: str, export: bool, out_dir: Optional[str]) -> dict:
        now = C.now()
        since = now - dt.timedelta(hours=since_h)
        rid = self.store.start_run(C.LEDGER[pf], since.isoformat(timespec="seconds"), now.isoformat(timespec="seconds"))
        self.client.run_id = rid
        spent0, calls0 = self.client.spent, self.client.calls
        run_posts: dict[str, dict] = {}
        self.irrelevant = 0
        err, fails, req_fails, budget_stopped, auth = "", 0, 0, False, False
        failed_q: list[str] = []
        stats = dict(new=0, updated=0, posts=0, comments=0, comment_posts=0, older_dropped=0)
        for q in qs:
            try:
                got, dropped = self._search_query(pf, q, since, since_h, max_pages)
            except BudgetExhausted as e:
                err, budget_stopped = str(e), True
                break
            except AuthError as e:
                err, auth = str(e), True
                break
            except Exception as e:      # 单个查询失败不影响其他查询
                fails += 1
                if isinstance(e, RequestFailed):
                    req_fails += 1
                failed_q.append(q["q"])
                err = f"{q['q']}: {type(e).__name__}: {str(e)[:200]}"
                self.store.object_result(rid, C.LEDGER[pf], f"q:{q['q']}", q.get("brand", ""), "error", 0, 0, 0, note=err)
                self.store.query_done(pf, q["q"], False, 0)
                self.log(f"  [{pf}] 查询失败 {err}")
                if fails >= 3 and fails == qs.index(q) + 1:      # 前三个查询全部失败：接口/参数大概率整体出问题，停止本平台
                    failed_q += [x["q"] for x in qs[qs.index(q) + 1:]]   # 没跑到的也算失败，重试时一起补
                    break
                continue
            for p in got:
                p["queries"] = q["q"]
                p["themes"] = _theme(q)
                p["tiers"] = f"tier{q['tier']}"
                acc = self.official.get((pf, str((p.get("extra") or {}).get("author_id", ""))))
                if acc:
                    mark_official(p, acc)
                rel = self.m.relevance(f"{p.get('title', '')} {p.get('text', '')}")
                p["matched"] = "|".join(rel["brands"] + (["风险"] if rel["risk"] else []))
                p["_rel"] = rel
                run_posts.setdefault(p["item_id"], p)
            res = self.store.upsert_items([{k: v for k, v in p.items() if k != "_rel"} for p in got], source="search")
            stats["new"] += res["new"]
            stats["updated"] += res["updated"]
            stats["posts"] += len(got)
            stats["older_dropped"] += dropped
            pubs = sorted(p["publish_time"] for p in got if p.get("publish_time"))
            self.store.object_result(rid, C.LEDGER[pf], f"q:{q['q']}", q.get("brand", ""), "ok", len(got), res["new"], res["updated"],
                                     pubs[0] if pubs else "", pubs[-1] if pubs else "", f"窗口外丢弃 {dropped}；无关累计 {self.irrelevant}")
            self.store.query_done(pf, q["q"], True, res["new"], pubs[-1] if pubs else "")
        if not (budget_stopped or auth):
            try:
                c = self._comments(pf, list(run_posts.values()))
                stats["comments"] += c["comments"]
                stats["comment_posts"] += c["posts"]
                stats["new"] += c["new"]
                if pf == "wechat_mp":
                    stats["mp_stats"] = self._mp_stats(list(run_posts.values()))
            except BudgetExhausted as e:
                err, budget_stopped = str(e), True
        spend = round(self.client.spent - spent0, 4)
        stats["irrelevant_dropped"] = self.irrelevant
        detail = dict(tier=tier, spend_usd=spend, calls=self.client.calls - calls0, queries=len(qs), since_hours=since_h, **stats)
        if auth:
            st_ = "auth_expired"
        elif budget_stopped:
            st_ = "partial"
        elif fails and fails >= len(qs):
            st_ = "error"
        else:
            st_ = "ok"          # finish_run 自动判 ok_new / ok_no_new / partial（有查询失败时 done<expected → partial）
        led = self.store.finish_run(rid, st_, len(qs), err, detail)
        out = dict(status=led["status"], spend_usd=spend, **stats, budget_stopped=budget_stopped, error=err[:200], failed_queries=failed_q,
                   request_failed=req_fails)
        if export:
            path, n = self.store.export_ext(pf, out_dir)
            out.update(csv=path, csv_rows=n)
        self.log(f"[{C.NAME[pf]}] {led['status']} 查询{len(qs)} 帖{stats['posts']} 新{stats['new']} 评论{stats['comments']} 花费${spend}")
        return out

    def _xhs_pgy_fallback(self, qs: list[dict], since_h: float, tier: str, export: bool, out_dir: Optional[str]) -> dict:
        """小红书 app_v2 搜索全失败时的蒲公英兜底：内容广场热门笔记 + 新笔记详情补全 + 本品牌/风险帖评论。"""
        cfg = self.st.get("xhs_pgy_fallback") or {}
        words_per_call = max(1, int(cfg.get("words_per_call", 5)))
        max_pages = max(1, int(cfg.get("max_pages", 3)))
        page_size = max(1, int(cfg.get("page_size", 34)))
        date_range = max(1, int(cfg.get("date_range", 7)))
        biz_type = int(cfg.get("biz_type", 1))
        max_detail = max(0, int(cfg.get("max_detail_per_run", 20)))
        cs = self.st.get("comments") or {}
        max_comments = max(0, int(cfg.get("max_comments_per_run", cs.get("max_posts_per_platform_run", 6))))
        min_c = int(cs.get("min_post_comments", 1))

        tw = (cfg.get("tier_keywords") or {}).get(str(tier))
        batches = [[w] for w in tw] if tw else _pgy_search_batches(qs, words_per_call)[:max(1, int(cfg.get("max_keywords", 10)))]
        now = C.now()
        since = now - dt.timedelta(hours=since_h)
        rid = self.store.start_run(C.LEDGER["xhs"], since.isoformat(timespec="seconds"), now.isoformat(timespec="seconds"))
        self.client.run_id = rid
        spent0, calls0 = self.client.spent, self.client.calls
        collected: dict[str, dict] = {}
        err, fails, budget_stopped, auth = "", 0, False, False
        stats = dict(new=0, updated=0, posts=0, comments=0, comment_posts=0, older_dropped=0, irrelevant_dropped=0, detail_fetched=0)

        self.log(f"[小红书] 常规搜索全部失败，切换蒲公英兜底（{len(batches)} 批，最多 {max_pages} 页/批）")
        batch_items: list[tuple[str, list[str]]] = []
        for batch in batches:
            sw = ",".join(batch)
            b_iids: list[str] = []
            try:
                for page_num in range(1, max_pages + 1):
                    posts, has_more = PL.pgy_content_square(
                        self.client, sw, page_num=page_num, page_size=page_size, date_range=date_range, biz_type=biz_type
                    )
                    for p in posts:
                        if _within(p, since) is False:
                            stats["older_dropped"] += 1
                            continue
                        txt_l = f"{p.get('title', '')} {p.get('text', '')}".lower()
                        rel = self.m.relevance(txt_l)
                        if not any(w.lower() in txt_l for w in batch) and not (rel["brands"] or rel["cruise"]):
                            stats["irrelevant_dropped"] += 1
                            continue
                        p["queries"] = sw
                        p["themes"] = f"pgy:tier{tier}"
                        p["tiers"] = f"tier{tier}"
                        p.setdefault("extra", {}).update(channel="tikhub_pgy", fallback="pgy")
                        acc = self.official.get(("xhs", str((p.get("extra") or {}).get("author_id", ""))))
                        if acc:
                            mark_official(p, acc)
                        p["matched"] = "|".join(rel["brands"] + (["风险"] if rel["risk"] else []))
                        p["_rel"] = rel
                        if p["item_id"] not in collected:
                            collected[p["item_id"]] = p
                            b_iids.append(p["item_id"])
                    if not has_more or not posts:
                        break
                batch_items.append((sw, b_iids))
            except BudgetExhausted as e:
                err, budget_stopped = str(e), True
                break
            except AuthError as e:
                err, auth = str(e), True
                break
            except Exception as e:
                fails += 1
                err = f"pgy:{sw}: {type(e).__name__}: {str(e)[:200]}"
                self.store.object_result(rid, C.LEDGER["xhs"], f"pgy:{sw}", "", "error", 0, 0, 0, note=err)
                self.log(f"  [xhs/pgy] 内容广场失败 {err}")
                continue

        # 新出现的笔记补查详情（正文 + 发布时间 + 互动数）
        if not (budget_stopped or auth) and max_detail > 0:
            for iid, p in list(collected.items()):
                if stats["detail_fetched"] >= max_detail:
                    break
                if self.store.get("xhs", iid) is not None:
                    continue
                try:
                    d = PL.pgy_note_detail(self.client, p["native_id"])
                except BudgetExhausted as e:
                    err, budget_stopped = str(e), True
                    break
                except AuthError as e:
                    err, auth = str(e), True
                    break
                except Exception as e:
                    self.log(f"  [xhs/pgy] 详情失败 {p['native_id']}: {str(e)[:120]}")
                    continue
                stats["detail_fetched"] += 1
                if d:
                    title = d.get("title") or p.get("title") or ""
                    text = d.get("text") or p.get("text") or ""
                    p["title"] = title if title != text else ""
                    p["text"] = text or title
                    if d.get("publish_time"):
                        p["publish_time"] = d["publish_time"]
                    for k in ("likes", "comments", "shares", "collects", "views"):
                        p[k] = max(int(p.get(k) or 0), int(d.get(k) or 0))
                    if not p.get("author_hash") and d.get("author_hash"):
                        p["author_hash"] = d["author_hash"]
                    if not p.get("author_followers") and d.get("author_followers"):
                        p["author_followers"] = d["author_followers"]
                    rel = self.m.relevance(f"{p.get('title', '')} {p.get('text', '')}")
                    p["matched"] = "|".join(rel["brands"] + (["风险"] if rel["risk"] else []))
                    p["_rel"] = rel

        for sw, b_iids in batch_items:
            b_posts = [collected[i] for i in b_iids if i in collected]
            res = self.store.upsert_items([{k: v for k, v in p.items() if k != "_rel"} for p in b_posts], source="pgy") if b_posts else dict(new=0, updated=0, same=0)
            stats["new"] += res["new"]
            stats["updated"] += res["updated"]
            stats["posts"] += len(b_posts)
            pubs = sorted(p["publish_time"] for p in b_posts if p.get("publish_time"))
            self.store.object_result(rid, C.LEDGER["xhs"], f"pgy:{sw}", "", "ok", len(b_posts), res["new"], res["updated"],
                                     pubs[0] if pubs else "", pubs[-1] if pubs else "", "pgy_content_square")
        posts_list = list(collected.values())

        # 命中本品牌或风险词的笔记拉取蒲公英精选评论
        if not (budget_stopped or auth) and max_comments > 0 and posts_list:
            cands = []
            for p in posts_list:
                rel = p.get("_rel") or self.m.relevance(f"{p.get('title', '')} {p.get('text', '')}")
                if not (rel["self"] or rel["risk"]):
                    continue
                if int(p.get("comments") or 0) < min_c:
                    continue
                if not self._comment_due(p):
                    continue
                cands.append((not rel["self"], not rel["risk"], -int(p.get("comments") or 0), p))
            cands.sort(key=lambda x: x[:3])
            for *_, p in cands[:max_comments]:
                try:
                    cm = PL.pgy_note_comments(self.client, p)
                except BudgetExhausted as e:
                    err, budget_stopped = str(e), True
                    break
                except AuthError as e:
                    err, auth = str(e), True
                    break
                except Exception as e:
                    self.log(f"  [xhs/pgy] 评论失败 {p['native_id']}: {str(e)[:120]}")
                    continue
                for c in cm:
                    c["queries"], c["themes"], c["tiers"] = p.get("queries", ""), p.get("themes", ""), p.get("tiers", "")
                    acc = self.official.get(("xhs", str((c.get("extra") or {}).get("author_id", ""))))
                    if acc:
                        mark_official(c, acc)
                cres = self.store.upsert_items(cm, source="pgy_comments")
                self.store.mark_comments_fetched("xhs", p["item_id"], int(p.get("comments") or len(cm)))
                stats["comment_posts"] += 1
                stats["comments"] += len(cm)
                stats["new"] += cres["new"]

        spend = round(self.client.spent - spent0, 4)
        detail = dict(tier=tier, fallback="pgy", fallback_posts=stats["posts"], spend_usd=spend, calls=self.client.calls - calls0,
                      batches=len(batches), since_hours=since_h, **stats)
        if auth:
            st_ = "auth_expired"
        elif budget_stopped:
            st_ = "partial"
        elif fails and fails >= len(batches) and stats["posts"] == 0:
            st_ = "error"
        else:
            st_ = "ok"
        led = self.store.finish_run(rid, st_, len(batches), err, detail)
        out = dict(status=led["status"], fallback="pgy", fallback_posts=stats["posts"], spend_usd=spend, **stats,
                   budget_stopped=budget_stopped, error=err[:200])
        if export:
            path, n = self.store.export_ext("xhs", out_dir)
            out.update(csv=path, csv_rows=n)
        self.log(f"[小红书·蒲公英兜底] {led['status']} 批{len(batches)} 帖{stats['posts']} 详情{stats['detail_fetched']} 新{stats['new']} 评论{stats['comments']} 花费${spend}")
        return out

    def on_topic(self, q: str, p: dict) -> bool:
        """搜索结果相关性：含查询词（任一分词）、或命中监测品牌/船名、或有游轮语境。
        微博高级搜索在结果少时会混入无关的热门微博（实测 2026-12-15），这里过滤掉。"""
        t = f"{p.get('title', '')} {p.get('text', '')}".lower()
        toks = [x.lower() for x in q.split() if len(x) >= 2]
        if toks and toks[0] in t:
            return True
        rel = p.get("_rel") or self.m.relevance(t)
        return bool(rel["brands"]) or bool(rel["cruise"])

    def _search_query(self, pf: str, q: dict, since: dt.datetime, since_h: float, max_pages: int) -> tuple[list, int]:
        fn = PL.SEARCH[pf]
        state, got, dropped = None, [], 0
        for page in range(max_pages):
            posts, nxt = fn(self.client, q["q"], since_h, state)
            fresh = []
            for p in posts:
                w = _within(p, since)
                if w is False:
                    dropped += 1
                elif not self.on_topic(q["q"], p):
                    self.irrelevant += 1
                else:
                    fresh.append(p)
            got += fresh
            # 增量：本页没有窗口内结果（按时间倒序的接口说明已翻过窗口），或没有下一页 → 停
            if not nxt or (posts and not fresh):
                break
            state = nxt
        return got, dropped

    # ------------------------------------------------------------ 评论
    def _comment_due(self, p: dict) -> bool:
        cs = self.st.get("comments") or {}
        row = self.store.get(p["platform"], p["item_id"])
        if row is None or not row["comments_fetched_at"]:
            return True
        last = C.iso_to_dt(row["comments_fetched_at"])
        if last is None or C.now() - last >= dt.timedelta(hours=float(cs.get("refetch_hours", 24))):
            return True
        prev = int(row["comments_fetched_count"] or 0)
        return int(row["comments"] or 0) >= max(prev + 5, prev * float(cs.get("regrow_ratio", 1.3)))

    def _comments(self, pf: str, posts: list[dict]) -> dict:
        cs = self.st.get("comments") or {}
        cap = int(cs.get(f"{pf}_max", cs.get("max_posts_per_platform_run", 6)))
        min_c = int(cs.get("min_post_comments", 1))
        cands = []
        for p in posts:
            rel = p.get("_rel") or self.m.relevance(f"{p.get('title', '')} {p.get('text', '')}")
            if not rel["worth"]:
                continue
            known = pf not in ("wechat_channels", "wechat_mp", "weibo")      # 这几个平台的搜索结果不给（或恒为 0）评论数
            if known and int(p.get("comments") or 0) < min_c:
                continue
            if not self._comment_due(p):
                continue
            cands.append((not rel["self"], not rel["risk"], -int(p.get("comments") or 0), p))
        cands.sort(key=lambda x: x[:3])
        out = dict(posts=0, comments=0, new=0)
        for *_, p in cands[:cap]:
            if pf == "wechat_channels":
                if not self.client.can_afford(PL.EP[pf]["detail"], 2):
                    raise BudgetExhausted("预算不足以查视频号详情+评论")
                try:
                    d = PL.wxch_detail(self.client, p)
                except RequestFailed as e:
                    self.log(f"  [视频号] 详情失败 {str(e)[:120]}")
                    continue
                p.setdefault("extra", {})["object_id"] = d["object_id"]
                for k in ("likes", "comments", "shares", "collects", "views"):
                    if d.get(k) is not None:
                        p[k] = C.to_int(d[k])
                p["url"] = p.get("url") or ""
                self.store.upsert_items([{k: v for k, v in p.items() if k != "_rel"}], source="detail")
                if not d["object_id"] or C.to_int(d.get("comments")) < min_c:
                    self.store.mark_comments_fetched(pf, p["item_id"], 0)
                    continue
            try:
                cm = PL.COMMENTS[pf](self.client, p)
            except BudgetExhausted:
                raise
            except Exception as e:
                self.log(f"  [{pf}] 评论失败 {p['native_id']}: {str(e)[:120]}")
                continue
            for c in cm:
                c["queries"], c["themes"], c["tiers"] = p.get("queries", ""), p.get("themes", ""), p.get("tiers", "")
                acc = self.official.get((pf, str((c.get("extra") or {}).get("author_id", ""))))
                if acc:
                    mark_official(c, acc)
            res = self.store.upsert_items(cm, source="comments")
            self.store.mark_comments_fetched(pf, p["item_id"], int(p.get("comments") or len(cm)))
            out["posts"] += 1
            out["comments"] += len(cm)
            out["new"] += res["new"]
        return out

    def _mp_stats(self, posts: list[dict]) -> int:
        """命中品牌/风险的公众号文章补查阅读/点赞/在看/分享（0.01 美元/篇，限量）。"""
        cap = int((self.st.get("wechat_mp_stats") or {}).get("max_articles_per_run", 4))
        n = 0
        for p in sorted(posts, key=lambda p: (not (p.get("_rel") or {}).get("self"), not (p.get("_rel") or {}).get("risk"))):
            if n >= cap:
                break
            if not (p.get("_rel") or {}).get("worth") or not p.get("url"):
                continue
            row = self.store.get("wechat_mp", p["item_id"])
            if row is not None and int(row["views"] or 0) > 0 and row["last_engagement_at"] and \
                    C.now() - (C.iso_to_dt(row["last_engagement_at"]) or C.now()) < dt.timedelta(hours=24):
                continue
            try:
                s = PL.wxmp_stats(self.client, p["url"])
            except BudgetExhausted:
                raise
            except Exception as e:
                self.log(f"  [公众号] 阅读数失败 {str(e)[:120]}")
                continue
            self.store.record_engagement("wechat_mp", p["item_id"], s, source="mp_stats")
            n += 1
        return n

    # ================================================================ 热榜
    def hotlist(self) -> dict:
        ts = C.now_iso()
        rid = self.store.start_run(C.LEDGER["hotlist"], ts, ts)
        self.client.run_id = rid
        spent0 = self.client.spent
        rows_all, hits, err, budget = [], [], "", False
        for (pf, board), (meth, path, params) in PL.HOT.items():
            key = f"{pf}:{board}"
            try:
                j = self.client.get(path, params) if meth == "GET" else self.client.post(path, params)
                rows = PL.parse_hotlist(pf, board, j)
            except BudgetExhausted as e:
                err, budget = str(e), True
                break
            except Exception as e:
                err = f"{key}: {type(e).__name__}: {str(e)[:150]}"
                self.store.object_result(rid, C.LEDGER["hotlist"], key, "", "error", 0, 0, 0, note=err)
                continue
            snap = []
            for r in rows:
                mb, mt = self.m.hot(r["word"])
                snap.append(dict(ts=ts, platform=pf, board=board, rank=r["rank"], word=r["word"], hot_value=r.get("hot_value"), url=r.get("url", ""),
                                 matched_brand=mb, matched_term=mt))
            self.store.save_hotlist(snap)
            rows_all += snap
            h = [x for x in snap if x["matched_brand"]]
            hits += h
            self.store.object_result(rid, C.LEDGER["hotlist"], key, "", "ok", len(snap), len(h), 0, note=f"命中 {len(h)}")
        spend = round(self.client.spent - spent0, 4)
        led = self.store.finish_run(rid, "partial" if budget else "ok", len(PL.HOT), err,
                                    dict(spend_usd=spend, rows=len(rows_all), hits=[f"{x['platform']}/{x['board']}#{x['rank']} {x['word']}" for x in hits][:30]))
        self.log(f"[热榜] {led['status']} 词条{len(rows_all)} 命中{len(hits)} 花费${spend}")
        return dict(status=led["status"], rows=len(rows_all), hits=hits, spend_usd=spend)

    # ================================================================ 传播追踪
    def track(self, targets: Optional[list[str]] = None, sentinel_db: Optional[str] = None, export: bool = True, out_dir: Optional[str] = None) -> dict:
        tc = self.st.get("track") or {}
        items = resolve_track_targets(self.store, targets, sentinel_db or C.SENTINEL_DB, tc)
        ts = C.now_iso()
        rid = self.store.start_run(C.LEDGER["track"], ts, ts)
        self.client.run_id = rid
        spent0 = self.client.spent
        by_pf: dict[str, list] = {}
        skipped = []
        min_gap = dt.timedelta(hours=float(tc.get("min_interval_hours", 1.5)))
        for it in items[: int(tc.get("max_items", 60))]:
            if it["platform"] not in ("douyin", "kuaishou", "weibo", "bilibili", "wechat_mp", "xhs"):
                skipped.append((it, "平台无低价刷新接口"))
                continue
            if it["platform"] == "xhs" and int(it.get("risk_level") or 9) > int(tc.get("xhs_max_risk_level", 1)):
                skipped.append((it, "小红书只追一级事件"))
                continue
            last = C.iso_to_dt(it.get("last_engagement_at") or "")
            if last is not None and C.now() - last < min_gap and not it.get("force"):
                skipped.append((it, "刚刷新过"))
                continue
            by_pf.setdefault(it["platform"], []).append(it)
        done, err, budget = 0, "", False
        touched = set()
        for pf, lst in by_pf.items():
            natives = [x["native_id"] for x in lst]
            urls = {x["native_id"]: x.get("url", "") for x in lst}
            try:
                stats = PL.track_stats(self.client, pf, natives, urls)
            except BudgetExhausted as e:
                err, budget = str(e), True
                break
            except Exception as e:
                err = f"{pf}: {type(e).__name__}: {str(e)[:150]}"
                self.store.object_result(rid, C.LEDGER["track"], f"{pf}", "", "error", 0, 0, 0, note=err)
                continue
            n = 0
            for x in lst:
                s = stats.get(x["native_id"])
                if s and self.store.record_engagement(pf, x["item_id"], s, source="track"):
                    n += 1
                    touched.add(pf)
            done += n
            self.store.object_result(rid, C.LEDGER["track"], pf, "", "ok", len(lst), 0, n, note=f"刷新 {n}/{len(lst)}")
        spend = round(self.client.spent - spent0, 4)
        led = self.store.finish_run(rid, "partial" if budget else "ok", len(by_pf), err,
                                    dict(spend_usd=spend, targets=len(items), refreshed=done, skipped=len(skipped)))
        if export:
            for pf in touched:
                self.store.export_ext(pf, out_dir)
        self.log(f"[传播追踪] {led['status']} 目标{len(items)} 刷新{done} 跳过{len(skipped)} 花费${spend}")
        return dict(status=led["status"], targets=len(items), refreshed=done, skipped=[(s[0]["item_id"], s[1]) for s in skipped], spend_usd=spend)

    # ================================================================ 官方账号
    def accounts_discover(self, brands: Optional[list[str]] = None, platforms: Optional[list[str]] = None, path: Optional[str] = None,
                          ent: Optional[dict] = None) -> dict:
        ac = self.st.get("accounts") or {}
        ent = ent if ent is not None else C.entities()
        plats = platforms or ac.get("discover_platforms") or ["douyin", "weibo", "xhs", "kuaishou", "bilibili", "wechat"]
        ts = C.now_iso()
        rid = self.store.start_run(C.LEDGER["accounts_discover"], ts, ts)
        self.client.run_id = rid
        spent0 = self.client.spent
        found, err, budget = [], "", False
        for b, bd in (ent.get("brands") or {}).items():
            if brands and b not in brands:
                continue
            kw = brand_keyword(b, bd, ent, self.st)
            for pk in plats:
                try:
                    cands = PL.discover_users(self.client, pk, kw, int(ac.get("profile_checks", 3)))
                except BudgetExhausted as e:
                    err, budget = str(e), True
                    break
                except Exception as e:
                    err = f"{b}/{pk}: {type(e).__name__}: {str(e)[:150]}"
                    self.store.object_result(rid, C.LEDGER["accounts_discover"], f"{b}:{pk}", b, "error", 0, 0, 0, note=err)
                    continue
                for c in cands:
                    c["brand"], c["query"] = b, kw
                    c["score"] = score_candidate(c, b, bd)
                found += cands
                self.store.object_result(rid, C.LEDGER["accounts_discover"], f"{b}:{pk}", b, "ok", len(cands), 0, 0)
            if budget:
                break
        brands_cfg = ent.get("brands") or {}
        old_accts = load_accounts(path)
        for a in old_accts:                       # 打分规则可能更新过：旧候选按同一规则重算
            if a.get("brand") in brands_cfg:
                a["score"] = score_candidate(dict(a, org=a.get("org_verified")), a["brand"], brands_cfg[a["brand"]])
        found = [c for c in found if c["score"] >= float(ac.get("min_score", 0.2))]
        merged = merge_accounts(old_accts, found, int(ac.get("candidates_per_platform", 5)), float(ac.get("auto_min_score", 0.6)))
        write_accounts(merged, path)
        spend = round(self.client.spent - spent0, 4)
        led = self.store.finish_run(rid, "partial" if budget else "ok", 0, err, dict(spend_usd=spend, candidates=len(found)))
        self.log(f"[官方号发现] {led['status']} 候选{len(found)} 花费${spend} → {path or ACCOUNTS}")
        return dict(status=led["status"], candidates=len(found), accounts=merged, spend_usd=spend)

    def accounts_fetch(self, brands: Optional[list[str]] = None, platforms: Optional[list[str]] = None, path: Optional[str] = None,
                       export: bool = True, out_dir: Optional[str] = None) -> dict:
        ac = self.st.get("accounts") or {}
        since = C.now() - dt.timedelta(days=float(ac.get("posts_since_days", 30)))
        accts = [a for a in active_accounts(load_accounts(path)) if (not brands or a["brand"] in brands) and (not platforms or a["platform"] in platforms)]
        ts = C.now_iso()
        rid = self.store.start_run(C.LEDGER["accounts_fetch"], since.isoformat(timespec="seconds"), ts)
        self.client.run_id = rid
        spent0 = self.client.spent
        n_new, err, budget, touched = 0, "", False, set()
        for a in accts:
            key = f"{a['brand']}:{a['platform']}:{a.get('name', '')}"
            try:
                posts = PL.account_posts(self.client, a["platform"], a)
            except BudgetExhausted as e:
                err, budget = str(e), True
                break
            except Exception as e:
                err = f"{key}: {type(e).__name__}: {str(e)[:150]}"
                self.store.object_result(rid, C.LEDGER["accounts_fetch"], key, a["brand"], "error", 0, 0, 0, note=err)
                continue
            posts = [mark_official(p, a) for p in posts if _within(p, since) is not False]
            for p in posts:
                p["queries"], p["themes"], p["tiers"] = "", f"官方号:{a['brand']}", "accounts"
                p.setdefault("extra", {})["channel"] = "tikhub_official"
            res = self.store.upsert_items(posts, source="accounts")
            n_new += res["new"]
            touched.add(a["platform"])
            self.store.object_result(rid, C.LEDGER["accounts_fetch"], key, a["brand"], "ok", len(posts), res["new"], res["updated"],
                                     note="auto（待人工核验）" if not a.get("verified") else "已核验")
        spend = round(self.client.spent - spent0, 4)
        led = self.store.finish_run(rid, "partial" if budget else "ok", len(accts), err, dict(spend_usd=spend, accounts=len(accts), new=n_new))
        if export:
            for pf in touched:
                self.store.export_ext(pf, out_dir)
        self.log(f"[官方号] {led['status']} 账号{len(accts)} 新帖{n_new} 花费${spend}")
        return dict(status=led["status"], accounts=len(accts), new=n_new, spend_usd=spend)

    # ================================================================ 每日信号：小红书指数 / 联想词 / 微博话题
    def signals(self, keywords: Optional[list[str]] = None, ent: Optional[dict] = None, date: Optional[str] = None) -> dict:
        """每日信号采集：小红书关键词指数（index_daily, provider=xhs_pgy）、小红书/抖音搜索联想词（search_suggest）、微博话题（topic_stats）。"""
        from index_store import IndexStore
        import idx_common

        sig = self.st.get("signals") or {}
        day = date or C.today()
        kw_pairs = signals_keywords(self.st, ent, keywords)
        rid = self.store.start_run(C.LEDGER["signals"], day, day)
        self.client.run_id = rid
        spent0, calls0 = self.client.spent, self.client.calls

        do_xhs_idx = bool(sig.get("xhs_keyword_index", True))
        do_xhs_sug = bool(sig.get("xhs_search_suggest", True))
        do_dy_sug = bool(sig.get("douyin_search_suggest", True))
        do_wb_topic = bool(sig.get("weibo_topic_search", True))
        wb_pages = max(1, int(sig.get("weibo_topic_pages", 1)))
        method_ver = "tikhub/xhs-pgy@2026-12-17"

        expected = len(kw_pairs) * (int(do_xhs_idx) + int(do_xhs_sug) + int(do_dy_sug) + int(do_wb_topic))
        counts = dict(index_rows=0, index_new=0, index_updated=0, suggest_rows=0, topic_rows=0)
        errors: list[str] = []
        budget_stopped, auth = False, False

        istore = IndexStore(self.store.path)
        try:
            for kw, brand in kw_pairs:
                if do_xhs_idx:
                    raw_rows = []
                    idx_err = ""
                    for fn_name, fn in (("stat", lambda k=kw, b=brand: PL.pgy_keyword_stat(self.client, k, b, date=day)),
                                        ("daily", lambda k=kw, b=brand: PL.pgy_keyword_daily(self.client, k, b))):
                        try:
                            raw_rows += fn()
                        except BudgetExhausted as e:
                            errors.append(f"budget: {e}")
                            budget_stopped = True
                            break
                        except AuthError as e:
                            errors.append(f"auth: {e}")
                            auth = True
                            break
                        except Exception as e:
                            idx_err = f"xhs_index:{kw}:{fn_name}: {type(e).__name__}: {str(e)[:120]}"
                            errors.append(idx_err)
                            self.log(f"  [signals] {idx_err}")
                    if raw_rows:
                        idx_objs = [
                            idx_common.IndexRow(
                                date=r["date"], provider="xhs_pgy", platform="小红书", metric=r["metric"],
                                keyword=r["keyword"], brand=r.get("brand") or brand, region="全国", device="all",
                                value=r["value"], status="ok", method_version=method_ver,
                            )
                            for r in raw_rows
                        ]
                        st_idx = istore.upsert(idx_objs)
                        counts["index_rows"] += len(idx_objs)
                        counts["index_new"] += st_idx["new"]
                        counts["index_updated"] += st_idx["updated"]
                        self.store.object_result(rid, C.LEDGER["signals"], f"xhs_index:{kw}", brand, "ok", len(idx_objs),
                                                 st_idx["new"], st_idx["updated"], note=idx_err)
                    elif idx_err:
                        self.store.object_result(rid, C.LEDGER["signals"], f"xhs_index:{kw}", brand, "error", 0, 0, 0, note=idx_err)
                    else:
                        self.store.object_result(rid, C.LEDGER["signals"], f"xhs_index:{kw}", brand, "ok", 0, 0, 0, note="无数据")
                    if budget_stopped or auth:
                        break

                if do_xhs_sug:
                    try:
                        sugs = PL.xhs_search_suggest(self.client, kw)
                        n = self.store.save_search_suggest(day, "xhs", kw, sugs)
                        counts["suggest_rows"] += n
                        self.store.object_result(rid, C.LEDGER["signals"], f"xhs_suggest:{kw}", brand, "ok", n, n, 0)
                    except BudgetExhausted as e:
                        errors.append(f"budget: {e}")
                        budget_stopped = True
                        break
                    except AuthError as e:
                        errors.append(f"auth: {e}")
                        auth = True
                        break
                    except Exception as e:
                        m = f"xhs_suggest:{kw}: {type(e).__name__}: {str(e)[:120]}"
                        errors.append(m)
                        self.store.object_result(rid, C.LEDGER["signals"], f"xhs_suggest:{kw}", brand, "error", 0, 0, 0, note=m)
                        self.log(f"  [signals] {m}")

                if do_dy_sug:
                    try:
                        sugs = PL.douyin_item_sug(self.client, kw)
                        n = self.store.save_search_suggest(day, "douyin", kw, sugs)
                        counts["suggest_rows"] += n
                        self.store.object_result(rid, C.LEDGER["signals"], f"douyin_suggest:{kw}", brand, "ok", n, n, 0)
                    except BudgetExhausted as e:
                        errors.append(f"budget: {e}")
                        budget_stopped = True
                        break
                    except AuthError as e:
                        errors.append(f"auth: {e}")
                        auth = True
                        break
                    except Exception as e:
                        m = f"douyin_suggest:{kw}: {type(e).__name__}: {str(e)[:120]}"
                        errors.append(m)
                        self.store.object_result(rid, C.LEDGER["signals"], f"douyin_suggest:{kw}", brand, "error", 0, 0, 0, note=m)
                        self.log(f"  [signals] {m}")

                if do_wb_topic:
                    try:
                        topics: list[dict] = []
                        for pg in range(1, wb_pages + 1):
                            got = PL.weibo_topic_search(self.client, kw, page=pg)
                            topics += got
                            if not got:
                                break
                        n = self.store.save_topic_stats(day, "weibo", kw, topics)
                        counts["topic_rows"] += n
                        self.store.object_result(rid, C.LEDGER["signals"], f"weibo_topic:{kw}", brand, "ok", n, n, 0)
                    except BudgetExhausted as e:
                        errors.append(f"budget: {e}")
                        budget_stopped = True
                        break
                    except AuthError as e:
                        errors.append(f"auth: {e}")
                        auth = True
                        break
                    except Exception as e:
                        m = f"weibo_topic:{kw}: {type(e).__name__}: {str(e)[:120]}"
                        errors.append(m)
                        self.store.object_result(rid, C.LEDGER["signals"], f"weibo_topic:{kw}", brand, "error", 0, 0, 0, note=m)
                        self.log(f"  [signals] {m}")
        finally:
            istore.close()

        spend = round(self.client.spent - spent0, 4)
        st_ = "auth_expired" if auth else ("partial" if budget_stopped else "ok")
        detail = dict(date=day, keywords=[k for k, _ in kw_pairs], spend_usd=spend, calls=self.client.calls - calls0,
                      **counts, errors=errors[:20])
        led = self.store.finish_run(rid, st_, expected, "; ".join(errors)[:500], detail)
        self.log(f"[信号指标] {led['status']} 词{len(kw_pairs)} 指数{counts['index_rows']} 联想词{counts['suggest_rows']} 话题{counts['topic_rows']} 花费${spend}")
        return dict(status=led["status"], date=day, keywords=[k for k, _ in kw_pairs], **counts,
                    spend_usd=spend, budget_stopped=budget_stopped, errors=errors)


# ================================================================ 传播追踪目标
def resolve_track_targets(store: SocialStore, targets: Optional[list[str]], sentinel_db: str, tc: dict) -> list[dict]:
    """targets：sentinel 条目 item_id，或 “平台:原生ID”。为空时取 sentinel.db 里近 N 天风险等级 ≤2 的条目（评论取其所属帖子）。"""
    wanted: list[tuple[str, str, int, str]] = []      # (item_id or '', platform:native or '', risk_level, url)
    if targets:
        for t in targets:
            if ":" in t and t.split(":", 1)[0] in C.NAME:
                wanted.append(("", t, 1, ""))
            else:
                wanted.append((t, "", 1, ""))
    elif os.path.exists(sentinel_db):
        c = sqlite3.connect(sentinel_db)
        c.row_factory = sqlite3.Row
        try:
            cols = {r[1] for r in c.execute("pragma table_info(items)")}
            if {"item_id", "risk_level", "platform_key"} <= cols:
                since = (C.now() - dt.timedelta(days=float(tc.get("since_days", 7)))).date().isoformat()
                q = ("select item_id, platform_key, url, risk_level, source_type, parent_id from items where risk_level between 1 and ? and date>=?"
                     " order by risk_level, date desc")
                for r in c.execute(q, (int(tc.get("max_risk_level", 2)), since)):
                    iid = r["parent_id"] if r["source_type"] == "评论区" and r["parent_id"] else r["item_id"]
                    wanted.append((iid, "", int(r["risk_level"]), r["url"] or ""))
        finally:
            c.close()
    out, seen = [], set()
    for iid, pn, lvl, url in wanted:
        row = None
        if iid:
            row = store.c.execute("select * from social_items where item_id=? and kind='post'", (iid,)).fetchone()
        elif pn:
            pf, nid = pn.split(":", 1)
            row = store.find_native(pf, nid)
        if row is None:
            continue                      # 不在 TikHub 存档里的条目（旧来源）无法刷新后重新导出，跳过
        k = (row["platform"], row["item_id"])
        if k in seen:
            continue
        seen.add(k)
        out.append(dict(platform=row["platform"], item_id=row["item_id"], native_id=row["native_id"], url=row["url"] or url, risk_level=lvl,
                        last_engagement_at=row["last_engagement_at"] or "", force=bool(targets)))
    return out


# ================================================================ 官方账号：打分 / 合并
AGENCY = ("旅行社", "国旅", "订票", "售票", "票务", "代理", "攻略", "主播", "管家", "小杨哥", "导游", "达人", "中心", "地接")
CRUISE = re.compile(r"游轮|邮轮|河轮|船|长江|三峡")


def brand_keyword(b: str, bd: dict, ent: Optional[dict] = None, st: Optional[dict] = None) -> str:
    """账号搜索用的品牌词：本品牌取 plan.self_alias_queries 第一个；竞品取查询计划里该品牌的第一个品牌词（如“美维游轮”“长江黄金游轮”）。"""
    st = st if st is not None else C.settings()
    ent = ent if ent is not None else C.entities()
    if b == ent.get("self_brand", "世纪"):
        sa = (st.get("plan") or {}).get("self_alias_queries") or []
        if sa:
            return sa[0]
    qs = th_plan._brand_queries(b, bd, st, 3)
    if qs:
        return next((q for q in qs if b in q), qs[0])          # 优先含品牌键的词（“重轮游轮”而不是船名“长江云帆游轮”）
    al = (bd.get("aliases") or [b])[0]
    return al if al.endswith(("游轮", "邮轮")) else al + "游轮"


def _tokens(b: str, bd: dict) -> list[str]:
    toks = {b}
    for a in bd.get("aliases") or []:
        t = a.replace("游轮", "").replace("邮轮", "").replace("系列", "").strip()
        if len(t) >= 2 and not t.isascii():
            toks.add(t)
    return sorted(toks, key=len, reverse=True)


def score_candidate(c: dict, b: str, bd: dict) -> float:
    """0–1 自动打分（只用于排序和 auto 标记，最终以人工核验为准）：
    名称含品牌词且有游轮语境 +0.35（无游轮语境只 +0.1，且总分封顶 0.3——防“维多利亚的秘密”“原始黄金”这类同名品牌）；
    机构/企业认证 +0.2；认证主体含品牌词+游轮 +0.25；名称/认证含“官方” +0.1；名称正好是品牌别名 +0.1；粉丝≥1万/10万 +0.05/0.1；
    旅行社/订票/主播等代理特征 −0.2。"""
    name, label = c.get("name", ""), c.get("verify_label", "")
    toks = _tokens(b, bd)
    ctx = bool(CRUISE.search(name) or CRUISE.search(label))
    hit = any(t in name for t in toks)
    s = (0.35 if ctx else 0.1) if hit else 0.0
    if c.get("org"):
        s += 0.2
    if label and any(t in label for t in toks) and CRUISE.search(label):
        s += 0.25
    if "官方" in name or "官方" in label:
        s += 0.1
    if name in set(bd.get("aliases") or []) | {brand_keyword(b, bd)}:
        s += 0.1
    f = int(c.get("followers") or 0)
    s += 0.1 if f >= 100000 else (0.05 if f >= 10000 else 0)
    if any(w in name for w in AGENCY):
        s -= 0.2
    if not ctx:
        s = min(s, 0.3)
    return round(max(0.0, min(1.0, s)), 2)


def merge_accounts(old: list[dict], found: list[dict], keep: int, auto_min: float) -> list[dict]:
    """保留人工字段（verified / note / disabled），用新证据刷新名称/认证/粉丝；每（品牌, 平台）保留前 keep 个候选 + 所有人工核验过的。"""
    idx = {(a.get("brand"), a.get("platform"), str(a.get("id"))): a for a in old}
    ts = C.now_iso()
    for c in found:
        k = (c["brand"], c["platform"], str(c["id"]))
        a = idx.get(k, {})
        idx[k] = dict(brand=c["brand"], platform=c["platform"], id=str(c["id"]), name=c["name"], verify_label=c.get("verify_label", ""),
                      followers=int(c.get("followers") or 0), org_verified=bool(c.get("org")), score=float(c.get("score") or 0),
                      query=c.get("query", ""), extra=c.get("extra") or {}, discovered_at=a.get("discovered_at") or ts, refreshed_at=ts,
                      verified=a.get("verified", False), auto=False, note=a.get("note", ""), **({"disabled": True} if a.get("disabled") else {}))
    groups: dict = {}
    for a in idx.values():
        a["auto"] = False
        groups.setdefault((a["brand"], a["platform"]), []).append(a)
    out = []
    for (b, p), g in sorted(groups.items(), key=lambda x: (str(x[0][0]), str(x[0][1]))):
        g.sort(key=lambda a: (a.get("verified") is not True, -float(a.get("score") or 0), -int(a.get("followers") or 0)))
        keep_g = [a for a in g if a.get("verified") is True] + [a for a in g if a.get("verified") is not True][:keep]
        if not any(a.get("verified") is True for a in g):
            top = [a for a in keep_g if not a.get("disabled")]
            if top and float(top[0].get("score") or 0) >= auto_min:
                top[0]["auto"] = True
        out += keep_g
    return out


def write_accounts(accts: list[dict], path: Optional[str] = None) -> str:
    p = path or os.environ.get("CRUISE_TIKHUB_ACCOUNTS") or ACCOUNTS
    hdr = ("# 竞品/本品牌官方账号（run_tikhub.py accounts discover 生成，重跑会刷新证据但保留人工字段）\n"
           "# 人工核验：确认是品牌官方号 → verified: true；确认不是 → disabled: true（verified: false 只表示“尚未核验”）。\n"
           "# 抓取规则：某品牌某平台有 verified: true 的只抓这些；否则只抓 auto: true 的第一名（得分≥阈值），抓到的帖子标“官方”。\n"
           "# 证据：name 账号名；verify_label 平台认证主体/说明；followers 粉丝数；org_verified 机构认证；score 自动打分（0–1）。\n")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(hdr)
        yaml.safe_dump(dict(updated_at=C.now_iso(), accounts=accts), f, allow_unicode=True, sort_keys=False, width=200)
    os.replace(tmp, p)
    return p


def _pgy_search_batches(qs: list[dict], words_per_call: int = 5) -> list[list[str]]:
    """从该档查询中提取品牌/船名/行业词组成逗号批次（每批 ≤ words_per_call）。"""
    words, seen = [], set()
    for q in qs:
        if q.get("kind") in ("brand", "ship", "industry"):
            w = str(q.get("q") or "").strip()
            if w and " " not in w and w not in seen:
                seen.add(w)
                words.append(w)
    if not words:
        for q in qs:
            w = str(q.get("q") or "").strip().split()[0] if str(q.get("q") or "").strip() else ""
            if w and w not in seen:
                seen.add(w)
                words.append(w)
    n = max(1, int(words_per_call))
    return [words[i:i + n] for i in range(0, len(words), n)]


def signals_keywords(st: Optional[dict] = None, ent: Optional[dict] = None, keywords: Optional[list[str]] = None) -> list[tuple[str, str]]:
    """信号指标采集关键词清单：返回 [(keyword, brand)]。
    默认合并 settings.yaml 的 signals.keywords 与 entities.yaml 的品牌主词（含 10 家竞品）。"""
    st = st if st is not None else C.settings()
    ent = ent if ent is not None else C.entities()
    sig = st.get("signals") or {}
    brands = ent.get("brands") or {}
    kw_brand: dict[str, str] = {}
    comp_kws: list[tuple[str, str]] = []
    for b, bd in brands.items():
        bk = brand_keyword(b, bd, ent, st)
        kw_brand.setdefault(bk, b)
        for al in bd.get("aliases") or []:
            if al:
                kw_brand.setdefault(str(al).strip(), b)
        comp_kws.append((bk, b))

    def _resolve_brand(w: str) -> str:
        if w in kw_brand:
            return kw_brand[w]
        for b, bd in brands.items():
            if b in w or any(str(a) in w for a in (bd.get("aliases") or []) if a):
                return b
        return "行业"

    if keywords:
        out, seen = [], set()
        for raw in keywords:
            w = str(raw or "").strip()
            if w and w not in seen:
                seen.add(w)
                out.append((w, _resolve_brand(w)))
        return out

    base = list(sig.get("keywords") or ["世纪游轮", "三峡游轮", "长江游轮"])
    out, seen = [], set()
    for raw in base:
        w = str(raw or "").strip()
        if w and w not in seen:
            seen.add(w)
            out.append((w, _resolve_brand(w)))
    if sig.get("include_competitors", True):
        for w, b in comp_kws:
            if w and w not in seen:
                seen.add(w)
                out.append((w, b))
    return out


# ================================================================ 费用估算
def estimate(plan: dict, st: dict, prices: dict, platforms: list[str]) -> dict:
    """按默认频率估算每日费用（搜索首页 + 评论上限 + 热榜 + 公众号阅读数），用于 plan 命令。"""
    def price(path):
        r = prices.get(path)
        return float(r["endpoint_cost"]) if r else 0.01
    cs = st.get("comments") or {}
    by_tier = {1: 0.0, 2: 0.0, 3: 0.0}
    per_run_tier = {1: 0.0, 2: 0.0, 3: 0.0}
    counts = {1: 0, 2: 0, 3: 0}
    r1 = float(st.get("tier1_runs_per_day") or 12)   # tier1 每天运行次数（crontab 决定）
    for q in plan.get("queries") or []:
        t = int(q["tier"])
        counts[t] += 1
        for pf in platforms:
            if q.get("platforms") and pf not in q["platforms"]:
                continue
            ih = th_plan.interval_hours(q, pf, st)
            runs_day = min(24.0 / max(ih, 2.0), r1) if t == 1 else min(1.0, 24.0 / ih)
            p = price(PL.EP[pf]["search"])
            by_tier[t] += p * runs_day
            per_run_tier[t] += p
    com_price = {pf: price(PL.EP[pf]["comments"]) + (price(PL.EP[pf]["detail"]) if pf == "wechat_channels" else 0) for pf in platforms}
    com_run = sum(com_price[pf] * int(cs.get(f"{pf}_max", cs.get("max_posts_per_platform_run", 6))) for pf in platforms)
    hot = sum(price(v[1]) for v in PL.HOT.values())
    mp = price(PL.EP["wechat_mp"]["stats"]) * int((st.get("wechat_mp_stats") or {}).get("max_articles_per_run", 4)) if "wechat_mp" in platforms else 0
    daily = dict(tier1_search=by_tier[1], tier2_search=by_tier[2], tier3_search=by_tier[3],
                 comments_upper_bound=com_run * (r1 + 2), comments_typical=com_run * (r1 + 2) * 0.25,
                 hotlist=hot * 12, wechat_mp_stats=mp * 3, track_typical=0.15)
    daily = {k: round(v, 3) for k, v in daily.items()}
    daily["total_typical"] = round(sum(v for k, v in daily.items() if k not in ("comments_upper_bound",)), 2)
    return dict(queries=counts, per_run_search_usd={f"tier{k}": round(v, 3) for k, v in per_run_tier.items()},
                daily_usd=daily, hotlist_per_run_usd=round(hot, 4), comments_per_run_upper_usd=round(com_run, 3))
