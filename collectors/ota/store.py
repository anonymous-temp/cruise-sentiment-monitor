"""采集库 sentinel/data/collect.db：评价（含历史版本）、商品经营快照、采集对象、采集台账、增量游标。

- 评价按 (平台, 原生评价ID) 存；内容/评分/商家回复/追评/修改时间任一变化即记一个新版本，不覆盖历史。
- 每个对象的结果在一个事务里写入（评价 + 游标 + 台账明细），中途失败整体回滚，游标不前移。
- 台账区分：成功有新增 / 成功无新增 / 部分覆盖 / 登录失效 / 遇验证 / 结构变化 / 异常，供报告判断“未采到”与“确无新增”。
- export_ext() 从库重建 sentinel/data/ext/ota_<平台>.csv，供 collectors/ext/merge_ext.py 合并进 engine。
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import sqlite3
import uuid
from dataclasses import asdict
from typing import Iterable, Optional

from common import DATA, EXT_DIR, OK_STATUSES, ProductSnapshot, Review, Target, now_iso

DB = os.environ.get("CRUISE_COLLECT_DB", os.path.join(DATA, "collect.db"))

SCHEMA = """
create table if not exists reviews(
  platform text, review_id text, object_type text, object_id text, object_title text, brand text, ship text, mapping_status text,
  self_operated int, shop_id text, shop_name text, author_hash text, content text, publish_time text, update_time text,
  rating_raw text, rating_scale text, rating_5 real, travel_date text, reply_text text, reply_time text, append_text text, append_time text,
  likes int, has_media int, url text, source_channel text, native_link_id text, collected_at text, raw text,
  content_hash text, version int, first_seen text, last_seen text, primary key(platform, review_id));
create table if not exists review_versions(
  platform text, review_id text, version int, seen_at text, content text, rating_raw text, reply_text text, append_text text,
  update_time text, content_hash text, primary key(platform, review_id, version));
create table if not exists product_snapshots(
  platform text, object_id text, snapshot_date text, dep_city text, queries text, title text, brand text, ship text, vendor text,
  price real, original_price real, sold_total int, sold_90d int, sold_15d int, score real, review_count int, url text, extra text,
  collected_at text, primary key(platform, object_id, snapshot_date, dep_city));
create table if not exists targets(
  platform text, object_type text, object_id text, title text, brand text, ship text, mapping_status text, self_operated int,
  shop_id text, shop_name text, url text, extra text, first_seen text, last_seen text, primary key(platform, object_type, object_id));
create table if not exists runs(
  run_id text primary key, platform text, started_at text, finished_at text, status text, window_from text, window_to text,
  expected_objects int, done_objects int, rows int, new_rows int, updated_rows int, error text, detail text);
create table if not exists run_objects(
  run_id text, platform text, object_key text, brand text, status text, rows int, new_rows int, updated_rows int,
  oldest text, newest text, error text, ts text, primary key(run_id, object_key));
create table if not exists cursors(platform text, object_key text, newest_publish text, last_run_id text, updated_at text,
  primary key(platform, object_key));
