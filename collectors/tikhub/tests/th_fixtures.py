"""合成响应样例：字段名按 2026-12-15 实测 TikHub 响应，正文/昵称全部是编造的测试文本（不含真实用户内容）。
放在 .py 里而不是 .json（仓库 .gitignore 排除 *.json）。时间戳以“现在”为基准生成，保证落在采集时间窗内。"""
import time

NOW = int(time.time())
H = 3600


def wrap(data, code=200):
    return {"code": code, "router": "/test", "params": {}, "data": data}


# ---------------------------------------------------------------- 搜索
def douyin_search(ids=("7000000000000000001", "7000000000000000002"), texts=None, old_id=None):
    texts = texts or ["测试视频甲 坐世纪游轮游三峡 服务很周到", "测试视频乙 与游轮无关的日常记录"]
    items = []
    for i, (aid, t) in enumerate(zip(ids, texts)):
        items.append({"type": 1, "data": {"type": 1, "aweme_info": {
            "aweme_id": aid, "desc": t, "create_time": NOW - (i + 1) * H, "share_url": f"https://www.iesdouyin.com/share/video/{aid}/?x=1",
            "author": {"nickname": f"测试用户{i}", "sec_uid": f"MS4wTEST{i}", "uid": f"10{i}", "custom_verify": "", "enterprise_verify_reason": "",
                       "follower_count": 100 + i},
            "statistics": {"aweme_id": aid, "digg_count": 10 + i, "comment_count": 3 + i, "share_count": 1, "collect_count": 2, "play_count": 0}}}})
    if old_id:
        items.append({"type": 1, "data": {"aweme_info": {"aweme_id": old_id, "desc": "测试旧视频 世纪游轮", "create_time": NOW - 30 * 24 * H,
                                                          "author": {"nickname": "测试旧作者"}, "statistics": {}}}})
    return wrap({"business_data": items, "business_config": {"has_more": 0, "next_page": {"cursor": 10, "search_id": "S1"}, "backtrace": "B1"}})


def douyin_comments(aweme_id):
    return wrap({"status_code": 0, "cursor": 20, "has_more": 0, "total": 2, "comments": [
        {"cid": "7100000000000000001", "text": "测试评论一 船上餐食一般", "aweme_id": aweme_id, "create_time": NOW - H, "digg_count": 5,
         "user": {"nickname": "评论者甲", "enterprise_verify_reason": ""}, "reply_comment_total": 1, "ip_label": "重庆"},
        {"cid": "7100000000000000002", "text": "测试评论二 想去", "aweme_id": aweme_id, "create_time": NOW - H, "digg_count": 0,
         "user": {"nickname": "评论者乙"}, "reply_comment_total": 0}]})


def xhs_search():
    return wrap({"code": 0, "success": True, "search_id": "XS1", "search_session_id": "XSS1", "data": {"items": [
        {"model_type": "note", "note": {"id": "6b0000000000000000000001", "title": "测试笔记 世纪游轮避雷", "desc": "测试正文 三峡游轮 退款很慢",
                                        "timestamp": NOW - 2 * H, "liked_count": 20, "comments_count": 4, "shared_count": 1, "collected_count": 6,
                                        "xsec_token": "T", "user": {"nickname": "笔记作者甲", "userid": "u1"}}},
        {"model_type": "onebox_user", "onebox_user": {"id": "x"}},
        {"model_type": "note", "note": {"id": "6b0000000000000000000002", "title": "", "desc": "测试正文 今天的晚饭",
                                        "timestamp": NOW - 3 * H, "liked_count": 1, "comments_count": 0}}]}})


def xhs_comments(note_id):
    return wrap({"code": 0, "data": {"comment_count": 1, "has_more": False, "comments": [
        {"id": "6c0000000000000000000001", "note_id": note_id, "content": "测试评论 我也遇到了", "time": NOW - H, "like_count": 2,
         "sub_comment_count": 0, "user": {"nickname": "评论者丙", "userid": "u9"}, "ip_location": "湖北"}]}})


def kuaishou_search():
    return wrap({"pcursor": "no_more", "result": 1, "mixFeeds": [
        {"itemType": 5, "feed": {"photo_id": 5200000000000000001, "caption": "测试快手 美维游轮 三峡游", "timestamp": (NOW - 5 * H) * 1000,
                                 "like_count": 30, "comment_count": 2, "view_count": 900, "share_count": 3, "collect_count": 1,
                                 "user_name": "快手作者甲", "user_id": 111, "verified": False}},
        {"itemType": 5, "feed": {"photo_id": 4000000001, "caption": "测试快手 很多年前的世纪游轮视频", "timestamp": 1512177905273,
                                 "like_count": 500, "comment_count": 100, "view_count": 100000, "user_name": "老作者", "user_id": 7}}]})


def kuaishou_comments(pid):
    return wrap({"rootComments": [{"comment_id": 1178000000001, "content": "测试快手评论", "timestamp": (NOW - H) * 1000, "likedCount": 7,
                                   "author_name": "评论者丁", "subCommentCount": 0, "photo_id": int(pid), "authorArea": "四川"}], "pcursor": "no_more"})


