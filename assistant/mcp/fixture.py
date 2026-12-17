#!/usr/bin/env python3
"""合成测试数据：在 <root>/sentinel/data/ 下生成 sentinel.db 与 collect.db（字段与线上表一致的子集）。

日期相对“今天（北京时间）”生成，所以“最近7天”类问题任何时候跑都有确定答案：
  世纪 最近 7 天：负面 3 条、正面 2 条、中性 1 条（另有 1 条 12 天前的负面，在窗口外）。
用法：python3 fixture.py <root>      （root 下会建 sentinel/data/；已存在的两个库会被覆盖）
"""
import datetime as dt
import os
import sqlite3
import sys

CST = dt.timezone(dt.timedelta(hours=8))
EXPECT = {"self_negative_7d": 3, "self_positive_7d": 2, "self_neutral_7d": 1, "self_total_7d": 6}


def d(n):
    return (dt.datetime.now(CST).date() - dt.timedelta(days=n)).isoformat()


def ts(hours_ago):
    return (dt.datetime.now(CST) - dt.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")


ITEMS = [  # item_id, platform, primary_brand, brands, date(n days ago), title, text, sentiment, category, subtype, risk_level, engagement, url, dup_of, rating_star
    ("i01", "小红书", "世纪", "世纪", 1, "世纪传奇号餐厅", "晚餐排队一小时，菜是凉的，服务员态度差", "负面", "餐饮", "餐食质量", 2, 320, "https://www.xiaohongshu.com/explore/i01", "", None),
    ("i02", "携程", "世纪", "世纪", 2, "", "房间空调坏了没人修，退款也不给，投诉无门", "负面", "服务", "投诉处理", 1, 45, "https://you.ctrip.com/i02", "", 2.0),
    ("i03", "抖音", "世纪", "世纪", 5, "三峡游轮避雷", "世纪荣耀号岸上游被强制购物", "负面", "岸上游", "强制消费", 2, 1800, "https://www.douyin.com/video/i03", "", None),
    ("i04", "小红书", "世纪", "世纪", 3, "世纪绿洲号太美了", "风景很好，房间干净，推荐", "正面", "", "", 0, 210, "https://www.xiaohongshu.com/explore/i04", "", None),
    ("i05", "同程", "世纪", "世纪", 4, "", "服务周到，五星", "正面", "", "", 0, 3, "https://www.ly.com/i05", "", 5.0),
    ("i06", "微博", "世纪", "世纪|长江探索", 6, "", "世纪游轮和长江探索哪个好？", "中性", "", "", 0, 12, "https://weibo.com/i06", "", None),
    ("i07", "携程", "世纪", "世纪", 12, "", "上船手续混乱", "负面", "服务", "登船流程", 3, 8, "https://you.ctrip.com/i07", "", 3.0),
    ("i08", "抖音", "长江探索", "长江探索", 2, "", "长江探索号餐饮一般，性价比低", "负面", "餐饮", "餐食质量", 3, 90, "https://www.douyin.com/video/i08", "", None),
    ("i09", "小红书", "长江探索", "长江探索", 3, "", "长江探索号退改费太高", "负面", "退改", "退改规则", 2, 60, "https://www.xiaohongshu.com/explore/i09", "", None),
    ("i10", "携程", "长江探索", "长江探索", 1, "", "整体不错", "正面", "", "", 0, 1, "https://you.ctrip.com/i10", "", 4.0),
    ("i11", "小红书", "美维", "美维", 2, "", "美维凯娜号晕船严重", "负面", "船舶设施", "晃动", 3, 40, "https://www.xiaohongshu.com/explore/i11", "", None),
]


def build(root):
    data = os.path.join(root, "sentinel", "data")
    os.makedirs(data, exist_ok=True)
    for f in ("sentinel.db", "collect.db"):
        for suf in ("", "-wal", "-shm"):
            p = os.path.join(data, f + suf)
            if os.path.exists(p):
                os.remove(p)
    s = sqlite3.connect(os.path.join(data, "sentinel.db"))
    s.executescript("""
    create table items(item_id text, source_type text, platform text, primary_brand text, brands text, ships text, date text, title text, text text,
      url text, rating real, engagement real, sentiment text, category text, subtype text, risk_level int, risk_reasons_item text, event_id text,
      dup_of text, info_status text, collected_at text, rating_star real, needs_review int);
    create table events(event_id text, brand text, category text, subtype text, ship text, platforms text, n_items int, n_negative int,
      n_independent int, max_in_window int, first_date text, last_date text, total_engagement real, risk_level int, risk_reasons text,
      dept text, problem_type text, route text, rep_item_id text, rep_url text, rep_platform text, rep_text text, rep_date text, item_ids text);
    create table cases(case_id text primary key, event_id text unique, created_at text, updated_at text, risk_level int, brand text, category text,
      subtype text, problem_type text, ship text, route text, product text, voyage text, platforms text, rep_url text, rep_text text, rep_date text,
      snapshot text, dept text, owner text, progress text, verification text, ai_verification text, measures text, follow_up text, heat_change text,
      new_complaints int, result text, archived_at text, origin text);
    create table case_log(id integer primary key autoincrement, case_id text, ts text, actor text, action text, note text);
    create table alerts(alert_id text primary key, event_id text, created_at text, level int, reason text, payload text, channel text, send_status text, sent_at text, error text);
    create table watch_hits(watch_id text, item_id text, platform text, source_type text, date text, url text, level int, basis text, owner text, rule text, snippet text, groups text);
    """)
    ev_of = {"i02": "E1", "i01": "E2", "i03": "E3", "i09": "E4"}
    for r in ITEMS:
        iid, pf, pb, br, n, title, text, sent, cat, sub, lv, eng, url, dup, star = r
        s.execute("insert into items values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (iid, "评价" if pf in ("携程", "同程") else "内容", pf, pb, br, "", d(n), title, text, url, star, eng, sent, cat, sub, lv,
                   "", ev_of.get(iid, ""), dup, "新发现", ts(2), star, 0))
    s.executemany("insert into events(event_id, brand, category, subtype, ship, platforms, n_items, n_negative, n_independent, first_date, last_date, risk_level, risk_reasons, rep_url, rep_text) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
        ("E1", "世纪", "服务", "投诉处理", "", "携程", 1, 1, 1, d(2), d(2), 1, "退款纠纷+投诉无门", "https://you.ctrip.com/i02", "房间空调坏了没人修，退款也不给"),
        ("E2", "世纪", "餐饮", "餐食质量", "世纪传奇号", "小红书", 1, 1, 1, d(1), d(1), 2, "高互动负面", "https://www.xiaohongshu.com/explore/i01", "晚餐排队一小时"),
        ("E3", "世纪", "岸上游", "强制消费", "世纪荣耀号", "抖音", 1, 1, 1, d(5), d(5), 2, "强制消费", "https://www.douyin.com/video/i03", "岸上游被强制购物"),
        ("E4", "长江探索", "退改", "退改规则", "", "小红书", 1, 1, 1, d(3), d(3), 2, "退改投诉", "https://www.xiaohongshu.com/explore/i09", "退改费太高"),
    ])
    s.execute("insert into cases(case_id, event_id, created_at, updated_at, risk_level, brand, category, subtype, platforms, rep_url, rep_text, dept, owner, progress, verification) "
              "values('C001','E1',?,?,1,'世纪','服务','投诉处理','携程','https://you.ctrip.com/i02','房间空调坏了没人修','客服','王经理','处理中','待核实')", (ts(40), ts(5)))
    s.execute("insert into cases(case_id, event_id, created_at, updated_at, risk_level, brand, category, subtype, platforms, dept, progress) "
              "values('C000','E0',?,?,3,'世纪','服务','登船流程','携程','客服','已归档')", (ts(400), ts(300)))
    s.execute("insert into case_log(case_id, ts, actor, action, note) values('C001',?,'王经理','联系客户','已电话联系，安排退款')", (ts(5),))
    s.execute("insert into watch_hits values('W1','i03','抖音','内容',?, 'https://www.douyin.com/video/i03',2,'强制消费关键词','品牌部','r','岸上游被强制购物','[]')", (d(5),))
    s.commit(); s.close()

    c = sqlite3.connect(os.path.join(data, "collect.db"))
    c.executescript("""
    create table runs(run_id text primary key, platform text, started_at text, finished_at text, status text, window_from text, window_to text,
      expected_objects int, done_objects int, rows int, new_rows int, updated_rows int, error text, detail text);
    create table run_objects(run_id text, platform text, object_key text, brand text, status text, rows int, new_rows int, updated_rows int, oldest text, newest text, error text, ts text, primary key(run_id, object_key));
    create table reviews(platform text, review_id text, object_id text, brand text, content text, publish_time text, rating_5 real, url text, primary key(platform, review_id));
    create table product_snapshots(platform text, object_id text, snapshot_date text, dep_city text, queries text, title text, brand text, ship text, vendor text,
      price real, original_price real, sold_total int, sold_90d int, sold_15d int, score real, review_count int, url text, extra text, collected_at text,
      primary key(platform, object_id, snapshot_date, dep_city));
    create table index_daily(date text, provider text, platform text, metric text, keyword text, brand text, region text, device text, value real, status text, method_version text, collected_at text);
    create table social_items(platform text, item_id text, kind text, title text, text text, publish_time text, url text, likes int, first_seen text, last_seen text, primary key(platform, item_id));
    create table hotlist_snapshots(ts text, platform text, board text, rank int, word text, hot_value real, url text, matched_brand text, matched_term text);
    create table tikhub_calls(ts text, day text, run_id text, endpoint text, cost real, http_status int, ok int, note text);
    """)
    c.executemany("insert into runs(run_id, platform, started_at, finished_at, status, expected_objects, done_objects, rows, new_rows, error) values(?,?,?,?,?,?,?,?,?,?)", [
        ("r1", "同程", ts(30), ts(29), "ok", 5, 5, 40, 3, ""), ("r2", "同程", ts(6), ts(5), "ok", 5, 5, 42, 2, ""),
        ("r3", "飞猪", ts(7), ts(7), "failed", 4, 1, 0, 0, "滑块验证，需人工登录"),
    ])
    c.executemany("insert into reviews values(?,?,?,?,?,?,?,?)", [
        ("同程", "rv1", "p1", "世纪", "很好", d(3), 5.0, "https://www.ly.com/rv1"), ("同程", "rv2", "p1", "世纪", "一般", d(8), 3.0, "https://www.ly.com/rv2")])
    c.executemany("insert into product_snapshots(platform, object_id, snapshot_date, dep_city, title, brand, ship, price, sold_90d, score, review_count, url) values(?,?,?,?,?,?,?,?,?,?,?,?)", [
        ("去哪儿", "p1", d(1), "重庆", "世纪传奇号 重庆-宜昌 4晚5天", "世纪", "世纪传奇号", 3999, 120, 4.8, 860, "https://touch.qunar.com/p1"),
        ("去哪儿", "p2", d(1), "重庆", "长江探索号 重庆-宜昌", "长江探索", "长江探索号", 4599, 80, 4.7, 400, "https://touch.qunar.com/p2"),
        ("去哪儿", "p1", d(2), "重庆", "世纪传奇号 重庆-宜昌 4晚5天", "世纪", "世纪传奇号", 4099, 118, 4.8, 850, "https://touch.qunar.com/p1"),
    ])
    for n in range(14):
        c.execute("insert into index_daily values(?,?,?,?,?,?,?,?,?,?,?,?)", (d(n), "baidu", "百度", "search_index", "世纪游轮", "世纪", "全国", "all",
                                                                          None if n == 3 else 100 + n, "missing" if n == 3 else "ok", "v1", ts(1)))
    c.execute("insert into social_items values('抖音','s1','post','世纪游轮vlog','三峡之旁',?, 'https://www.douyin.com/video/s1', 99, ?, ?)", (d(1), ts(20), ts(2)))
    c.executemany("insert into hotlist_snapshots values(?,?,?,?,?,?,?,?,?)", [
        (ts(3), "微博", "热搜", 18, "长江游轮强制购物", 120000, "https://s.weibo.com/x", "世纪", "强制购物"),
        (ts(1), "微博", "热搜", 12, "长江游轮强制购物", 230000, "https://s.weibo.com/x", "世纪", "强制购物"),
        (ts(2), "抖音", "热榜", 5, "某明星官宣", 999999, "", "", ""),
        (ts(100), "微博", "热搜", 30, "旧闻", 1000, "", "长江行", "长江行")])
    c.execute("insert into tikhub_calls values(?,?,?,?,?,?,?,?)", (ts(1), dt.datetime.now(CST).date().isoformat(), "t1", "/x", 0.01, 200, 1, ""))
    c.commit(); c.close()
    return data


if __name__ == "__main__":
    root = sys.argv[1] if len(sys.argv) > 1 else "./fixture-root"
    print(build(root))
