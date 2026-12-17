"""各平台解析：搜索、评论、热榜、账号候选、批量互动数。"""
import th_fixtures as F
import th_platforms as PL


class Stub:
    """最小客户端：get/post 直接返回给定响应。"""

    def __init__(self, resp):
        self.resp = resp
        self.calls = []

    def _r(self, path, params):
        self.calls.append((path, params))
        r = self.resp(path, params) if callable(self.resp) else self.resp
        return r

    def get(self, path, params=None):
        return self._r(path, params)

    def post(self, path, body=None):
        return self._r(path, body)


def test_douyin_search_and_comments():
    posts, nxt = PL.dy_search(Stub(F.douyin_search()), "世纪游轮", 48, None)
    assert len(posts) == 2 and nxt is None
    p = posts[0]
    assert p["native_id"] == "7000000000000000001" and p["url"] == "https://www.douyin.com/video/7000000000000000001"
    assert p["likes"] == 10 and p["comments"] == 3 and p["collects"] == 2 and p["publish_time"]
    assert p["author_name"] == "" and len(p["author_hash"]) == 12          # 普通用户只存摘要
    cm = PL.dy_comments(Stub(F.douyin_comments(p["native_id"])), p)
    assert [c["native_id"] for c in cm] == ["7100000000000000001", "7100000000000000002"]
    assert cm[0]["parent_item_id"] == p["item_id"] and "世纪游轮" in cm[0]["parent_text"] and cm[0]["kind"] == "comment"
    assert cm[0]["author_name"] == "" and cm[0]["likes"] == 5


def test_douyin_window_param():
    stub = Stub(F.douyin_search())
    PL.dy_search(stub, "q", 24, None)
    assert stub.calls[0][1]["publish_time"] == "1"
    PL.dy_search(stub, "q", 100, None)
    assert stub.calls[1][1]["publish_time"] == "7"


def test_xhs_kuaishou_weibo_bili_zhihu():
    xs, nxt = PL.xhs_search(Stub(F.xhs_search()), "q", 48, None)
    assert [p["native_id"] for p in xs] == ["6b0000000000000000000001", "6b0000000000000000000002"] and nxt["page"] == 2
    assert xs[0]["title"].startswith("测试笔记") and xs[0]["collects"] == 6 and xs[0]["url"].endswith(xs[0]["native_id"])
    ks, nxt = PL.ks_search(Stub(F.kuaishou_search()), "q", 48, None)
    assert ks[0]["native_id"] == "5200000000000000001" and ks[0]["views"] == 900 and nxt is None
    wb, _ = PL.wb_search(Stub(F.weibo_search()), "q", 48, None)
    assert wb[0]["native_id"] == "5376000000000001" and wb[0]["url"] == "https://weibo.com/6000000001/AbCdEf" and wb[0]["extra"]["uid"] == "6000000001"
    assert wb[0]["publish_time"][11:16] == "10:00"
    bl, _ = PL.bili_search(Stub(F.bilibili_search()), "q", 48, None)
    assert bl[0]["native_id"] == "BV1TEST00001" and bl[0]["title"] == "测试世纪游轮vlog" and bl[0]["comments"] == 2
    zh, _ = PL.zh_search(Stub(F.zhihu_search()), "q", 48, None)
    assert [p["native_id"] for p in zh] == ["answer:1960000000000000001", "article:635500000"]
    assert zh[0]["url"] == "https://www.zhihu.com/question/555/answer/1960000000000000001" and zh[0]["text"] == "测试回答：世纪游轮 船上安静"
    assert zh[1]["author_name"] == "测试机构号" and zh[0]["author_name"] == ""          # 机构号保留名称


def test_zhihu_filter_fallback():
    from th_client import RequestFailed

    def resp(path, params):
        if "time_interval" in params:
            raise RequestFailed("bad filter", 400)
        return F.zhihu_search()
    stub = Stub(resp)
    posts, _ = PL.zh_search(stub, "q", 48, None)
    assert len(posts) == 2 and len(stub.calls) == 2


def test_comments_other_platforms():
    post = dict(platform="xhs", native_id="6b0000000000000000000001", item_id="i1", title="t", text="x", url="u")
    assert PL.xhs_comments(Stub(F.xhs_comments(post["native_id"])), post)[0]["native_id"] == "6c0000000000000000000001"
    post = dict(platform="kuaishou", native_id="5200000000000000001", item_id="i2", title="", text="x", url="u")
    assert PL.ks_comments(Stub(F.kuaishou_comments(post["native_id"])), post)[0]["likes"] == 7
    post = dict(platform="weibo", native_id="5376000000000001", item_id="i3", title="", text="x", url="u")
    c = PL.wb_comments(Stub(F.weibo_comments(post["native_id"])), post)[0]
    assert c["text"] == "测试微博评论" and c["publish_time"]
    post = dict(platform="bilibili", native_id="BV1TEST00001", item_id="i4", title="", text="x", url="u")
    assert PL.bili_comments(Stub(F.bilibili_comments("x")), post)[0]["native_id"] == "325000000001"
    post = dict(platform="zhihu", native_id="answer:1960000000000000001", item_id="i5", title="", text="x", url="u", extra={"zh_type": "answer"})
    st = Stub(F.zhihu_comments("x"))
    assert PL.zh_comments(st, post)[0]["text"] == "测试知乎评论" and st.calls[0][1]["answer_id"] == "1960000000000000001"
    art = dict(post, native_id="article:1", extra={"zh_type": "article"})
    assert PL.zh_comments(Stub(F.zhihu_comments("x")), art) == []        # 文章没有评论接口