def weibo_search():
    return wrap({"parsed_data": {"results": [
        {"weibo_id": "5376000000000001", "user_name": "测试博主", "user_nick": "测试博主", "user_url": "//weibo.com/6000000001?refer_flag=1",
         "publish_time": "今天 10:00", "post_url": "//weibo.com/6000000001/AbCdEf?refer_flag=1", "content": "测试微博 世纪游轮 投诉 客服不回复",
         "weibo_type": "original", "interaction": {"repost_count": 0, "comment_count": 2, "like_count": 1}}],
        "result_count": 1, "pagination": {}, "parse_success": True}})


def weibo_comments(mid):
    return wrap({"ok": 1, "data": [{"idstr": "5376000000000099", "text": "测试<span>微博评论</span>", "created_at": time.strftime("%a %b %d %H:%M:%S +0800 %Y", time.localtime(NOW - H)),
                                    "like_counts": 3, "user": {"screen_name": "评论者戊", "verified": False}, "total_number": 0}], "total_number": 1, "max_id": 0})


def bilibili_search():
    return wrap({"code": 0, "data": {"page": 1, "numPages": 1, "result": [
        {"type": "video", "bvid": "BV1TEST00001", "aid": 1, "title": "测试<em class=\"keyword\">世纪游轮</em>vlog", "description": "测试简介",
         "pubdate": NOW - 6 * H, "play": 131, "review": 2, "favorites": 1, "like": 4, "author": "UP主甲", "mid": 99}]}})


def bilibili_comments(bv):
    return wrap({"code": 0, "data": {"replies": [{"rpid_str": "325000000001", "content": {"message": "测试B站评论"}, "ctime": NOW - H, "like": 2,
                                                  "member": {"uname": "评论者己", "official_verify": {"type": -1}}, "rcount": 0}]}})


def zhihu_search():
    return wrap({"paging": {"is_end": True, "next": ""}, "data": [
        {"type": "ai_zhida", "object": {"type": "ai_zhida"}},
        {"type": "search_result", "object": {"type": "answer", "id": 1960000000000000001, "question": {"id": 555, "name": "测试问题：三峡游轮哪个好？"},
                                             "content": "<p>测试回答：世纪游轮 船上安静</p>", "created_time": NOW - 10 * H, "voteup_count": 15,
                                             "comment_count": 3, "zfav_count": 2, "author": {"name": "答主甲", "url_token": "tok1", "user_type": "people"}}},
        {"type": "search_result", "object": {"type": "article", "id": 635500000, "title": "测试文章：长江游轮攻略", "content": "<p>测试正文</p>",
                                             "created_time": NOW - 12 * H, "voteup_count": 1, "comment_count": 0,
                                             "author": {"name": "测试机构号", "user_type": "organization"}}}]})


def zhihu_comments(aid):
    return wrap({"data": [{"id": "11300000001", "content": "测试知乎评论", "created_time": NOW - H, "like_count": 1, "author": {"name": "评论者庚"}}],
                 "paging": {"is_end": True}})


def wxch_search():
    return wrap({"keyword": "x", "continue_flag": 0, "cursor": "", "items": [
        {"docID": "finderobjTEST0001", "hashDocID": "181398", "exportId": "export/TESTEXPORT1", "pubTime": NOW - 7 * H, "title": "测试视频号 <em class=\"highlight\">世纪游轮</em> 旅行",
         "jumpInfo": {"extInfo": "{\"encryptedObjectId\":\"export/TESTEXPORT1\",\"feedNonceId\":\"600657\"}"},
         "source": {"title": "测试企业号", "mark": ["https://x/icons_filled_channels_authentication_enterprise_a.png"]}}]})


def wxch_detail():
    return wrap({"id": "14300000000000001", "like_count": 12, "comment_count": 2, "forward_count": 1, "fav_count": 3, "username": "v2_x@finder",
                 "nickname": "测试企业号", "create_time": NOW - 7 * H})


def wxch_comments():
    return wrap({"object_id": "14300000000000001", "count": 1, "comments": [{"comment_id": "143000000099", "content": "测试视频号评论", "like_count": 1,
                                                                             "nickname": "评论者辛", "create_time": NOW - H}]})


def wxmp_search():
    return wrap({"keyword": "x", "continue_flag": 0, "cursor": "", "items": [
        {"docID": "8199000000000000001", "doc_url": "http://mp.weixin.qq.com/s?__biz=TEST&mid=1", "title": "测试公众号文章 世纪游轮春节航次",
         "desc": "测试摘要 退款规则", "timestamp": NOW - 3 * H, "source": {"title": "测试公众号", "dateTime": "3小时前"}}]})


def wxmp_stats():
    return wrap({"read_num": 1234, "like_count": 5, "old_like_count": 2, "share_count": 3, "collect_count": 1, "comment_count": 0, "star_num": None})


def wxmp_comments():
    return wrap({"comments": [], "total_count": 0, "has_more": False})