create index if not exists ix_reviews_obj on reviews(platform, object_id, publish_time);
create index if not exists ix_runs_pf on runs(platform, started_at);
"""

PLATFORM_KEY = {"携程": "ctrip", "同程": "tongcheng", "去哪儿": "qunar", "飞猪": "fliggy", "美团": "meituan", "大众点评": "dianping"}


def connect(path: str = DB) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    c = sqlite3.connect(path, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("pragma journal_mode=wal")
    c.executescript(SCHEMA)
    return c


def _hash(r: Review) -> str:
    key = "|".join(str(x or "") for x in (r.content, r.rating_raw, r.reply_text, r.append_text, r.update_time))
    return hashlib.md5(key.encode()).hexdigest()


class Store:
    def __init__(self, path: str = DB):
        self.c = connect(path)

    # ------------------------------------------------------------ 台账
    def start_run(self, platform: str, window_from: str, window_to: str) -> str:
        rid = f"{platform}-{now_iso()[:19].replace(':', '')}-{uuid.uuid4().hex[:6]}"
        self.c.execute("insert into runs(run_id, platform, started_at, status, window_from, window_to, expected_objects, done_objects, rows, new_rows, updated_rows)"
                       " values(?,?,?,?,?,?,0,0,0,0,0)", (rid, platform, now_iso(), "running", window_from, window_to))
        self.c.commit()
        return rid

    def finish_run(self, run_id: str, status: str, expected: int, error: str = "", detail: Optional[dict] = None) -> dict:
        agg = self.c.execute("select count(*) n, coalesce(sum(rows),0) r, coalesce(sum(new_rows),0) nr, coalesce(sum(updated_rows),0) ur,"
                             " sum(status='ok') ok from run_objects where run_id=?", (run_id,)).fetchone()
        done = int(agg["ok"] or 0)
        if status == "ok":
            got = agg["nr"] or agg["ur"] or (detail or {}).get("snapshots")   # 只采经营快照的平台（去哪儿）存了快照也算“有新增”
            status = "partial" if done < expected else ("ok_new" if got else "ok_no_new")
        self.c.execute("update runs set finished_at=?, status=?, expected_objects=?, done_objects=?, rows=?, new_rows=?, updated_rows=?, error=?, detail=? where run_id=?",
                       (now_iso(), status, expected, done, agg["r"], agg["nr"], agg["ur"], error[:500],
                        json.dumps(detail or {}, ensure_ascii=False, default=str), run_id))
        self.c.commit()
        return dict(run_id=run_id, status=status, expected=expected, done=done, rows=agg["r"], new=agg["nr"], updated=agg["ur"], error=error)

    def object_failed(self, run_id: str, platform: str, t: Target, status: str, error: str) -> None:
        self.c.execute("insert or replace into run_objects values(?,?,?,?,?,?,?,?,?,?,?,?)",
                       (run_id, platform, t.key, t.brand, status, 0, 0, 0, "", "", error[:300], now_iso()))
        self.c.commit()

    # ------------------------------------------------------------ 对象
    def upsert_targets(self, targets: Iterable[Target]) -> None:
        ts = now_iso()
        for t in targets:
            self.c.execute("""insert into targets values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                on conflict(platform, object_type, object_id) do update set title=excluded.title, brand=excluded.brand, ship=excluded.ship,
                mapping_status=excluded.mapping_status, self_operated=excluded.self_operated, shop_id=excluded.shop_id, shop_name=excluded.shop_name,
                url=excluded.url, extra=excluded.extra, last_seen=excluded.last_seen""",
                (t.platform, t.object_type, str(t.object_id), t.title, t.brand, t.ship, t.mapping_status,
                 None if t.self_operated is None else int(t.self_operated), t.shop_id, t.shop_name, t.url,
                 json.dumps(t.extra, ensure_ascii=False, default=str), ts, ts))
        self.c.commit()

    def cursor(self, platform: str, object_key: str) -> str:
        r = self.c.execute("select newest_publish from cursors where platform=? and object_key=?", (platform, object_key)).fetchone()
        return r["newest_publish"] if r else ""

    # ------------------------------------------------------------ 评价（单对象一个事务）
    def save_object(self, run_id: str, platform: str, t: Target, reviews: list[Review], complete: bool = True) -> dict:
        new = upd = 0
        ts = now_iso()
        with self.c:   # 事务：失败自动回滚
            for r in reviews:
                h = _hash(r)
                old = self.c.execute("select content_hash, version from reviews where platform=? and review_id=?", (r.platform, r.review_id)).fetchone()
                row = r.to_row()
                row.update(content_hash=h, rating_raw=None if r.rating_raw is None else str(r.rating_raw),
                           self_operated=None if r.self_operated is None else int(r.self_operated), has_media=int(bool(r.has_media)))
                if old is None:
                    row.update(version=1, first_seen=ts, last_seen=ts)
                    cols = list(row)
                    self.c.execute(f"insert into reviews({','.join(cols)}) values({','.join('?' * len(cols))})", [row[k] for k in cols])
                    self._version(r, 1, h, ts)
                    new += 1
                elif old["content_hash"] != h:
                    v = int(old["version"]) + 1
                    row.update(version=v, last_seen=ts)
                    row.pop("collected_at", None)
                    sets = ", ".join(f"{k}=?" for k in row if k not in ("platform", "review_id"))
                    self.c.execute(f"update reviews set {sets} where platform=? and review_id=?",
                                   [row[k] for k in row if k not in ("platform", "review_id")] + [r.platform, r.review_id])
                    self._version(r, v, h, ts)
                    upd += 1
                else:
                    self.c.execute("update reviews set last_seen=?, likes=?, brand=?, ship=?, mapping_status=? where platform=? and review_id=?",
                                   (ts, r.likes, r.brand, r.ship, r.mapping_status, r.platform, r.review_id))
            dates = sorted(str(r.publish_time) for r in reviews if r.publish_time)
            if dates and complete:
                prev = self.cursor(platform, t.key)
                self.c.execute("insert or replace into cursors values(?,?,?,?,?)", (platform, t.key, max(prev or "", dates[-1]), run_id, ts))
            self.c.execute("insert or replace into run_objects values(?,?,?,?,?,?,?,?,?,?,?,?)",
                           (run_id, platform, t.key, t.brand, "ok" if complete else "partial", len(reviews), new, upd,
                            dates[0] if dates else "", dates[-1] if dates else "", "", ts))
        return dict(rows=len(reviews), new=new, updated=upd)

    def _version(self, r: Review, v: int, h: str, ts: str) -> None:
        self.c.execute("insert or replace into review_versions values(?,?,?,?,?,?,?,?,?,?)",
                       (r.platform, r.review_id, v, ts, r.content, None if r.rating_raw is None else str(r.rating_raw),
                        r.reply_text, r.append_text, r.update_time, h))

    # ------------------------------------------------------------ 经营快照
    def save_snapshots(self, snaps: list[ProductSnapshot]) -> int:
        """同一商品同一天同一出发地只存一份；多个搜索词命中同一商品只合并查询词，不重复计销量。"""
        ts = now_iso()
        with self.c:
            for s in snaps:
                old = self.c.execute("select queries from product_snapshots where platform=? and object_id=? and snapshot_date=? and dep_city=?",
                                     (s.platform, s.object_id, s.snapshot_date, s.dep_city)).fetchone()
                qs = sorted({q for q in ((old["queries"] if old else "") or "").split("|") if q} | ({s.query} if s.query else set()))
                d = asdict(s)
                d.pop("query")
                d["extra"] = json.dumps(d["extra"], ensure_ascii=False, default=str)
                cols = list(d) + ["queries", "collected_at"]
                vals = [d[k] for k in d] + ["|".join(qs), ts]
                self.c.execute(f"insert or replace into product_snapshots({','.join(cols)}) values({','.join('?' * len(cols))})", vals)
        return len(snaps)

    # ------------------------------------------------------------ 导出给 engine
    def export_ext(self, platform_name: str) -> tuple[str, int]:
        """库 → sentinel/data/ext/ota_<key>.csv（每条评价取最新版本）。item_id 由（平台, 原生评价ID）决定，重跑不变。"""
        key = PLATFORM_KEY.get(platform_name, platform_name)
        rows = self.c.execute("select * from reviews where platform=? order by publish_time", (platform_name,)).fetchall()
        os.makedirs(EXT_DIR, exist_ok=True)
        out = os.path.join(EXT_DIR, f"ota_{key}.csv")
        tmp = out + ".tmp"
        cols = ["item_id", "source_type", "platform", "platform_key", "brand_hint", "ship_hint", "title", "text", "author", "date", "url", "rating",
                "likes", "comments", "shares", "collects", "views", "product", "query", "theme", "parent_id", "collected_at",
                "review_id", "object_id", "rating_raw", "rating_scale", "updated_at", "reply_text", "append_text", "mapping_status",
                "self_operated", "shop_id", "shop_name", "source_channel", "native_link_id", "ota_first_seen", "version"]   # ota_first_seen：采集库首次入库时间（engine 自己另算 first_seen）
        with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, cols)
            w.writeheader()
            for r in rows:
                text = r["content"] + (f"【追评】{r['append_text']}" if r["append_text"] else "")
                w.writerow(dict(
                    item_id="o" + hashlib.md5(f"{r['platform']}|{r['review_id']}".encode()).hexdigest()[:15], source_type="商品评价",
                    platform=r["platform"], platform_key="ota", brand_hint=r["brand"] or "", ship_hint=r["ship"] or "", title=r["object_title"] or "",
                    text=text, author=r["author_hash"] or "", date=str(r["publish_time"] or "")[:10], url=r["url"] or "",
                    rating="" if r["rating_5"] is None else r["rating_5"], likes=r["likes"] or 0, comments=0, shares=0, collects=0, views=0,
                    product=r["object_title"] or "", query="", theme="OTA评价", parent_id=f"{r['object_type']}:{r['object_id']}",
                    collected_at=str(r["first_seen"] or "")[:10], review_id=r["review_id"], object_id=r["object_id"],
                    rating_raw=r["rating_raw"] or "", rating_scale=r["rating_scale"] or "", updated_at=r["update_time"] or r["append_time"] or "",
                    reply_text=r["reply_text"] or "", append_text=r["append_text"] or "", mapping_status=r["mapping_status"] or "",
                    self_operated="" if r["self_operated"] is None else r["self_operated"], shop_id=r["shop_id"] or "", shop_name=r["shop_name"] or "",
                    source_channel=r["source_channel"] or "", native_link_id=r["native_link_id"] or "", ota_first_seen=r["first_seen"] or "", version=r["version"]))
        os.replace(tmp, out)
        return out, len(rows)

    # ------------------------------------------------------------ 覆盖度（报告/看板用）
    def coverage(self, since: str = "") -> list[dict]:
        """每个平台：最近一次采集状态、最近一次成功时间、本窗口内是否有成功采集、未覆盖对象。"""
        out = []
        for pf in [r["platform"] for r in self.c.execute("select distinct platform from runs")]:
            last = self.c.execute("select * from runs where platform=? and status!='running' order by started_at desc limit 1", (pf,)).fetchone()
            ok = self.c.execute(f"select max(finished_at) t from runs where platform=? and status in ({','.join('?' * len(OK_STATUSES))})",
                                (pf, *OK_STATUSES)).fetchone()["t"]
            part = self.c.execute("select max(finished_at) t from runs where platform=? and status='partial'", (pf,)).fetchone()["t"]
            missed = []
            if last is not None:
                missed = [r["object_key"] for r in self.c.execute(
                    "select object_key from run_objects where run_id=? and status!='ok'", (last["run_id"],))]
            out.append(dict(platform=pf, last_status=last["status"] if last else "", last_run=last["started_at"] if last else "",
                            last_error=last["error"] if last else "", last_success=ok or "", last_partial=part or "",
                            covered_since=bool(ok and ok >= since) if since else bool(ok),
                            expected=last["expected_objects"] if last else 0, done=last["done_objects"] if last else 0, missed=missed[:50]))
        return out
