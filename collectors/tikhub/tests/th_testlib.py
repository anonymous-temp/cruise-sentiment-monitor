"""测试工具：假 HTTP（按路径返回合成响应）与默认路由表。conftest 与测试文件共用（模块名带 th_ 前缀，避免与其他目录的 conftest 冲突）。"""
import datetime as dt
import json
import os

import th_common as C
import th_fixtures as F

PGY_FIXTURE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures_pgy")


def load_pgy_fixture(name: str) -> dict:
    with open(os.path.join(PGY_FIXTURE_DIR, name), encoding="utf-8") as f:
        return json.load(f)


def pgy_content_square_fixture() -> dict:
    """加载匿名化夹具并把发布时间平移到近 2 天内，保证测试不受运行日期影响。"""
    j = load_pgy_fixture("pgy_content_square.json")
    now = C.now()
    for i, item in enumerate(j["data"]["data"]["noteList"]):
        t = (now - dt.timedelta(hours=6 + i * 5)).strftime("%Y-%m-%d %H:%M:%S")
        item["noteInfo"]["notePublishTime"] = t
    return j


def pgy_note_detail_fixture(note_id: str = "") -> dict:
    j = load_pgy_fixture("pgy_note_detail.json")
    d = j["data"]["data"]
    now = C.now() - dt.timedelta(hours=6)
    d["createTime"] = now.strftime("%Y-%m-%d %H:%M")
    d["time"]["createTime"] = int(now.timestamp() * 1000)
    if note_id:
        d["noteId"] = note_id
        d["noteLink"] = f"https://www.xiaohongshu.com/explore/{note_id}?xsec_token=FAKE_XSEC_TOKEN_DETAIL&xsec_source=pc_pgy"
        if note_id == "6b0000000000000000010002":
            d["title"] = "合成笔记2：三峡游轮避雷退款经历记录"
            d["content"] = "合成正文：三峡游轮退票流程沟通不畅，发帖提醒大家避雷注意退款条款。"
        elif note_id == "6b0000000000000000010003":
            d["title"] = "合成笔记3：美维游轮长江三峡出游体验"
            d["content"] = "合成正文：本次乘坐美维游轮游览长江三峡，沿途景色秀美。"
    return j


def douyin_item_sug_fixture(query: str = "世纪游轮") -> dict:
    return {
        "code": 200,
        "router": "/api/v1/douyin/index/fetch_item_sug",
        "params": {"query": query},
        "data": {
            "data": [
                {"word": f"{query}攻略"},
                {"word": f"{query}价格"},
                {"word": f"{query}船票预订"},
            ]
        },
    }


class FakeHTTP:
    """按（方法, 路径）返回合成响应；记录每次请求。routes 值可以是 dict、(status, dict) 或 callable(params, body)。"""

    def __init__(self, routes=None):
        self.routes = dict(routes or {})
        self.calls = []

    def request(self, method, url, params, body, headers, timeout):
        path = url.replace("https://api.tikhub.io", "")
        self.calls.append(dict(method=method, path=path, params=dict(params or {}), body=dict(body or {}), headers=dict(headers)))
        r = self.routes.get((method, path), self.routes.get(path))
        if r is None:
            return 404, json.dumps({"detail": {"code": 404, "message_zh": "未配置的测试路由"}})
        if callable(r):
            r = r(params or {}, body or {})
        if isinstance(r, tuple):
            return r[0], json.dumps(r[1], ensure_ascii=False)
        return 200, json.dumps(r, ensure_ascii=False)

    def paths(self):
        return [c["path"] for c in self.calls]


