"""TikHub 社媒采集入库：sentinel/data/collect.db（与 OTA/指数同库，CRUISE_COLLECT_DB 可改）。

表：
- social_items       帖子/评论的规范化存档（主键 平台+条目ID），first_seen / last_seen / version（正文或标题变化才 +1），重跑幂等；
- social_engagement  互动数历史（每次观测到变化或传播追踪时追加一行），供“持续发酵”判断真实增速；
- hotlist_snapshots  热榜快照（ts, platform, board, rank, word, hot_value, url, matched_brand, matched_term）；
- tikhub_calls       每次计费调用（日累计上限按此表计算，可与 TikHub get_user_daily_usage 对账）；
- query_state        每个（平台, 查询词）最近一次采集时间，用于分层频率（未到期不重复花钱）；
- search_suggest     搜索联想词（date, platform, keyword, rank, suggestion），同日重跑幂等；
- topic_stats        微博等平台话题阅读量与讨论量（date, platform, topic, read_count, discuss_count），同日重跑幂等。
台账（runs / run_objects）复用 collectors/ota/store.py 的 Store。
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import sqlite3
from typing import Iterable, Optional

import th_common as C

SCHEMA = """
create table if not exists social_items(
  platform text not null, item_id text not null, kind text, native_id text, parent_native_id text, parent_item_id text,
  title text, text text, parent_text text, author_hash text, author_name text, account_type text, author_verified text, author_followers int,
  publish_time text, url text, likes int, comments int, shares int, collects int, views int,
  queries text, themes text, tiers text, brand_hint text, ship_hint text, matched text, extra text,
  content_hash text, version int, first_seen text, last_seen text, last_engagement_at text, comments_fetched_at text, comments_fetched_count int,
  primary key(platform, item_id));
create index if not exists ix_social_native on social_items(platform, native_id);
create index if not exists ix_social_pub on social_items(platform, publish_time);
create table if not exists social_engagement(
  platform text, post_id text, ts text, likes int, comments int, shares int, collects int, views int, source text,
  primary key(platform, post_id, ts, source));
create table if not exists hotlist_snapshots(
  ts text, platform text, board text, rank int, word text, hot_value real, url text, matched_brand text, matched_term text,
  primary key(ts, platform, board, rank, word));
create index if not exists ix_hot_match on hotlist_snapshots(matched_brand, ts);
create table if not exists tikhub_calls(
  ts text, day text, run_id text, endpoint text, cost real, http_status int, ok int, note text);
create index if not exists ix_tikhub_calls_day on tikhub_calls(day);
create table if not exists query_state(
  platform text, query text, last_run_at text, last_ok_at text, last_new int, newest_publish text, primary key(platform, query));
create table if not exists search_suggest(
  date text not null, platform text not null, keyword text not null, rank int not null, suggestion text not null, collected_at text,
  primary key(date, platform, keyword, rank));
create index if not exists ix_search_suggest_kw on search_suggest(keyword, platform, date);
create table if not exists topic_stats(
  date text not null, platform text not null, topic text not null, read_count int, discuss_count int, keyword text, url text, collected_at text,
  primary key(date, platform, topic));