# ---------------------------------------------------------------- 热榜
def hot_douyin():
    return wrap({"data": {"word_list": [{"word": "测试热点一", "hot_value": 1000}, {"word": "世纪游轮测试热词", "hot_value": 900},
                                        {"word": "某地游船测试新闻", "hot_value": 800}],
                          "trending_list": [{"word": "测试上升词", "hot_value": 0}]}})


def hot_douyin_search():
    return wrap({"code": 0, "data": {"search_list": [{"key_word": "测试搜索词", "search_score": 100}, {"key_word": "美维凯悦测试", "search_score": 90}]}})


def hot_weibo():
    return wrap({"total": 2, "data": [{"rank": 0, "is_top": True, "keyword": "测试置顶", "keyword_url": "/weibo?q=a", "heat": ""},
                                      {"rank": 1, "keyword": "凯悦酒店测试", "keyword_url": "/weibo?q=b", "heat": "12345"}]})


def hot_zhihu():
    return wrap({"data": [{"target": {"id": 1, "title": "测试问题：三峡游轮怎么选？"}, "detail_text": "933 万热度"}]})


def hot_kuaishou():
    return wrap({"topHots": [{"keyword": "测试置顶词", "hotValue": 0}], "hots": [{"keyword": "测试快手热词", "hotValue": 12495707, "normalIndex": 1}]})


# ---------------------------------------------------------------- 账号
def douyin_user_search():
    return wrap({"code": 0, "data": {"user_list": [{"user_id": "MS4wOFFICIAL", "nick_name": "美维游轮", "fans_cnt": 1488},
                                                   {"user_id": "MS4wAGENCY", "nick_name": "美维游轮订票中心", "fans_cnt": 58372}], "has_more": False}})


def douyin_profile(sec):
    if sec == "MS4wOFFICIAL":
        return wrap({"user": {"nickname": "美维游轮", "follower_count": 150000, "enterprise_verify_reason": "重庆美维游轮有限公司", "custom_verify": "",
                              "unique_id": "mw", "aweme_count": 300}})
    return wrap({"user": {"nickname": "美维游轮订票中心", "follower_count": 58372, "enterprise_verify_reason": "", "custom_verify": "", "aweme_count": 10}})


def douyin_user_posts():
    return wrap({"aweme_list": [{"aweme_id": "7300000000000000001", "desc": "测试官方发布 新航季开售", "create_time": NOW - 24 * H,
                                 "author": {"nickname": "美维游轮", "sec_uid": "MS4wOFFICIAL", "enterprise_verify_reason": "重庆美维游轮有限公司"},
                                 "statistics": {"digg_count": 50, "comment_count": 5, "share_count": 2, "collect_count": 1, "play_count": 0}}]})


def weibo_user_search():
    return wrap({"parsed_data": {"users": [{"uid": "6889000001", "name": "美维游轮", "fans": "2"}], "count": 1}})


def weibo_user_info():
    return wrap({"user": {"screen_name": "美维游轮", "followers_count": 22807, "verified": True, "verified_type": 2, "verified_reason": "美维系列游轮官方微博",
                          "statuses_count": 407}})


def douyin_multi_stats(ids):
    return wrap({"statistics_list": [{"aweme_id": a, "digg_count": 999, "play_count": 50000} for a in ids]})


def weibo_status_detail():
    return wrap({"detailInfo": {"status": {"reposts_count": 40, "comments_count": 30, "attitudes_count": 20}}})


# ---------------------------------------------------------------- 抖音指数扩展
def relation_word():
    return wrap({"word": "三峡游轮", "relation_word_list": [{"relation_word": "测试内容词", "relation_score": 0.05, "score_rank": "1", "search_hot": "0",
                                                          "search_ratio": 0, "content_list": [{"item_id": "1", "title": "测试标题", "url": "https://x/1"}]}],
                 "search_relation_word_list": [{"relation_word": "测试搜索词", "relation_score": 0.01, "score_rank": "2", "search_hot": "3",
                                                "search_ratio": 0.2, "score_rate": "新", "query_list": ["测试搜索词 攻略"]}],
                 "BaseResp": {"StatusCode": 0}})


def portrait():
    return wrap({"data": [{"name_en": "age", "name_zh": "年龄", "label_list": [{"label_id": "1", "name_zh": "18-23", "value": 0.03, "tgi": 21.2},
                                                                            {"label_id": "2", "name_zh": "24-30", "value": 0.08, "tgi": 51.4}]},
                          {"name_en": "province_city", "name_zh": "省份城市", "label_list": [{"name_zh": "测试市", "value": 0.1}]}],
                 "BaseResp": {"StatusCode": 0}})


def brand_valid_info(names):
    return wrap({"keyword_info": [{"keyword": n, "brand_info": ([{"brand_name": n, "brand_id": "11519445", "category_name": "酒旅"}] if n == "世纪游轮" else []),
                                   "brand_status": "1", "yuntu_status": "1" if n == "世纪游轮" else "0"} for n in names],
                 "BaseResp": {"StatusCode": 0}})
