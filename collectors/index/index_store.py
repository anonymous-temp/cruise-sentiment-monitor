"""搜索指数入库：sentinel/data/collect.db 的 index_daily 表（与 OTA 采集同库，CRUISE_COLLECT_DB 可改），
台账复用 collectors/ota/store.py 的 runs / run_objects，百度指数 API 的付费任务记录在 index_api_tasks。

- 主键 (date, provider, metric, keyword, region, device)，重复写入幂等。
- 状态只升不降：ok > not_indexed > missing。已有 ok 值不会被后来一次失败/缺失覆盖；新的 ok 会覆盖旧 ok（平台回补修正）。
- 未收录/缺失 value 一律为 NULL，绝不写 0。
"""
from __future__ import annotations

import csv
import json
import os
import sqlite3
from typing import Iterable, Optional

import idx_common as C
from idx_common import IndexRow, now_iso

import store as ota_store            # collectors/ota/store.py（idx_common 已把 collectors/ota 放进 sys.path）

SCHEMA = """
create table if not exists index_daily(
  date text not null, provider text not null, platform text, metric text not null, keyword text not null, brand text,
  region text not null, device text not null, value real, status text not null, method_version text, collected_at text,
  primary key(date, provider, metric, keyword, region, device));
create index if not exists ix_index_daily_kw on index_daily(keyword, metric, date);
create table if not exists index_api_tasks(
  task_key text primary key, provider text, task_id text, request text, status text, quota_freeze int, quota_cost int,
  result_path text, created_at text, updated_at text, error text);
"""
RANK = {"missing": 0, "not_indexed": 1, "ok": 2}
COLS = ["date", "provider", "platform", "metric", "keyword", "brand", "region", "device", "value", "status", "method_version", "collected_at"]


def resolve_db(path: Optional[str] = None) -> str:
    return path or os.environ.get("CRUISE_COLLECT_DB") or ota_store.DB


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    c = ota_store.connect(resolve_db(path))       # 建好 OTA 的 runs/run_objects 等表
    c.executescript(SCHEMA)
    return c


class IndexStore:
    def __init__(self, path: Optional[str] = None):
        self.path = resolve_db(path)
        self.c = connect(self.path)
        self.ledger = ota_store.Store(self.path)

    # ------------------------------------------------------------ 指数行
    def upsert(self, rows: Iterable[IndexRow]) -> dict:
        new = upd = same = kept = 0
        with self.c:
            for r in rows:
                r.normalized()
                key = (r.date, r.provider, r.metric, r.keyword, r.region, r.device)
                old = self.c.execute("select value, status, brand, platform, method_version from index_daily where date=? and provider=? and metric=?"
                                     " and keyword=? and region=? and device=?", key).fetchone()
                vals = [getattr(r, k) for k in COLS]
                if old is None:
                    self.c.execute(f"insert into index_daily({','.join(COLS)}) values({','.join('?' * len(COLS))})", vals)
                    new += 1
                    continue
                if RANK[r.status] < RANK[old["status"]]:
                    kept += 1                 # 不用更差的结果覆盖已有数据
                    continue
                if (old["value"], old["status"], old["brand"], old["platform"], old["method_version"]) == (r.value, r.status, r.brand, r.platform, r.method_version):
                    same += 1
                    continue
                self.c.execute("update index_daily set platform=?, brand=?, value=?, status=?, method_version=?, collected_at=?"
                               " where date=? and provider=? and metric=? and keyword=? and region=? and device=?",
                               (r.platform, r.brand, r.value, r.status, r.method_version, r.collected_at, *key))
                upd += 1
        return dict(new=new, updated=upd, unchanged=same, kept_better=kept)

    # ------------------------------------------------------------ 台账（runs / run_objects，与 OTA 同表）
    def start_run(self, ledger_platform: str, window_from: str, window_to: str) -> str:
        return self.ledger.start_run(ledger_platform, window_from, window_to)

    def finish_run(self, run_id: str, status: str, expected: int, error: str = "", detail: Optional[dict] = None) -> dict:
        return self.ledger.finish_run(run_id, status, expected, error, detail)

    def object_result(self, run_id: str, ledger_platform: str, object_key: str, brand: str, status: str, rows: list[IndexRow],
                      stats: Optional[dict] = None, note: str = "") -> None:
        """一个关键词（×指标×设备）的覆盖情况。未收录也算“成功观测”（status=ok，note 写 not_indexed）。"""
        dates = sorted(r.date for r in rows if r.status == "ok")
        st = stats or {}
        self.ledger.c.execute("insert or replace into run_objects values(?,?,?,?,?,?,?,?,?,?,?,?)",
                              (run_id, ledger_platform, object_key, brand, status, len(rows), st.get("new", 0), st.get("updated", 0),
                               dates[0] if dates else "", dates[-1] if dates else "", note[:300], now_iso()))
        self.ledger.c.commit()

    # ------------------------------------------------------------ API 付费任务（防止重复提交）
    def task_get(self, task_key: str) -> Optional[dict]:
        r = self.c.execute("select * from index_api_tasks where task_key=?", (task_key,)).fetchone()
        return dict(r) if r else None

    def task_put(self, task_key: str, **kw) -> None:
        old = self.task_get(task_key) or {}
        row = {**old, **kw, "task_key": task_key, "updated_at": now_iso()}
        row.setdefault("created_at", now_iso())
        cols = ["task_key", "provider", "task_id", "request", "status", "quota_freeze", "quota_cost", "result_path", "created_at", "updated_at", "error"]
        with self.c:
            self.c.execute(f"insert or replace into index_api_tasks({','.join(cols)}) values({','.join('?' * len(cols))})", [row.get(k) for k in cols])

    def tasks_open(self, provider: str = "baidu_api") -> list[dict]:
        return [dict(r) for r in self.c.execute("select * from index_api_tasks where provider=? and status not in ('parsed','abandoned')"
                                                " order by created_at", (provider,))]

    # ------------------------------------------------------------ 导出
    def export_csv(self, path: Optional[str] = None) -> tuple[str, int]:
        out = path or C.EXPORT_CSV
        os.makedirs(os.path.dirname(out), exist_ok=True)
        rows = self.c.execute(f"select {','.join(COLS)} from index_daily order by keyword, provider, metric, device, region, date").fetchall()
        tmp = out + ".tmp"
        with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(COLS)
            for r in rows:
                w.writerow(["" if r[k] is None else r[k] for k in COLS])
        os.replace(tmp, out)
        return out, len(rows)

    def close(self) -> None:
        for c in (self.c, self.ledger.c):
            try:
                c.close()
            except Exception:
                pass


