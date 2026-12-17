"""采集公共层的离线测试：版本化入库、台账状态、导出、映射、快照去重。不访问网络。"""
import csv

import pytest

from base import BaseCrawler
from common import AuthExpired, Blocked, ProductSnapshot, Review, Target, apply_mapping, fingerprint, infer_brand_ship, norm_date
from notify import Notifier


def rev(content="船很好", rid="r1", reply="", rating=5, pt="2026-12-10"):
    return Review(platform="同程", review_id=rid, object_type="ship", object_id="182", content=content, publish_time=pt,
                  rating_raw=rating, rating_scale="5star", rating_5=rating, reply_text=reply, brand="世纪", ship="世纪梦想号")


T = Target(platform="同程", object_type="ship", object_id="182", title="世纪梦想号", brand="世纪", ship="世纪梦想号")


def test_versioning(store):
    rid = store.start_run("同程", "2026-12-08", "2026-12-15")
    assert store.save_object(rid, "同程", T, [rev()]) == dict(rows=1, new=1, updated=0)
    assert store.save_object(rid, "同程", T, [rev()]) == dict(rows=1, new=0, updated=0)
    assert store.save_object(rid, "同程", T, [rev(reply="感谢")]) == dict(rows=1, new=0, updated=1)
    vs = store.c.execute("select version, reply_text from review_versions order by version").fetchall()
    assert [tuple(v) for v in vs] == [(1, ""), (2, "感谢")]
    assert store.cursor("同程", T.key) == "2026-12-10"


def test_failed_object_rolls_back(store):
    rid = store.start_run("同程", "", "")
    bad = rev(); bad.raw = {"x": object()}      # to_row 可以序列化；用不可绑定的值制造写入失败
    bad.likes = object()
    with pytest.raises(Exception):
        store.save_object(rid, "同程", T, [rev(rid="ok1"), bad])
    assert store.c.execute("select count(*) from reviews").fetchone()[0] == 0
    assert store.cursor("同程", T.key) == ""


def test_export_stable_ids(store):
    rid = store.start_run("同程", "", "")
    store.save_object(rid, "同程", T, [rev(), rev(rid="r2", content="餐饮一般", rating=3)])
    p1, n = store.export_ext("同程")
    ids1 = [r["item_id"] for r in csv.DictReader(open(p1, encoding="utf-8-sig"))]
    store.save_object(rid, "同程", T, [rev(reply="谢谢")])
    p2, _ = store.export_ext("同程")
    rows = list(csv.DictReader(open(p2, encoding="utf-8-sig")))
    assert n == 2 and [r["item_id"] for r in rows] == ids1
    assert {r["rating_scale"] for r in rows} == {"5star"} and rows[0]["reply_text"] in ("谢谢", "")


def test_snapshots_not_double_counted(store):
    a = ProductSnapshot(platform="去哪儿", object_id="p1", snapshot_date="2026-12-15", query="三峡游轮", dep_city="上海", sold_15d=30)
    b = ProductSnapshot(platform="去哪儿", object_id="p1", snapshot_date="2026-12-15", query="世纪游轮", dep_city="上海", sold_15d=30)
    store.save_snapshots([a]); store.save_snapshots([b])
    rows = store.c.execute("select queries, sold_15d from product_snapshots").fetchall()
    assert len(rows) == 1 and rows[0]["queries"] == "三峡游轮|世纪游轮" and rows[0]["sold_15d"] == 30


class Fake(BaseCrawler):
    key, name, needs_login = "tongcheng", "同程", False

    def __init__(self, behaviour, **kw):
        super().__init__(notifier=Notifier(dry_run=True), **kw)
        self.behaviour = behaviour
        self.pacer.lo = self.pacer.hi = 0

    def discover(self, ctx, page):
        return [Target(platform="同程", object_type="ship", object_id=str(i), title=f"世纪{i}", brand="世纪" if i == 0 else "美维") for i in range(3)]

    def fetch_reviews(self, ctx, page, t, since):
        b = self.behaviour(t)
        if isinstance(b, Exception):
            raise b
        for r in b:
            r.object_id = t.object_id
            yield r