def test_wechat_items_detail_stats():
    ch, _ = PL.wxch_search(Stub(F.wxch_search()), "q", 48, None)
    p = ch[0]
    assert p["native_id"] == "finderobjTEST0001" and p["extra"]["export_id"] == "export/TESTEXPORT1" and p["author_name"] == "测试企业号"
    d = PL.wxch_detail(Stub(F.wxch_detail()), p)
    assert d["object_id"] == "14300000000000001" and d["likes"] == 12
    p["extra"]["object_id"] = d["object_id"]
    assert PL.wxch_comments(Stub(F.wxch_comments()), p)[0]["text"] == "测试视频号评论"
    mp, _ = PL.wxmp_search(Stub(F.wxmp_search()), "q", 48, None)
    assert mp[0]["url"].startswith("https://mp.weixin.qq.com/") and mp[0]["author_name"] == "测试公众号"
    s = PL.wxmp_stats(Stub(F.wxmp_stats()), mp[0]["url"])
    assert s["views"] == 1234 and s["likes"] == 7


def test_hotlist_parsers():
    d = PL.parse_hotlist("douyin", "热搜", F.hot_douyin())
    assert [x["rank"] for x in d] == [1, 2, 3, 4] and d[1]["word"] == "世纪游轮测试热词"
    s = PL.parse_hotlist("douyin", "搜索热榜", F.hot_douyin_search())
    assert s[1] == dict(rank=2, word="美维凯悦测试", hot_value=90, url="")
    w = PL.parse_hotlist("weibo", "热搜", F.hot_weibo())
    assert w[1]["hot_value"] == 12345 and w[1]["url"].startswith("https://s.weibo.com/weibo")
    z = PL.parse_hotlist("zhihu", "热榜", F.hot_zhihu())
    assert z[0]["hot_value"] == 9330000 and z[0]["url"] == "https://www.zhihu.com/question/1"
    k = PL.parse_hotlist("kuaishou", "热榜", F.hot_kuaishou())
    assert {x["rank"] for x in k} == {0, 1}


def test_discover_users_douyin_weibo():
    def resp(path, params):
        if path.endswith("fetch_user_search_v2"):
            return F.douyin_user_search()
        return F.douyin_profile(params["sec_user_id"])
    c = PL.discover_users(Stub(resp), "douyin", "美维游轮", 3)
    assert c[0]["id"] == "MS4wOFFICIAL" and c[0]["org"] and c[0]["followers"] == 150000 and c[0]["verify_label"] == "重庆美维游轮有限公司"
    assert not c[1]["org"]

    def resp2(path, params):
        return F.weibo_user_search() if path.endswith("fetch_user_search") else F.weibo_user_info()
    w = PL.discover_users(Stub(resp2), "weibo", "美维游轮", 3)
    assert w[0]["verify_label"] == "美维系列游轮官方微博" and w[0]["org"] and w[0]["followers"] == 22807


def test_track_stats_and_url_ids():
    s = PL.track_stats(Stub(lambda p, q: F.douyin_multi_stats(q["aweme_ids"].split(","))), "douyin", ["1", "2"])
    assert s["1"]["likes"] == 999 and s["2"]["views"] == 50000 and s["1"]["comments"] is None
    w = PL.track_stats(Stub(F.weibo_status_detail()), "weibo", ["5"])
    assert w["5"] == dict(likes=20, comments=30, shares=40)
    assert PL.native_from_url("douyin", "https://www.douyin.com/video/7123") == "7123"
    assert PL.native_from_url("xhs", "https://www.xiaohongshu.com/explore/6b0000000000000000000001?x=1") == "6b0000000000000000000001"
    assert PL.native_from_url("bilibili", "https://www.bilibili.com/video/BV1TEST00001") == "BV1TEST00001"


def test_account_posts_weibo_skips_retweeted_original():
    resp = F.wrap({"cards": [{"mblog": {"idstr": "100", "text": "测试官方原创", "created_at": "Mon Dec 14 14:25:30 +0800 2026", "attitudes_count": 3,
                                        "user": {"idstr": "999", "screen_name": "x"},
                                        "retweeted_status": {"idstr": "200", "text": "别人的原帖", "created_at": "Mon Dec 14 10:00:00 +0800 2026"}}}]})
    posts = PL.account_posts(Stub(resp), "weibo", {"id": "6626307798"})
    assert [p["native_id"] for p in posts] == ["100"] and posts[0]["likes"] == 3 and posts[0]["url"] == "https://weibo.com/6626307798/100"