def load_index_daily(db_path: Optional[str] = None):
    """index_daily 全表 → pandas.DataFrame（date 为 datetime64，value 为 float，未收录/缺失为 NaN）。

    给 sentinel/analytics.py brandpower() 的“搜索指数”列用。注意：
    - 不同关键词、不同平台/指标的值不能相加（各词单独归一化），只能各自比较趋势；
    - status != 'ok' 的行 value 为空，基期为 0/空时不计算增长率。
    """
    import pandas as pd
    p = resolve_db(db_path)
    cols = COLS
    if not os.path.exists(p):
        return pd.DataFrame(columns=cols)
    c = sqlite3.connect(p)
    try:
        has = c.execute("select name from sqlite_master where name='index_daily'").fetchone()
        df = pd.read_sql(f"select {','.join(cols)} from index_daily", c) if has else pd.DataFrame(columns=cols)
    finally:
        c.close()
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    return df


def period_summary(df, freq: str = "M", device: str = "all"):
    """按 月(M)/季(Q)/年(Y) 汇总：每个（平台, 来源, 指标, 关键词）一行，给“日均值 + 覆盖天数”。

    - 只对 status='ok' 的天求均值；全周期都未收录 → 状态“未收录”，日均值为空（不是 0）；
    - 绝不跨关键词/跨平台相加（各词指数各自归一化，加总没有意义）——品牌层面请选定代表词或并列展示；
    - 覆盖天数 < 周期天数时由报告标注“数据不完整”。
    """
    import pandas as pd
    cols = ["周期", "platform", "provider", "metric", "keyword", "brand", "region", "device", "日均值", "有效天数", "未收录天数", "缺失天数", "状态"]
    if df is None or not len(df):
        return pd.DataFrame(columns=cols)
    d = df[(df["device"] == device) & df["date"].notna()].copy()
    if not len(d):
        return pd.DataFrame(columns=cols)
    d["周期"] = d["date"].dt.to_period({"M": "M", "Q": "Q", "Y": "Y"}[freq]).astype(str)
    keys = ["周期", "platform", "provider", "metric", "keyword", "brand", "region", "device"]
    g = d.groupby(keys, dropna=False)
    out = g.apply(lambda x: pd.Series({
        "日均值": round(float(x.loc[x.status == "ok", "value"].mean()), 1) if (x.status == "ok").any() else None,
        "有效天数": int((x.status == "ok").sum()),
        "未收录天数": int((x.status == "not_indexed").sum()),
        "缺失天数": int((x.status == "missing").sum()),
    }), include_groups=False).reset_index()
    out["状态"] = out.apply(lambda r: "正常" if r["有效天数"] else ("未收录" if r["未收录天数"] else "缺失"), axis=1)
    return out[cols]


def growth_rate(cur: Optional[float], base: Optional[float]) -> Optional[float]:
    """环比/同比增长率（%）。基期为 0 或缺失时返回 None（不计算，不当作无穷大或 0）。"""
    if cur is None or base is None or base == 0 or cur != cur or base != base:
        return None
    return round((cur - base) / base * 100, 1)


def task_request_json(body: dict) -> str:
    return json.dumps(body, ensure_ascii=False, sort_keys=True)