def test_ledger_statuses(store, no_browser):
    r = Fake(lambda t: [rev(rid="a" + t.object_id)], store=store).run()
    assert r["status"] == "ok_new" and r["done"] == 3
    r = Fake(lambda t: [rev(rid="a" + t.object_id)], store=store).run()
    assert r["status"] == "ok_no_new"
    r = Fake(lambda t: Blocked("滑块") if t.object_id == "1" else [rev(rid="b" + t.object_id)], store=store).run()
    assert r["status"] == "need_verify"
    r = Fake(lambda t: AuthExpired("失效"), store=store).run()
    assert r["status"] == "auth_expired" and r["done"] == 0


def test_budget_partial(store, no_browser):
    def beh(t):
        f.pacer.wait()
        return [rev(rid="c" + t.object_id)]
    f = Fake(beh, store=store, budget=2)
    r = f.run()
    assert r["status"] == "partial" and r["done"] == 2
    missed = store.coverage()[0]["missed"]
    assert len(missed) == 1


def test_mapping_and_inference(tmp_path, monkeypatch):
    import common
    monkeypatch.setattr(common, "load_yaml", lambda n: {"fliggy": {"mapping": [
        {"object_id": "111", "brand": "世纪", "ship": "世纪荣耀号", "valid_from": "2026-01-01", "valid_to": "2026-06-30"}]}})
    assert apply_mapping("fliggy", "111", on_date="2026-03-01")["mapping_status"] == "已核验"
    m = apply_mapping("fliggy", "111", title="美维凯珍号 宜昌-重庆", on_date="2026-12-01")
    assert m["brand"] == "美维" and m["mapping_status"] == "自动识别"
    assert apply_mapping("fliggy", "999", title="长江三峡游轮4天3晚")["brand"] == ""
    assert infer_brand_ship("世纪梦想号游轮")[0] == "世纪"
    assert infer_brand_ship("世纪梦想 vs 美维凯珍")[0] == ""      # 多品牌冲突 → 不猜


def test_dates_and_fingerprint():
    assert norm_date(1765756800000).startswith("2025-12-15")
    assert norm_date("2026/12/1 08:05") == "2026-12-01T08:05:00"
    assert norm_date("2026年12月3日") == "2026-12-03"
    assert fingerprint("同程", "1", "2026-12-01", "a b") == fingerprint("同程", "1", "2026-12-01 10:00", "ab")


def test_dated_mapping_by_review_date(store, no_browser, monkeypatch):
    """更名/转手的船：按点评发布日期套用归属期映射。"""
    f = Fake(lambda t: [], store=store)
    f.targets_cfg = {"mapping": [{"object_id": "182", "brand": "世纪", "ship": "世纪神话号", "valid_to": "2026-06-30"},
                                 {"object_id": "182", "brand": "楚天", "ship": "长江神话", "valid_from": "2026-07-01"},
                                 {"object_id": "633", "brand": "世纪", "verified_on": "2026-12-15"}]}
    t = Target(platform="同程", object_type="ship", object_id="182", title="长江神话号", brand="楚天", mapping_status="自动识别")
    assert f.review(t, review_id="a", content="x", publish_time="2026-03-01").brand == "世纪"
    assert f.review(t, review_id="b", content="x", publish_time="2026-09-01").brand == "楚天"
    t2 = Target(platform="同程", object_type="ship", object_id="633", title="世纪凯歌号", brand="世纪", mapping_status="已核验")
    assert f.review(t2, review_id="c", content="x", publish_time="2025-01-01").mapping_status == "已核验"


def test_snapshot_partial_marks_run(store, no_browser):
    class Snap(Fake):
        def snapshots(self, ctx, page, targets):
            self.snapshot_partial = True
            return [ProductSnapshot(platform="去哪儿", object_id="p", snapshot_date="2026-12-15", dep_city="上海")]
    r = Snap(lambda t: [rev(rid="s" + t.object_id)], store=store).run()
    assert r["status"] == "partial"
