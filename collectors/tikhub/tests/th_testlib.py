"""测试工具：假 HTTP（按路径返回合成响应）与默认路由表。conftest 与测试文件共用（模块名带 th_ 前缀，避免与其他目录的 conftest 冲突）。"""
import json

import th_fixtures as F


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
    }