create index if not exists ix_topic_stats_kw on topic_stats(keyword, platform, date);
"""

ITEM_COLS = ["platform", "item_id", "kind", "native_id", "parent_native_id", "parent_item_id", "title", "text", "parent_text", "author_hash",
             "author_name", "account_type", "author_verified", "author_followers", "publish_time", "url", "likes", "comments", "shares",
             "collects", "views", "queries", "themes", "tiers", "brand_hint", "ship_hint", "matched", "extra"]
ENG = ("likes", "comments", "shares", "collects", "views")
# merge_ext 的列 + 本采集附加列。不能出现 engine.build 自己计算的列名（first_seen/last_seen/n_obs/eng_min/eng_max/queries），否则 join 冲突。
EXPORT_COLS = ["item_id", "source_type", "platform", "platform_key", "brand_hint", "ship_hint", "title", "text", "author", "date", "url", "rating",
               "likes", "comments", "shares", "collects", "views", "product", "query", "theme", "parent_id", "collected_at", "parent_text",
               "account_type", "version", "native_id", "publish_time", "th_first_seen", "th_last_seen", "engagement_updated_at", "source_channel"]


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    import store as ota_store          # collectors/ota/store.py：建 runs/run_objects 等台账表
    p = path or C.collect_db()
    c = ota_store.connect(p)
    c.executescript(SCHEMA)
    return c


def _content_hash(title: str, text: str) -> str:
    return hashlib.md5(f"{title or ''}|{text or ''}".encode()).hexdigest()


def _merge_list(old: str, new: str) -> str:
    vals = [x for x in (old or "").split("|") if x]
    for x in (new or "").split("|"):
        if x and x not in vals:
            vals.append(x)
    return "|".join(vals)[:500]


class SocialStore:
    def __init__(self, path: Optional[str] = None):
        import store as ota_store
        self.path = path or C.collect_db()
        self.c = connect(self.path)
        self.ledger = ota_store.Store(self.path)

    def close(self) -> None:
        for c in (self.c, self.ledger.c):
            try:
                c.close()
            except Exception:
                pass

    # ------------------------------------------------------------ 条目
    def get(self, platform: str, iid: str) -> Optional[sqlite3.Row]:
        return self.c.execute("select * from social_items where platform=? and item_id=?", (platform, iid)).fetchone()

    def upsert_items(self, rows: Iterable[dict], source: str = "search") -> dict:
        """rows：th_platforms 解析出的规范化条目（含 platform/item_id/kind/...）。返回 new/updated/same 计数。
        - 新条目：version=1；
        - 正文/标题变化：version+1；
        - 互动数只取更大的观测（搜索结果偶尔返回 0），有变化时追加 social_engagement。"""
        new = upd = same = 0
        ts = C.now_iso()
        with self.c:
            for r in rows:
                old = self.get(r["platform"], r["item_id"])
                h = _content_hash(r.get("title", ""), r.get("text", ""))
                vals = {k: r.get(k) for k in ITEM_COLS}
                vals["extra"] = json.dumps(r.get("extra") or {}, ensure_ascii=False, default=str)
                for k in ENG:
                    vals[k] = int(r.get(k) or 0)
                if old is None:
                    vals.update(content_hash=h, version=1, first_seen=ts, last_seen=ts, last_engagement_at=ts if any(vals[k] for k in ENG) else "")
                    cols = list(vals)
                    self.c.execute(f"insert into social_items({','.join(cols)}) values({','.join('?' * len(cols))})", [vals[k] for k in cols])
                    if r.get("kind") == "post" and any(vals[k] for k in ENG):
                        self._eng(r["platform"], r["item_id"], ts, vals, source)
                    new += 1
                    continue
                changed_text = old["content_hash"] != h and bool(r.get("text") or r.get("title"))
                eng = {k: max(int(old[k] or 0), vals[k]) for k in ENG}
                eng_changed = any(eng[k] != int(old[k] or 0) for k in ENG)
                merged = dict(queries=_merge_list(old["queries"], vals.get("queries") or ""), themes=_merge_list(old["themes"], vals.get("themes") or ""),
                              tiers=_merge_list(old["tiers"], vals.get("tiers") or ""))
                keep = {k: (vals[k] if vals.get(k) not in (None, "") else old[k]) for k in
                        ("parent_text", "author_hash", "author_name", "account_type", "author_verified", "author_followers", "publish_time", "url",
                         "brand_hint", "ship_hint", "matched", "parent_native_id", "parent_item_id")}
                extra = {**json.loads(old["extra"] or "{}"), **(r.get("extra") or {})}
                sets = dict(keep, **eng, **merged, extra=json.dumps(extra, ensure_ascii=False, default=str), last_seen=ts)
                if changed_text:
                    sets.update(title=r.get("title", ""), text=r.get("text", ""), content_hash=h, version=int(old["version"] or 1) + 1)
                if eng_changed:
                    sets["last_engagement_at"] = ts
                self.c.execute(f"update social_items set {', '.join(k + '=?' for k in sets)} where platform=? and item_id=?",
                               [*sets.values(), r["platform"], r["item_id"]])
                if eng_changed and r.get("kind") == "post":
                    self._eng(r["platform"], r["item_id"], ts, eng, source)
                if changed_text:
                    upd += 1
                else:
                    same += 1
        return dict(new=new, updated=upd, same=same)

    def _eng(self, platform: str, iid: str, ts: str, v: dict, source: str) -> None:
        ts = C.now().isoformat(timespec="milliseconds")       # 同一秒内多次观测（搜索 + 追踪）各留一行
        self.c.execute("insert or replace into social_engagement values(?,?,?,?,?,?,?,?,?)",
                       (platform, iid, ts, *(int(v.get(k) or 0) for k in ENG), source))

    def record_engagement(self, platform: str, iid: str, eng: dict, source: str = "track") -> bool:
        """传播追踪：无论是否变化都追加一行历史（时间序列完整），并把条目的互动数更新为最新观测（只覆盖接口给出的字段）。"""
        ts = C.now_iso()
        old = self.get(platform, iid)
        if old is None:
            return False
        cur = {k: (int(eng[k]) if eng.get(k) is not None else int(old[k] or 0)) for k in ENG}
        with self.c:
            self._eng(platform, iid, ts, cur, source)
            self.c.execute(f"update social_items set {', '.join(k + '=?' for k in ENG)}, last_engagement_at=? where platform=? and item_id=?",
                           [*(cur[k] for k in ENG), ts, platform, iid])
        return True

    def mark_comments_fetched(self, platform: str, iid: str, n: int) -> None:
        with self.c:
            self.c.execute("update social_items set comments_fetched_at=?, comments_fetched_count=? where platform=? and item_id=?",
                           (C.now_iso(), n, platform, iid))

    def find_native(self, platform: str, native_id: str) -> Optional[sqlite3.Row]:
        return self.c.execute("select * from social_items where platform=? and native_id=? and kind='post'", (platform, str(native_id))).fetchone()

    # ------------------------------------------------------------ 查询词频率
    def query_last_ok(self, platform: str, query: str) -> str:
        r = self.c.execute("select last_ok_at from query_state where platform=? and query=?", (platform, query)).fetchone()
        return (r["last_ok_at"] or "") if r else ""

    def query_done(self, platform: str, query: str, ok: bool, new: int, newest: str = "") -> None:
        ts = C.now_iso()
        old = self.c.execute("select * from query_state where platform=? and query=?", (platform, query)).fetchone()
        last_ok = ts if ok else ((old["last_ok_at"] if old else "") or "")
        newest = max(newest or "", (old["newest_publish"] if old else "") or "")
        with self.c:
            self.c.execute("insert or replace into query_state values(?,?,?,?,?,?)", (platform, query, ts, last_ok, int(new), newest))

    # ------------------------------------------------------------ 计费流水
    def log_call(self, run_id: str, endpoint: str, cost: float, http_status: int, ok: bool, note: str = "") -> None:
        ts = C.now_iso()
        with self.c:
            self.c.execute("insert into tikhub_calls values(?,?,?,?,?,?,?,?)", (ts, ts[:10], run_id, endpoint, float(cost), int(http_status), int(ok), note[:200]))

    def spent_today(self, day: Optional[str] = None) -> float:
        r = self.c.execute("select coalesce(sum(cost),0) s from tikhub_calls where day=?", (day or C.today(),)).fetchone()
        return float(r["s"] or 0)

    def spent_run(self, run_id: str) -> float:
        r = self.c.execute("select coalesce(sum(cost),0) s from tikhub_calls where run_id=?", (run_id,)).fetchone()
        return float(r["s"] or 0)

    # ------------------------------------------------------------ 台账
    def start_run(self, ledger_name: str, window_from: str, window_to: str) -> str:
        return self.ledger.start_run(ledger_name, window_from, window_to)

    def object_result(self, run_id: str, ledger_name: str, object_key: str, brand: str, status: str, rows: int, new: int, updated: int,
                      oldest: str = "", newest: str = "", note: str = "") -> None:
        self.ledger.c.execute("insert or replace into run_objects values(?,?,?,?,?,?,?,?,?,?,?,?)",
                              (run_id, ledger_name, object_key[:200], brand, status, rows, new, updated, oldest, newest, note[:300], C.now_iso()))
        self.ledger.c.commit()

    def finish_run(self, run_id: str, status: str, expected: int, error: str = "", detail: Optional[dict] = None) -> dict:
        return self.ledger.finish_run(run_id, status, expected, error, detail)

    # ------------------------------------------------------------ 热榜 / 信号指标
    def save_hotlist(self, rows: list[dict]) -> int:
        with self.c:
            for r in rows:
                self.c.execute("insert or replace into hotlist_snapshots values(?,?,?,?,?,?,?,?,?)",
                               (r["ts"], r["platform"], r["board"], int(r["rank"]), r["word"], r.get("hot_value"), r.get("url", ""),
                                r.get("matched_brand", ""), r.get("matched_term", "")))
        return len(rows)

    def save_search_suggest(self, date: str, platform: str, keyword: str, suggestions: list[str]) -> int:
        """同日同平台同关键词幂等覆盖（先清后写，避免联想词数量缩小时留脏行）。"""
        if not suggestions:
            return 0
        ts = C.now_iso()
        with self.c:
            self.c.execute("delete from search_suggest where date=? and platform=? and keyword=?", (date, platform, keyword))
            for i, s in enumerate(suggestions, 1):
                self.c.execute("insert or replace into search_suggest(date, platform, keyword, rank, suggestion, collected_at) values(?,?,?,?,?,?)",
                               (date, platform, keyword, i, str(s), ts))
        return len(suggestions)

    def save_topic_stats(self, date: str, platform: str, keyword: str, topics: list[dict]) -> int:
        """话题阅读量与讨论量入库，按 (date, platform, topic) 幂等更新。"""
        if not topics:
            return 0
        ts = C.now_iso()
        with self.c:
            for t in topics:
                name = str(t.get("topic") or "").strip()
                if not name:
                    continue
                self.c.execute(
                    "insert or replace into topic_stats(date, platform, topic, read_count, discuss_count, keyword, url, collected_at)"
                    " values(?,?,?,?,?,?,?,?)",
                    (date, platform, name, int(t.get("read_count") or 0), int(t.get("discuss_count") or 0), keyword, str(t.get("url") or ""), ts),
                )
        return len(topics)

    # ------------------------------------------------------------ 导出给 engine
    def export_ext(self, platform: str, out_dir: Optional[str] = None) -> tuple[str, int]:
        """库 → <ext>/tikhub_<platform>.csv（merge_ext 列 + 附加列），每个条目一行、取最新互动数。原子替换。"""
        rows = self.c.execute("select * from social_items where platform=? order by kind desc, publish_time", (platform,)).fetchall()
        d = out_dir or C.ext_dir()
        os.makedirs(d, exist_ok=True)
        out = os.path.join(d, f"tikhub_{platform}.csv")
        tmp = out + ".tmp"
        with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, EXPORT_COLS)
            w.writeheader()
            for r in rows:
                w.writerow(export_row(r))
        os.replace(tmp, out)
        return out, len(rows)


def export_row(r: sqlite3.Row) -> dict:
    official = r["account_type"] == "官方"
    author = r["author_name"] if r["author_name"] else (r["author_hash"] or "")
    if official and author and "官方" not in author:
        author = f"{author}（官方）"          # engine.account_type 以作者名正则识别“官方”，这里显式标注
    extra = json.loads(r["extra"] or "{}")
    return dict(
        item_id=r["item_id"], source_type="内容" if r["kind"] == "post" else "评论区", platform=C.NAME.get(r["platform"], r["platform"]),
        platform_key=r["platform"], brand_hint=r["brand_hint"] or "", ship_hint=r["ship_hint"] or "", title=r["title"] or "", text=r["text"] or "",
        author=author, date=str(r["publish_time"] or "")[:10], url=r["url"] or "", rating="",
        likes=r["likes"] or 0, comments=r["comments"] or 0, shares=r["shares"] or 0, collects=r["collects"] or 0, views=r["views"] or 0,
        product="", query=(r["queries"] or "").split("|")[0], theme=(r["themes"] or "").split("|")[0],
        parent_id=r["parent_item_id"] or "", collected_at=str(r["first_seen"] or "")[:10], parent_text=r["parent_text"] or "",
        account_type=r["account_type"] or "", version=r["version"] or 1, native_id=r["native_id"] or "", publish_time=r["publish_time"] or "",
        th_first_seen=r["first_seen"] or "", th_last_seen=r["last_seen"] or "", engagement_updated_at=r["last_engagement_at"] or "",
        source_channel=extra.get("channel", "tikhub"))


def hotlist_hits(since_iso: str, db_path: Optional[str] = None, include_industry: bool = True) -> list[dict]:
    """给预警层用：since_iso 之后热榜上出现的本品牌/竞品/行业词。同一（平台, 榜单, 词）只返回一条：
    最新一次快照的排名与热度，外加首次上榜时间与期间最好排名。按（本品牌优先, 最好排名）排序。"""
    c = sqlite3.connect(db_path or C.collect_db())
    c.row_factory = sqlite3.Row
    try:
        if not c.execute("select 1 from sqlite_master where name='hotlist_snapshots'").fetchone():
            return []
        q = ("select platform, board, word, matched_brand, matched_term, min(ts) first_ts, max(ts) last_ts, min(rank) best_rank, count(*) n_snapshots"
             " from hotlist_snapshots where ts>=? and matched_brand!='' group by platform, board, word, matched_brand, matched_term")
        out = []
        for g in c.execute(q, (since_iso,)).fetchall():
            if not include_industry and g["matched_brand"] == "行业":
                continue
            last = c.execute("select rank, hot_value, url from hotlist_snapshots where platform=? and board=? and word=? and ts=?",
                             (g["platform"], g["board"], g["word"], g["last_ts"])).fetchone()
            out.append(dict(platform=g["platform"], platform_name=C.NAME.get(g["platform"], g["platform"]), board=g["board"], word=g["word"],
                            matched_brand=g["matched_brand"], matched_term=g["matched_term"], first_ts=g["first_ts"], last_ts=g["last_ts"],
                            best_rank=g["best_rank"], rank=last["rank"] if last else g["best_rank"], hot_value=last["hot_value"] if last else None,
                            url=last["url"] if last else "", n_snapshots=g["n_snapshots"], is_self=g["matched_brand"] == "世纪"))
        out.sort(key=lambda x: (not x["is_self"], x["matched_brand"] == "行业", x["best_rank"]))
        return out
    finally:
        c.close()
