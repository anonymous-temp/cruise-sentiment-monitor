"""入库与导出：幂等 upsert、未收录不写 0、状态只升不降、台账、load_index_daily、关键词配置约束。"""
import csv
import math

import pytest

import idx_common as C
from idx_common import IndexRow, Keyword, not_indexed_rows
from index_store import growth_rate, load_index_daily


def row(d="2026-12-10", v=100.0, st="ok", kw="世纪游轮", dev="all", prov="baidu_web", metric="search_index"):
    return IndexRow(d, prov, "百度", metric, kw, "世纪", "全国", dev, v, st, "test")


def test_upsert_idempotent(idx):
    rows = [row(), row("2026-12-11", 120.0), row(dev="pc", v=30.0)]
    assert idx.upsert(rows)["new"] == 3
    again = idx.upsert([row(), row("2026-12-11", 120.0), row(dev="pc", v=30.0)])
    assert again == dict(new=0, updated=0, unchanged=3, kept_better=0)
    assert idx.c.execute("select count(*) from index_daily").fetchone()[0] == 3
    # 平台回补修正：新的 ok 值覆盖旧 ok 值
    assert idx.upsert([row(v=101.0)])["updated"] == 1
    assert idx.c.execute("select value from index_daily where date='2026-12-10' and device='all'").fetchone()[0] == 101.0


def test_not_indexed_never_zero(idx):
    r = row(v=0.0, st="not_indexed", kw="世纪绿洲")
    idx.upsert([r])
    got = idx.c.execute("select value, status from index_daily where keyword='世纪绿洲'").fetchone()
    assert got["value"] is None and got["status"] == "not_indexed"
    rows = not_indexed_rows(Keyword("世纪绿洲", "世纪"), "baidu_api", "百度", "search_index", "2026-12-01", "2026-12-03", ["all", "pc"], "v")
    assert len(rows) == 6 and all(x.value is None and x.status == "not_indexed" for x in rows)


def test_real_zero_kept_and_ok_without_value_is_missing(idx):
    idx.upsert([row(v=0.0), row("2026-12-11", None, "ok")])
    a, b = idx.c.execute("select value, status from index_daily order by date").fetchall()
    assert (a["value"], a["status"]) == (0.0, "ok")            # 已收录词当天真实为 0：保留
    assert (b["value"], b["status"]) == (None, "missing")


def test_status_never_downgraded(idx):
    idx.upsert([row(v=88.0)])
    assert idx.upsert([row(v=None, st="missing")])["kept_better"] == 1
    assert idx.upsert([row(v=None, st="not_indexed")])["kept_better"] == 1
    assert idx.c.execute("select value, status from index_daily").fetchone()[0] == 88.0
    # missing → 之后补到 ok：升级
    idx.upsert([row("2026-12-12", None, "missing")])
    assert idx.upsert([row("2026-12-12", 9.0)])["updated"] == 1


def test_ledger_and_coverage(idx):
    rid = idx.start_run("百度指数", "2026-12-01", "2026-12-14")
    rows = [row()]
    st = idx.upsert(rows)
    idx.object_result(rid, "百度指数", "baidu_web:世纪游轮", "世纪", "ok", rows, st)
    idx.object_result(rid, "百度指数", "baidu_web:世纪绿洲", "世纪", "ok", [], {}, "not_indexed")
    idx.object_result(rid, "百度指数", "baidu_web:三峡游轮", "行业", "need_verify", [], {}, "验证页")
    r = idx.finish_run(rid, "ok", 3)
    assert r["status"] == "partial" and r["done"] == 2 and r["new"] == 1
    cov = {c["platform"]: c for c in idx.ledger.coverage()}
    assert cov["百度指数"]["missed"] == ["baidu_web:三峡游轮"]


def test_export_and_load(idx, tmp_path):
    idx.upsert([row(), row(kw="世纪绿洲", v=None, st="not_indexed")])
    p, n = idx.export_csv()
    assert n == 2 and p == C.EXPORT_CSV
    got = list(csv.DictReader(open(p, encoding="utf-8-sig")))
    assert {g["keyword"]: g["value"] for g in got} == {"世纪游轮": "100.0", "世纪绿洲": ""}
    df = load_index_daily(idx.path)
    assert list(df.columns)[:5] == ["date", "provider", "platform", "metric", "keyword"]
    assert str(df["date"].dtype).startswith("datetime64")
    assert math.isnan(df.loc[df.keyword == "世纪绿洲", "value"].iloc[0])
    assert len(load_index_daily(str(tmp_path / "nothing.db"))) == 0


def test_growth_rate_baseline_zero():
    assert growth_rate(120, 100) == 20.0
    assert growth_rate(5, 0) is None and growth_rate(5, None) is None and growth_rate(None, 3) is None
    assert growth_rate(5, float("nan")) is None


def test_keywords_config():
    kws = C.load_keywords()
    words = [k.keyword for k in kws]
    assert "世纪游轮" in words and not ({"世纪", "梦想", "荣耀"} & set(words))
    assert {k.keyword: k.brand for k in kws}["三峡游轮"] == "行业"
    assert {k.keyword: k.brand for k in kws}["长江黄金游轮"] == "黄金"
    with pytest.raises(ValueError):
        C.load_keywords(only=["世纪"])
    assert [k.keyword for k in C.load_keywords(only=["美维游轮"])] == ["美维游轮"]


def test_date_range_is_t_minus_1():
    s, e = C.date_range(30)
    import datetime as dt
    assert e == (C.today() - dt.timedelta(days=1)).isoformat()
    assert (dt.date.fromisoformat(e) - dt.date.fromisoformat(s)).days == 29


def test_period_summary_no_cross_keyword_sum(idx):
    from index_store import period_summary
    idx.upsert([row("2026-11-30", 100.0), row("2026-12-01", 10.0), row("2026-12-02", 30.0), row("2026-12-03", None, "missing"),
                row("2026-12-01", 999.0, kw="三峡游轮"), row("2026-12-01", 5.0, dev="pc"),
                row("2026-12-01", None, "not_indexed", kw="世纪绿洲"), row("2026-12-02", None, "not_indexed", kw="世纪绿洲")])
    s = period_summary(load_index_daily(idx.path), "M")
    dec = s[s["周期"] == "2026-12"].set_index("keyword")
    assert dec.loc["世纪游轮", "日均值"] == 20.0 and dec.loc["世纪游轮", "有效天数"] == 2 and dec.loc["世纪游轮", "缺失天数"] == 1
    assert dec.loc["三峡游轮", "日均值"] == 999.0                   # 各词单独一行，不与世纪游轮相加
    assert dec.loc["世纪绿洲", "状态"] == "未收录" and math.isnan(dec.loc["世纪绿洲", "日均值"])
    assert set(s["device"]) == {"all"}
