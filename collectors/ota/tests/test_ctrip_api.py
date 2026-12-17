"""携程公开点评接口：按时间倒序翻页、窗口截止、入库版本、商家回复、遇验证即停、导出（合成响应，不发网络请求）。"""
import csv
import json

import ctrip_api as X

SHIP = {"ship": "世纪梦想号", "brand": "世纪", "ship_id": 7631, "slug": "century_cruises-century_vision"}


def _ms(day):   # 北京时间中午
    import datetime as dt
    return int(dt.datetime.fromisoformat(f"{day}T12:00:00+08:00").timestamp() * 1000)


def _c(i, day, score=5.0, text=None, reply=None):
    c = {"commentId": 1000 + i, "content": text or f"第{i}条点评，船很好", "commentTime": _ms(day), "score": score, "likeAmount": i % 3,
         "userId": f"user{i}", "tourTypeInfo": {"tourTypeName": "陪同父母"},
         "subItems": [{"title": "邮轮餐饮", "score": score}, {"title": "岸上活动", "score": 4.0}]}
    if reply:
        c["replies"] = [{"content": reply, "replyTime": _ms(day)}]
    return c


class FakeAPI:
    def __init__(self, pages, total=None, raw=None):
        self.pages, self.calls, self.total, self.raw = pages, [], total, raw

    def __call__(self, payload):
        self.calls.append(payload)
        if self.raw is not None:
            return 200, self.raw
        p = payload["paging"]["pageNo"]
        cs = self.pages[p - 1] if p <= len(self.pages) else []
        return 200, json.dumps({"ret": {"code": 0, "msg": "success"}, "totalCount": self.total or sum(map(len, self.pages)), "comments": cs})


def test_sorted_by_time_and_stops_at_window(store, monkeypatch):
    monkeypatch.setattr(X, "load_ships", lambda: [SHIP])
    monkeypatch.setattr(X, "PAGE_SIZE", 3)
    api = FakeAPI([[_c(1, "2026-12-15"), _c(2, "2026-12-14", 2.0, "餐食千篇一律，又咸又油", reply="非常抱歉，已反馈餐厅"), _c(3, "2026-12-10")],
                   [_c(4, "2026-12-09"), _c(5, "2026-12-01"), _c(6, "2026-11-20")],
                   [_c(7, "2026-11-01")]])
    r = X.run("2026-12-05", store=store, post=api, sleep=lambda s: None, log=lambda m: None)
    assert all(c["sortType"] == 1 and c["queryId"] == 7631 for c in api.calls)
    assert len(api.calls) == 2                     # 第 2 页出现窗口外的点评即停，不翻第 3 页
    assert r["status"] == "ok_new" and r["new"] == 4
    row = store.c.execute("select * from reviews where review_id='1002'").fetchone()
    assert row["rating_5"] == 2.0 and row["reply_text"].startswith("非常抱歉") and row["brand"] == "世纪" and row["ship"] == "世纪梦想号"
    assert json.loads(row["raw"])["sub_scores"]["邮轮餐饮"] == 2.0 and "user2" not in row["raw"] and row["author_hash"] != "user2"
    rows = list(csv.DictReader(open(r["export"], encoding="utf-8-sig")))
    assert {x["platform"] for x in rows} == {"携程"} and rows[0]["rating_scale"] == "5star" and r["export"].endswith("ota_ctrip.csv")
    # 重跑幂等；商家回复变化记新版本
    api2 = FakeAPI([[_c(1, "2026-12-15"), _c(2, "2026-12-14", 2.0, "餐食千篇一律，又咸又油", reply="已整改菜单"), _c(3, "2026-12-10")], [_c(4, "2026-12-09"), _c(5, "2026-12-01")]])
    r2 = X.run("2026-12-05", store=store, post=api2, sleep=lambda s: None, log=lambda m: None)
    assert r2["new"] == 0 and r2["updated"] == 1
    assert store.c.execute("select version from reviews where review_id='1002'").fetchone()[0] == 2


def test_risk_page_stops_and_marks_ledger(store, monkeypatch):
    monkeypatch.setattr(X, "load_ships", lambda: [SHIP, dict(SHIP, ship="世纪荣耀号", ship_id=815)])
    api = FakeAPI([], raw="<html>请完成验证码</html>")
    r = X.run("2026-12-05", store=store, post=api, sleep=lambda s: None, log=lambda m: None)
    assert r["status"] == "need_verify" and len(api.calls) == 1        # 第一条船就停，不继续请求第二条


def test_incomplete_when_page_cap_hit(store, monkeypatch):
    monkeypatch.setattr(X, "load_ships", lambda: [SHIP])
    monkeypatch.setattr(X, "PAGE_SIZE", 2)
    api = FakeAPI([[_c(1, "2026-12-15"), _c(2, "2026-12-14")], [_c(3, "2026-12-13"), _c(4, "2026-12-12")]])
    r = X.run("2026-01-01", max_pages=1, store=store, post=api, sleep=lambda s: None, log=lambda m: None)
    assert r["status"] == "partial"                # 没读到窗口起点：不算完整