def default_routes():
    return {
        ("POST", "/api/v1/douyin/search/fetch_video_search_v2"): F.douyin_search(),
        ("GET", "/api/v1/douyin/web/fetch_video_comments"): lambda p, b: F.douyin_comments(p["aweme_id"]),
        ("GET", "/api/v1/xiaohongshu/app_v2/search_notes"): F.xhs_search(),
        ("GET", "/api/v1/xiaohongshu/app_v2/get_note_comments"): lambda p, b: F.xhs_comments(p["note_id"]),
        ("GET", "/api/v1/kuaishou/app/search_comprehensive"): F.kuaishou_search(),
        ("GET", "/api/v1/kuaishou/app/fetch_video_comment"): lambda p, b: F.kuaishou_comments(p["photo_id"]),
        ("GET", "/api/v1/weibo/web_v2/fetch_advanced_search"): F.weibo_search(),
        ("GET", "/api/v1/weibo/web_v2/fetch_post_comments"): lambda p, b: F.weibo_comments(p["id"]),
        ("GET", "/api/v1/bilibili/web/fetch_general_search"): F.bilibili_search(),
        ("GET", "/api/v1/bilibili/web/fetch_video_comments"): lambda p, b: F.bilibili_comments(p["bv_id"]),
        ("GET", "/api/v1/zhihu/web/fetch_article_search_v3"): F.zhihu_search(),
        ("GET", "/api/v1/zhihu/web/fetch_comment_v5"): lambda p, b: F.zhihu_comments(p["answer_id"]),
        ("POST", "/api/v1/wechat_search/v2/fetch_search_videos"): F.wxch_search(),
        ("POST", "/api/v1/wechat_channels/v2/fetch_video_detail"): F.wxch_detail(),
        ("POST", "/api/v1/wechat_channels/v2/fetch_video_comments"): F.wxch_comments(),
        ("POST", "/api/v1/wechat_search/v2/fetch_search"): F.wxmp_search(),
        ("POST", "/api/v1/wechat_mp/v2/fetch_article_stats"): F.wxmp_stats(),
        ("POST", "/api/v1/wechat_mp/v2/fetch_article_comments"): F.wxmp_comments(),
        ("GET", "/api/v1/douyin/app/v3/fetch_hot_search_list"): F.hot_douyin(),
        ("POST", "/api/v1/douyin/billboard/fetch_hot_total_search_list"): F.hot_douyin_search(),
        ("GET", "/api/v1/weibo/web_v2/fetch_hot_search_summary"): F.hot_weibo(),
        ("GET", "/api/v1/zhihu/web/fetch_hot_list"): F.hot_zhihu(),
        ("GET", "/api/v1/kuaishou/app/fetch_hot_board_detail"): F.hot_kuaishou(),
        ("POST", "/api/v1/douyin/search/fetch_user_search_v2"): F.douyin_user_search(),
        ("GET", "/api/v1/douyin/web/handler_user_profile"): lambda p, b: F.douyin_profile(p["sec_user_id"]),
        ("GET", "/api/v1/douyin/web/fetch_user_post_videos"): F.douyin_user_posts(),
        ("GET", "/api/v1/weibo/web_v2/fetch_user_search"): F.weibo_user_search(),
        ("GET", "/api/v1/weibo/web_v2/fetch_user_info"): F.weibo_user_info(),
        ("GET", "/api/v1/douyin/app/v3/fetch_multi_video_statistics"): lambda p, b: F.douyin_multi_stats(p["aweme_ids"].split(",")),
        ("GET", "/api/v1/weibo/app/fetch_status_detail"): F.weibo_status_detail(),
        ("POST", "/api/v1/douyin/index/fetch_relation_word"): F.relation_word(),
        ("POST", "/api/v1/douyin/index/fetch_portrait"): F.portrait(),
        ("POST", "/api/v1/douyin/index/fetch_brand_valid_info"): lambda p, b: F.brand_valid_info(p["keyword_list"].split(",")),
        ("POST", "/api/v1/xiaohongshu/pgy/get_content_square"): lambda p, b: pgy_content_square_fixture(),
        ("POST", "/api/v1/xiaohongshu/pgy/get_note_detail"): lambda p, b: pgy_note_detail_fixture(b.get("note_id", "")),
        ("POST", "/api/v1/xiaohongshu/pgy/get_note_comments"): lambda p, b: load_pgy_fixture("pgy_note_comments.json"),
        ("POST", "/api/v1/xiaohongshu/pgy/get_keyword_stat"): lambda p, b: load_pgy_fixture("pgy_keyword_stat.json"),
        ("POST", "/api/v1/xiaohongshu/pgy/get_keyword_daily"): lambda p, b: load_pgy_fixture("pgy_keyword_daily.json"),
        ("GET", "/api/v1/xiaohongshu/web_v3/fetch_search_suggest"): lambda p, b: load_pgy_fixture("xhs_search_suggest.json"),
        ("GET", "/api/v1/weibo/web_v2/fetch_topic_search"): lambda p, b: load_pgy_fixture("weibo_topic_search.json"),
        ("POST", "/api/v1/douyin/index/fetch_item_sug"): lambda p, b: douyin_item_sug_fixture(p.get("query", "")),
    }
