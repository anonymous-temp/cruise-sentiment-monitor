"""各平台适配：请求参数、翻页、把响应解析为规范化条目。字段名均按 2026-12-15 实测响应（TikHub OpenAPI V5.3.2）。

规范化条目（dict）：platform, item_id, kind(post/comment), native_id, parent_native_id, parent_item_id, title, text, parent_text,
author_hash, author_name（只给机构认证/官方/媒体账号，普通用户为空）, account_type, author_verified, author_followers,
publish_time(ISO, 北京时间), url, likes, comments, shares, collects, views, extra(dict)。
"""
from __future__ import annotations

import datetime as dt
import json
import re
import urllib.parse
from typing import Any, Callable, Iterator, Optional

import th_common as C
from th_common import clean_text, dig, first, parse_time, to_int, ts_to_iso

# ---------------------------------------------------------------- 接口路径
EP = {
    "douyin": dict(search="/api/v1/douyin/search/fetch_video_search_v2", comments="/api/v1/douyin/web/fetch_video_comments",
                   user_search="/api/v1/douyin/search/fetch_user_search_v2", profile="/api/v1/douyin/web/handler_user_profile",
                   user_posts="/api/v1/douyin/web/fetch_user_post_videos", stats="/api/v1/douyin/app/v3/fetch_multi_video_statistics",
                   suggest="/api/v1/douyin/index/fetch_item_sug"),
    "xhs": dict(search="/api/v1/xiaohongshu/app_v2/search_notes", comments="/api/v1/xiaohongshu/app_v2/get_note_comments",
                user_search="/api/v1/xiaohongshu/app_v2/search_users", user_posts="/api/v1/xiaohongshu/app_v2/get_user_posted_notes",
                stats="/api/v1/xiaohongshu/app_v2/get_note_detail", stats_batch="/api/v1/xiaohongshu/app_v2/get_notes_detail_batch",
                suggest="/api/v1/xiaohongshu/web_v3/fetch_search_suggest"),
    "xhs_pgy": dict(square="/api/v1/xiaohongshu/pgy/get_content_square", detail="/api/v1/xiaohongshu/pgy/get_note_detail",
                    comments="/api/v1/xiaohongshu/pgy/get_note_comments", kw_stat="/api/v1/xiaohongshu/pgy/get_keyword_stat",
                    kw_daily="/api/v1/xiaohongshu/pgy/get_keyword_daily"),
    # 快手搜索 2026-12-17 由 search_video_v2 改为 search_comprehensive：前者不能按时间排序，返回 229 条只有 1 条在时间窗内
    "kuaishou": dict(search="/api/v1/kuaishou/app/search_comprehensive", comments="/api/v1/kuaishou/app/fetch_video_comment",
                     user_search="/api/v1/kuaishou/app/search_user_v2", user_posts="/api/v1/kuaishou/app/fetch_user_post_v2",
                     stats="/api/v1/kuaishou/app/fetch_videos_batch"),
    "weibo": dict(search="/api/v1/weibo/web_v2/fetch_advanced_search", comments="/api/v1/weibo/web_v2/fetch_post_comments",
                  user_search="/api/v1/weibo/web_v2/fetch_user_search", profile="/api/v1/weibo/web_v2/fetch_user_info",
                  user_posts="/api/v1/weibo/web_v2/fetch_user_posts", stats="/api/v1/weibo/app/fetch_status_detail",
                  topic="/api/v1/weibo/web_v2/fetch_topic_search"),
    "bilibili": dict(search="/api/v1/bilibili/web/fetch_general_search", comments="/api/v1/bilibili/web/fetch_video_comments",
                     user_search="/api/v1/bilibili/app/fetch_search_by_type", user_posts="/api/v1/bilibili/web/fetch_user_post_videos",
                     stats="/api/v1/bilibili/web/fetch_one_video"),
    "zhihu": dict(search="/api/v1/zhihu/web/fetch_article_search_v3", comments="/api/v1/zhihu/web/fetch_comment_v5"),
    "wechat_channels": dict(search="/api/v1/wechat_search/v2/fetch_search_videos", detail="/api/v1/wechat_channels/v2/fetch_video_detail",
                            comments="/api/v1/wechat_channels/v2/fetch_video_comments", user_posts="/api/v1/wechat_channels/v2/fetch_user_videos",
                            user_search="/api/v1/wechat_search/v2/fetch_search"),
    "wechat_mp": dict(search="/api/v1/wechat_search/v2/fetch_search", comments="/api/v1/wechat_mp/v2/fetch_article_comments",
                      stats="/api/v1/wechat_mp/v2/fetch_article_stats", user_posts="/api/v1/wechat_mp/v2/fetch_account_articles",
                      user_search="/api/v1/wechat_search/v2/fetch_search"),
}
HOT = {
    ("douyin", "热搜"): ("GET", "/api/v1/douyin/app/v3/fetch_hot_search_list", {"board_type": "0", "board_sub_type": ""}),
    ("douyin", "搜索热榜"): ("POST", "/api/v1/douyin/billboard/fetch_hot_total_search_list", {"page_num": 1, "page_size": 50, "date_window": 24, "keyword": ""}),
    ("weibo", "热搜"): ("GET", "/api/v1/weibo/web_v2/fetch_hot_search_summary", {}),
    ("zhihu", "热榜"): ("GET", "/api/v1/zhihu/web/fetch_hot_list", {"limit": "50", "desktop": "true"}),
    ("kuaishou", "热榜"): ("GET", "/api/v1/kuaishou/app/fetch_hot_board_detail", {"boardType": 1, "boardId": 1}),
}


# ---------------------------------------------------------------- 条目构造
def make_post(pk: str, native_id: Any, *, title: str = "", text: str = "", author: str = "", author_id: str = "", verified: str = "",
              org: bool = False, followers: Any = 0, publish: str = "", url: str = "", likes: Any = 0, comments: Any = 0, shares: Any = 0,
              collects: Any = 0, views: Any = 0, extra: Optional[dict] = None) -> Optional[dict]:
    nid = str(native_id or "").strip()
    title, text = clean_text(title, 300), clean_text(text, 4000)
    if not nid or not (title or text):
        return None
    ex = dict(extra or {})
    if author_id:
        ex["author_id"] = str(author_id)
    return dict(platform=pk, item_id=C.item_id(pk, nid), kind="post", native_id=nid, parent_native_id="", parent_item_id="",
                title=title if title != text else "", text=text or title, parent_text="", author_hash=C.author_hash(author),
                author_name=clean_text(author, 80) if org else "", account_type="", author_verified=clean_text(verified, 120),
                author_followers=to_int(followers), publish_time=publish or "", url=url or "", likes=to_int(likes), comments=to_int(comments),
                shares=to_int(shares), collects=to_int(collects), views=to_int(views), extra=ex)


def make_comment(post: dict, comment_id: Any, *, text: str = "", author: str = "", org: bool = False, publish: str = "", likes: Any = 0,
                 replies: Any = 0, extra: Optional[dict] = None) -> Optional[dict]:
    cid = str(comment_id or "").strip()
    text = clean_text(text, 2000)
    if not cid or not text or cid == post["native_id"]:
        return None
    pk = post["platform"]
    return dict(platform=pk, item_id=C.item_id(pk, post["native_id"], cid), kind="comment", native_id=cid, parent_native_id=post["native_id"],
                parent_item_id=post["item_id"], title="", text=text, parent_text=f"{post.get('title') or ''} {post.get('text') or ''}".strip()[:600],
                author_hash=C.author_hash(author), author_name=clean_text(author, 80) if org else "", account_type="", author_verified="",
                author_followers=0, publish_time=publish or "", url=post.get("url", ""), likes=to_int(likes), comments=to_int(replies), shares=0,
                collects=0, views=0, extra=dict(extra or {}))


def _json(s: Any) -> dict:
    if isinstance(s, dict):
        return s
    try:
        return json.loads(s) if s else {}
    except (TypeError, ValueError):
        return {}


def _https(u: str) -> str:
    u = str(u or "")
    if u.startswith("//"):
        return "https:" + u
    return re.sub(r"^http://", "https://", u)


# ---------------------------------------------------------------- 时间窗参数
def window_option(pk: str, since_hours: float) -> Any:
    h = float(since_hours)
    if pk == "douyin":
        return "1" if h <= 24 else ("7" if h <= 168 else "180")
    if pk == "xhs":
        return "一天内" if h <= 24 else ("一周内" if h <= 168 else "半年内")
    if pk in ("wechat_channels", "wechat_mp"):
        return "day" if h <= 24 else ("week" if h <= 168 else "half_year")
    if pk == "zhihu":
        return "a_day" if h <= 24 else ("a_week" if h <= 168 else ("three_months" if h <= 2200 else "a_year"))
    if pk == "kuaishou":
        return "one_day" if h <= 24 else ("one_week" if h <= 168 else "one_month")
    return None


# ================================================================ 抖音
def dy_aweme(a: dict) -> Optional[dict]:
    if not isinstance(a, dict) or not a.get("aweme_id"):
        return None
    au, st = a.get("author") or {}, a.get("statistics") or {}
    org = str(au.get("enterprise_verify_reason") or "")
    aid = str(a["aweme_id"])
    return make_post("douyin", aid, text=a.get("desc") or a.get("preview_title") or "", author=au.get("nickname", ""), author_id=au.get("sec_uid", ""),
                     verified=org or au.get("custom_verify") or "", org=bool(org), followers=au.get("follower_count"),
                     publish=ts_to_iso(a.get("create_time")), url=f"https://www.douyin.com/video/{aid}", likes=st.get("digg_count"),
                     comments=st.get("comment_count"), shares=st.get("share_count"), collects=st.get("collect_count"), views=st.get("play_count"),
                     extra=dict(sec_uid=au.get("sec_uid", "")))


def dy_search(client, q: str, since_hours: float, state: Optional[dict]) -> tuple[list, Optional[dict]]:
    st = state or {}
    body = {"keyword": q, "cursor": st.get("cursor", 0), "sort_type": "0", "publish_time": window_option("douyin", since_hours),
            "filter_duration": "0", "content_type": "0", "search_id": st.get("search_id", ""), "backtrace": st.get("backtrace", "")}
    j = client.post(EP["douyin"]["search"], body)
    d = j.get("data") or {}
    posts = [p for p in (dy_aweme(dig(b, "data", "aweme_info")) for b in d.get("business_data") or []) if p]
    cfg = d.get("business_config") or {}
    nxt = None
    if cfg.get("has_more") and cfg.get("next_page"):
        nxt = dict(cursor=dig(cfg, "next_page", "cursor", default=0), search_id=dig(cfg, "next_page", "search_id", default=""),
                   backtrace=cfg.get("backtrace", ""))
    return posts, nxt


def dy_comments(client, post: dict, page: int = 0) -> list:
    j = client.get(EP["douyin"]["comments"], {"aweme_id": post["native_id"], "cursor": page * 20, "count": 20})
    out = []
    for c in dig(j, "data", "comments", default=[]) or []:
        u = c.get("user") or {}
        org = str(u.get("enterprise_verify_reason") or "")
        out.append(make_comment(post, c.get("cid"), text=c.get("text", ""), author=u.get("nickname", ""), org=bool(org),
                                publish=ts_to_iso(c.get("create_time")), likes=c.get("digg_count"), replies=c.get("reply_comment_total"),
                                extra=dict(ip=c.get("ip_label", ""))))
    return [x for x in out if x]


# ================================================================ 小红书
def xhs_note(n: dict) -> Optional[dict]:
    if not isinstance(n, dict):
        return None
    nid = first(n, "id", "note_id")
    u = n.get("user") or {}
    org = bool(u.get("red_official_verified"))
    return make_post("xhs", nid, title=n.get("title") or n.get("display_title") or "", text=n.get("desc") or "", author=first(u, "nickname", "name", default=""),
                     author_id=first(u, "userid", "user_id", "id", default=""), verified="小红书官方认证" if org else "", org=org,
                     publish=ts_to_iso(first(n, "timestamp", "time", "create_time")), url=f"https://www.xiaohongshu.com/explore/{nid}" if nid else "",
                     likes=first(n, "liked_count", "likes", default=0), comments=first(n, "comments_count", "comment_count", default=0),
                     shares=first(n, "shared_count", "share_count", default=0), collects=first(n, "collected_count", "collect_count", default=0),
                     extra=dict(xsec_token=n.get("xsec_token", "")))


def xhs_search(client, q: str, since_hours: float, state: Optional[dict]) -> tuple[list, Optional[dict]]:
    st = state or {}
    page = int(st.get("page", 1))
    j = client.get(EP["xhs"]["search"], {"keyword": q, "page": page, "sort_type": "time_descending", "note_type": "不限",
                                         "time_filter": window_option("xhs", since_hours), "search_id": st.get("search_id", ""),
                                         "search_session_id": st.get("search_session_id", "")})
    d = j.get("data") or {}
    items = dig(d, "data", "items", default=[]) or []
    posts = [p for p in (xhs_note(x.get("note")) for x in items if x.get("model_type") == "note") if p]
    nxt = dict(page=page + 1, search_id=d.get("search_id", ""), search_session_id=d.get("search_session_id", "")) if items else None
    return posts, nxt


def xhs_comments(client, post: dict, page: int = 0) -> list:
    j = client.get(EP["xhs"]["comments"], {"note_id": post["native_id"], "sort_strategy": "like_count"})
    out = []
    for c in dig(j, "data", "data", "comments", default=[]) or []:
        u = c.get("user") or {}
        out.append(make_comment(post, c.get("id"), text=c.get("content", ""), author=u.get("nickname", ""), publish=ts_to_iso(c.get("time")),
                                likes=c.get("like_count"), replies=c.get("sub_comment_count"), extra=dict(ip=c.get("ip_location", ""))))
    return [x for x in out if x]


# ================================================================ 快手
def ks_feed(f: dict) -> Optional[dict]:
    if not isinstance(f, dict):
        return None
    pid = first(f, "photo_id", "photoId")
    return make_post("kuaishou", pid, text=f.get("caption") or "", author=f.get("user_name", ""), author_id=f.get("user_id", ""),
                     verified="快手认证" if f.get("verified") else "", publish=ts_to_iso(f.get("timestamp")),
                     url=f"https://www.kuaishou.com/short-video/{pid}" if pid else "", likes=f.get("like_count"), comments=f.get("comment_count"),
                     shares=first(f, "share_count", "forward_count", default=0), collects=f.get("collect_count"), views=f.get("view_count"),
                     extra=dict(user_id=str(f.get("user_id", ""))))


def ks_search(client, q: str, since_hours: float, state: Optional[dict]) -> tuple[list, Optional[dict]]:
    st = state or {}
    j = client.get(EP["kuaishou"]["search"], {"keyword": q, "pcursor": st.get("pcursor", ""), "sort_type": "newest",
                                              "publish_time": window_option("kuaishou", since_hours)})
    d = j.get("data") or {}
    posts = [p for p in (ks_feed(x.get("feed")) for x in d.get("mixFeeds") or []) if p]
    pc = str(d.get("pcursor") or "")
    nxt = dict(pcursor=pc) if pc and pc != "no_more" and posts else None
    return posts, nxt


def ks_comments(client, post: dict, page: int = 0) -> list:
    j = client.get(EP["kuaishou"]["comments"], {"photo_id": post["native_id"], "pcursor": ""})
    out = []
    for c in dig(j, "data", "rootComments", default=[]) or []:
        out.append(make_comment(post, c.get("comment_id"), text=c.get("content", ""), author=c.get("author_name", ""),
                                publish=ts_to_iso(c.get("timestamp")) or parse_time(c.get("time")), likes=c.get("likedCount"),
                                replies=c.get("subCommentCount"), extra=dict(ip=c.get("authorArea", ""))))
    return [x for x in out if x]


# ================================================================ 微博
def _wb_uid(user_url: str) -> str:
    m = re.search(r"weibo\.com/(?:u/)?(\d+)", str(user_url or ""))
    return m.group(1) if m else ""


def wb_result(r: dict) -> Optional[dict]:
    if not isinstance(r, dict):
        return None
    it = r.get("interaction") or {}
    url = _https(str(r.get("post_url") or "").split("?")[0])
    return make_post("weibo", r.get("weibo_id"), text=r.get("content", ""), author=first(r, "user_nick", "user_name", default=""),
                     author_id=_wb_uid(r.get("user_url", "")), publish=parse_time(r.get("publish_time")), url=url,
                     likes=it.get("like_count"), comments=it.get("comment_count"), shares=it.get("repost_count"),
                     extra=dict(uid=_wb_uid(r.get("user_url", "")), type=r.get("weibo_type", "")))


def wb_timescope(since_hours: float, now: Optional[dt.datetime] = None) -> str:
    n = now or C.now()
    s = n - dt.timedelta(hours=float(since_hours))
    return f"custom:{s.strftime('%Y-%m-%d-%H')}:{n.strftime('%Y-%m-%d-%H')}"


def wb_search(client, q: str, since_hours: float, state: Optional[dict]) -> tuple[list, Optional[dict]]:
    st = state or {}
    page = int(st.get("page", 1))
    j = client.get(EP["weibo"]["search"], {"q": q, "search_type": "all", "include_type": "all", "timescope": st.get("timescope") or wb_timescope(since_hours),
                                           "page": page})
    pd_ = dig(j, "data", "parsed_data", default={}) or {}
    res = pd_.get("results") or []
    posts = [p for p in (wb_result(r) for r in res) if p]
    pg = pd_.get("pagination") or {}
    more = bool(pg.get("has_next") or pg.get("has_more") or pg.get("next_page")) or (not pg and len(res) >= 10)
    nxt = dict(page=page + 1, timescope=st.get("timescope") or wb_timescope(since_hours)) if more and posts else None
    return posts, nxt


def wb_comments(client, post: dict, page: int = 0) -> list:
    j = client.get(EP["weibo"]["comments"], {"id": post["native_id"], "count": 20})
    out = []
    for c in dig(j, "data", "data", default=[]) or []:
        u = c.get("user") or {}
        org = bool(u.get("verified")) and int(u.get("verified_type") or 0) in range(1, 8)
        out.append(make_comment(post, first(c, "idstr", "id", "mid"), text=c.get("text_raw") or c.get("text", ""), author=u.get("screen_name", ""),
                                org=org, publish=parse_time(c.get("created_at")), likes=first(c, "like_counts", "like_count", default=0),
                                replies=c.get("total_number"), extra=dict(ip=c.get("source", ""))))
    return [x for x in out if x]


# ================================================================ B站
def bili_video(r: dict) -> Optional[dict]:
    if not isinstance(r, dict) or (r.get("type") not in (None, "video")):
        return None
    bv = first(r, "bvid", "bv_id")
    return make_post("bilibili", bv, title=r.get("title", ""), text=first(r, "description", "desc", default=""), author=first(r, "author", "uname", default=""),
                     author_id=r.get("mid", ""), publish=ts_to_iso(first(r, "pubdate", "created", "ctime")),
                     url=f"https://www.bilibili.com/video/{bv}" if bv else "", likes=r.get("like"), comments=first(r, "review", "comment", default=0),
                     collects=r.get("favorites"), views=r.get("play"), extra=dict(mid=str(r.get("mid", "")), aid=str(r.get("aid", ""))))


def bili_search(client, q: str, since_hours: float, state: Optional[dict]) -> tuple[list, Optional[dict]]:
    st = state or {}
    page = int(st.get("page", 1))
    end = int(C.now().timestamp())
    j = client.get(EP["bilibili"]["search"], {"keyword": q, "order": "pubdate", "page": page, "page_size": 20,
                                              "pubtime_begin_s": end - int(float(since_hours) * 3600), "pubtime_end_s": end})
    d = dig(j, "data", "data", default={}) or {}
    posts = [p for p in (bili_video(r) for r in d.get("result") or []) if p]
    nxt = dict(page=page + 1) if int(d.get("numPages") or 0) > page and posts else None
    return posts, nxt


def bili_comments(client, post: dict, page: int = 0) -> list:
    j = client.get(EP["bilibili"]["comments"], {"bv_id": post["native_id"], "pn": page + 1})
    out = []
    for c in dig(j, "data", "data", "replies", default=[]) or []:
        m = c.get("member") or {}
        org = int(dig(m, "official_verify", "type", default=-1) or -1) == 1
        out.append(make_comment(post, first(c, "rpid_str", "rpid"), text=dig(c, "content", "message", default=""), author=m.get("uname", ""), org=org,
                                publish=ts_to_iso(c.get("ctime")), likes=c.get("like"), replies=c.get("rcount")))
    return [x for x in out if x]


# ================================================================ 知乎
def zh_object(o: dict) -> Optional[dict]:
    if not isinstance(o, dict) or o.get("type") not in ("article", "answer"):
        return None
    au = o.get("author") or {}
    oid = str(o.get("id") or "")
    if o["type"] == "article":
        url, title = f"https://zhuanlan.zhihu.com/p/{oid}", o.get("title", "")
    else:
        qid = dig(o, "question", "id", default="")
        url = f"https://www.zhihu.com/question/{qid}/answer/{oid}" if qid else f"https://www.zhihu.com/answer/{oid}"
        title = dig(o, "question", "name", default="") or o.get("title", "")
    badge = " ".join(str(b.get("description") or b.get("title") or "") for b in (au.get("badge") or []) if isinstance(b, dict))
    org = au.get("user_type") == "organization" or bool(re.search(r"机构|官方", badge))
    return make_post("zhihu", f"{o['type']}:{oid}", title=title, text=o.get("content") or o.get("excerpt") or "", author=au.get("name", ""),
                     author_id=au.get("url_token", ""), verified=badge, org=org, followers=au.get("follower_count"),
                     publish=ts_to_iso(first(o, "created_time", "created")), url=url, likes=o.get("voteup_count"), comments=o.get("comment_count"),
                     collects=o.get("zfav_count"), extra=dict(zh_type=o["type"], zh_id=oid))


def zh_search(client, q: str, since_hours: float, state: Optional[dict]) -> tuple[list, Optional[dict]]:
    st = state or {}
    off = int(st.get("offset", 0))
    params = {"keyword": q, "offset": str(off), "limit": "20"}
    if not st.get("no_filter"):
        params.update(sort="created_time", time_interval=window_option("zhihu", since_hours))
    try:
        j = client.get(EP["zhihu"]["search"], params)
    except Exception as e:
        if getattr(e, "http_status", 0) in (400, 422) and not st.get("no_filter"):     # 过滤参数不被接受（不扣费）：去掉过滤重试一次
            return zh_search(client, q, since_hours, dict(st, no_filter=True))
        raise
    d = j.get("data") or {}
    posts = [p for p in (zh_object(x.get("object")) for x in d.get("data") or [] if x.get("type") == "search_result") if p]
    nxt = dict(st, offset=off + 20) if not dig(d, "paging", "is_end", default=True) and posts else None
    return posts, nxt


def zh_comments(client, post: dict, page: int = 0) -> list:
    if post.get("extra", {}).get("zh_type", "") != "answer" and not post["native_id"].startswith("answer:"):
        return []                       # TikHub 的知乎评论接口只支持回答
    aid = post["native_id"].split(":", 1)[-1]
    j = client.get(EP["zhihu"]["comments"], {"answer_id": aid, "order_by": "score", "limit": "20", "offset": ""})
    out = []
    for c in dig(j, "data", "data", default=[]) or []:
        au = c.get("author") or {}
        name = au.get("name", "") if isinstance(au, dict) else ""
        out.append(make_comment(post, c.get("id"), text=c.get("content", ""), author=name, publish=ts_to_iso(c.get("created_time")),
                                likes=c.get("like_count"), replies=c.get("child_comment_count")))
    return [x for x in out if x]


# ================================================================ 视频号 / 公众号（微信搜一搜）
def wxch_item(it: dict) -> Optional[dict]:
    if not isinstance(it, dict):
        return None
    ext = _json(dig(it, "jumpInfo", "extInfo"))
    src = it.get("source") or {}
    org = any("enterprise" in str(m) or "authentication" in str(m) for m in (src.get("mark") or []))
    return make_post("wechat_channels", first(it, "docID", "hashDocID"), text=it.get("title", ""), author=clean_text(src.get("title", "")),
                     verified="视频号企业认证" if org else "", org=org, publish=ts_to_iso(it.get("pubTime")) or parse_time(it.get("dateTime")),
                     extra=dict(export_id=first(it, "exportId", default="") or ext.get("encryptedObjectId", ""),
                                nonce_id=str(ext.get("feedNonceId", "")), hash_doc_id=str(it.get("hashDocID", ""))))


def wxmp_item(it: dict) -> Optional[dict]:
    if not isinstance(it, dict) or not it.get("doc_url"):
        return None
    src = it.get("source") or {}
    return make_post("wechat_mp", first(it, "docID", "hashDocID"), title=it.get("title", ""), text=it.get("desc", ""),
                     author=clean_text(src.get("title", "")), org=True, verified="公众号",    # 公众号是机构/自媒体公开账号，保留账号名
                     publish=ts_to_iso(first(it, "timestamp", "date")) or parse_time(src.get("dateTime")), url=_https(it.get("doc_url", "")),
                     extra=dict(doc_url=_https(it.get("doc_url", ""))))


def _wx_search(client, path: str, body: dict, parse: Callable, state: Optional[dict]) -> tuple[list, Optional[dict]]:
    st = state or {}
    if st.get("cursor"):
        body = dict(body, cursor=st["cursor"])
    j = client.post(path, body)
    d = j.get("data") or {}
    posts = [p for p in (parse(x) for x in d.get("items") or []) if p]
    nxt = dict(cursor=d.get("cursor")) if d.get("continue_flag") and d.get("cursor") and posts else None
    return posts, nxt


def wxch_search(client, q: str, since_hours: float, state: Optional[dict]) -> tuple[list, Optional[dict]]:
    return _wx_search(client, EP["wechat_channels"]["search"], {"keyword": q, "sort": "latest", "publish_time": window_option("wechat_channels", since_hours),
                                                               "offset": 0, "raw": False}, wxch_item, state)


def wxmp_search(client, q: str, since_hours: float, state: Optional[dict]) -> tuple[list, Optional[dict]]:
    return _wx_search(client, EP["wechat_mp"]["search"], {"keyword": q, "business_type": "article", "sort": "latest",
                                                         "publish_time": window_option("wechat_mp", since_hours), "offset": 0, "raw": False}, wxmp_item, state)


def wxch_detail(client, post: dict) -> dict:
    """视频号详情：用搜索给的 exportId 换 objectId（评论接口要）和互动数。"""
    ex = post.get("extra") or {}
    body = {"raw": False}
    if ex.get("object_id"):
        body["object_id"] = ex["object_id"]
    else:
        body.update(export_id=ex.get("export_id", ""), object_nonce_id=ex.get("nonce_id", ""))
    d = client.post(EP["wechat_channels"]["detail"], body).get("data") or {}
    return dict(object_id=str(d.get("id") or ""), likes=d.get("like_count"), comments=d.get("comment_count"), shares=d.get("forward_count"),
                collects=d.get("fav_count"), views=d.get("read_count"), username=d.get("username", ""), nickname=d.get("nickname", ""),
                publish=ts_to_iso(d.get("create_time")))


def wxch_comments(client, post: dict, page: int = 0) -> list:
    oid = (post.get("extra") or {}).get("object_id", "")
    if not oid:
        return []
    j = client.post(EP["wechat_channels"]["comments"], {"object_id": oid, "raw": False})
    out = []
    for c in dig(j, "data", "comments", default=[]) or []:
        out.append(make_comment(post, c.get("comment_id"), text=c.get("content", ""), author=c.get("nickname", ""),
                                publish=ts_to_iso(first(c, "create_time", "createtime")), likes=c.get("like_count"), replies=c.get("reply_count")))
    return [x for x in out if x]


def wxmp_comments(client, post: dict, page: int = 0) -> list:
    j = client.post(EP["wechat_mp"]["comments"], {"url": post.get("url") or (post.get("extra") or {}).get("doc_url"), "raw": False})
    out = []
    for c in dig(j, "data", "comments", default=[]) or []:
        out.append(make_comment(post, first(c, "content_id", "id"), text=c.get("content", ""), author=c.get("nick_name", ""),
                                publish=ts_to_iso(c.get("create_time")), likes=c.get("like_num"), replies=dig(c, "reply_new", "reply_total_cnt", default=0)))
    return [x for x in out if x]


def wxmp_stats(client, url: str) -> dict:
    d = client.post(EP["wechat_mp"]["stats"], {"url": url, "raw": False}).get("data") or {}
    likes = (to_int(d.get("like_count")) + to_int(d.get("old_like_count"))) if (d.get("like_count") is not None or d.get("old_like_count") is not None) else None
    return dict(views=d.get("read_num"), likes=likes, shares=d.get("share_count"), collects=d.get("collect_count"), comments=d.get("comment_count"))


SEARCH = dict(douyin=dy_search, xhs=xhs_search, kuaishou=ks_search, weibo=wb_search, bilibili=bili_search, zhihu=zh_search,
              wechat_channels=wxch_search, wechat_mp=wxmp_search)
COMMENTS = dict(douyin=dy_comments, xhs=xhs_comments, kuaishou=ks_comments, weibo=wb_comments, bilibili=bili_comments, zhihu=zh_comments,
                wechat_channels=wxch_comments, wechat_mp=wxmp_comments)


# ================================================================ 热榜
def parse_hotlist(platform: str, board: str, j: dict) -> list[dict]:
    """→ [{rank, word, hot_value, url}]，rank 从 1 开始。"""
    d = j.get("data") or {}
    out = []
    if (platform, board) == ("douyin", "热搜"):
        for i, w in enumerate(dig(d, "data", "word_list", default=[]) or [], 1):
            word = w.get("word", "")
            out.append(dict(rank=int(w.get("position") or i), word=word, hot_value=to_int(w.get("hot_value")),
                            url="https://www.douyin.com/search/" + word if word else ""))
        base = len(out)
        for i, w in enumerate(dig(d, "data", "trending_list", default=[]) or [], 1):        # 实时上升热点，排在主榜之后
            word = w.get("word", "")
            out.append(dict(rank=base + i, word=word, hot_value=to_int(w.get("hot_value")), url="https://www.douyin.com/search/" + word if word else ""))
    elif (platform, board) == ("douyin", "搜索热榜"):
        lst = dig(d, "data", "search_list", default=None) or dig(d, "data", "objs", default=[]) or []
        for i, w in enumerate(lst, 1):
            out.append(dict(rank=i, word=w.get("key_word", ""), hot_value=to_int(w.get("search_score")), url=""))
    elif platform == "weibo":
        for i, w in enumerate(d.get("data") or [], 1):
            word = w.get("keyword", "")
            out.append(dict(rank=i, word=word, hot_value=to_int(w.get("heat")), url="https://s.weibo.com" + str(w.get("keyword_url") or "") if w.get("keyword_url") else "",
                            top=bool(w.get("is_top"))))
    elif platform == "zhihu":
        for i, w in enumerate(d.get("data") or [], 1):
            t = w.get("target") or {}
            qid = t.get("id")
            out.append(dict(rank=i, word=clean_text(t.get("title", "")), hot_value=to_int(w.get("detail_text")),
                            url=f"https://www.zhihu.com/question/{qid}" if qid else ""))
    elif platform == "kuaishou":
        hots = d.get("hots") or []
        for i, w in enumerate(hots, 1):
            out.append(dict(rank=int(w.get("normalIndex") or i), word=w.get("keyword", ""), hot_value=to_int(w.get("hotValue")), url=""))
        for w in d.get("topHots") or []:            # 置顶（rank 0）
            out.append(dict(rank=0, word=w.get("keyword", ""), hot_value=to_int(w.get("hotValue")), url=""))
    return [x for x in out if x["word"]]


# ================================================================ 官方账号：搜索候选 / 拉取发布
def _cand(pk: str, uid: Any, name: str, verify: str = "", followers: Any = 0, org: bool = False, **extra) -> Optional[dict]:
    if not uid or not name:
        return None
    return dict(platform=pk, id=str(uid), name=clean_text(name, 80), verify_label=clean_text(verify, 120), followers=to_int(followers), org=bool(org),
                extra={k: v for k, v in extra.items() if v not in (None, "")})


def discover_users(client, pk: str, keyword: str, profile_checks: int = 3) -> list[dict]:
    """平台用户搜索 → 候选账号（抖音/微博再查前 N 个的资料页拿认证信息）。pk='wechat' 同时返回公众号与视频号。"""
    out: list[dict] = []
    if pk == "douyin":
        j = client.post(EP["douyin"]["user_search"], {"keyword": keyword, "cursor": 0})
        for u in dig(j, "data", "data", "user_list", default=[]) or []:
            out.append(_cand("douyin", u.get("user_id"), u.get("nick_name", ""), followers=u.get("fans_cnt")))
        out = [x for x in out if x]
        for c in out[:profile_checks]:
            u = dig(client.get(EP["douyin"]["profile"], {"sec_user_id": c["id"]}), "data", "user", default={}) or {}
            org = str(u.get("enterprise_verify_reason") or "")
            c.update(verify_label=clean_text(org or u.get("custom_verify") or ""), followers=to_int(u.get("follower_count")) or c["followers"], org=bool(org))
            c["extra"].update(unique_id=u.get("unique_id", ""), posts=to_int(u.get("aweme_count")))
    elif pk == "weibo":
        j = client.get(EP["weibo"]["user_search"], {"query": keyword, "page": 1})
        for u in dig(j, "data", "parsed_data", "users", default=[]) or []:
            out.append(_cand("weibo", u.get("uid"), u.get("name", ""), followers=u.get("fans")))
        out = [x for x in out if x]
        for c in out[:profile_checks]:
            u = dig(client.get(EP["weibo"]["profile"], {"uid": c["id"]}), "data", "user", default={}) or {}
            vt = int(u.get("verified_type") or -1) if str(u.get("verified_type") or "").lstrip("-").isdigit() else -1
            c.update(verify_label=clean_text(u.get("verified_reason") or ""), followers=to_int(u.get("followers_count")) or c["followers"],
                     org=bool(u.get("verified")) and 1 <= vt <= 7)
            c["extra"].update(posts=to_int(u.get("statuses_count")))
    elif pk == "xhs":
        j = client.get(EP["xhs"]["user_search"], {"keyword": keyword, "page": 1})
        for u in _walk_dicts(j.get("data")):
            uid = first(u, "id", "userid", "user_id")
            name = first(u, "name", "nickname", "nick_name")
            if uid and name and any(k in u for k in ("red_official_verified", "fans", "followers", "red_id", "desc", "sub_title")):
                org = bool(u.get("red_official_verified"))
                out.append(_cand("xhs", uid, name, verify=first(u, "red_official_verify_content", "verify_content", default="") or ("小红书官方认证" if org else ""),
                                 followers=first(u, "fans", "followers", default=0), org=org, red_id=u.get("red_id", "")))
    elif pk == "kuaishou":
        j = client.get(EP["kuaishou"]["user_search"], {"keyword": keyword, "pcursor": ""})
        for f in dig(j, "data", "mixFeeds", default=[]) or []:
            u = f.get("user") or {}
            vd = u.get("verifiedDetail") or {}
            out.append(_cand("kuaishou", u.get("user_id"), u.get("user_name", ""), verify=vd.get("description", ""), followers=u.get("fansCount"),
                             org=bool(u.get("verified")) and int(vd.get("type") or 0) >= 10, kwai_id=u.get("kwaiId", "")))
    elif pk == "bilibili":
        j = client.get(EP["bilibili"]["user_search"], {"keyword": keyword, "search_type": "user", "page_size": 10})
        for it in dig(j, "data", "data", "items", default=[]) or []:
            if it.get("goto") != "author":
                continue
            a = it.get("author") or {}
            ov = a.get("official_verify") or {}
            out.append(_cand("bilibili", it.get("param") or a.get("mid"), a.get("title", ""), verify=ov.get("desc", ""), followers=a.get("fans"),
                             org=int(ov.get("type", -1) if str(ov.get("type", "")).lstrip("-").isdigit() else -1) == 1))
    elif pk == "wechat":
        j = client.post(EP["wechat_mp"]["user_search"], {"keyword": keyword, "business_type": "account", "offset": 0, "raw": False})
        for it in dig(j, "data", "items", default=[]) or []:
            ji = it.get("jumpInfo") or {}
            typ = it.get("accTypeName", "")
            plat = {"公众号": "wechat_mp", "服务号": "wechat_mp", "视频号": "wechat_channels"}.get(typ)
            if not plat:
                continue
            vs = _json(ji.get("externalInfo")).get("VerifySource") or {}
            verify = vs.get("Description") or it.get("authInfo") or ""
            out.append(_cand(plat, ji.get("userName"), ji.get("nickName") or clean_text(it.get("title", "")), verify=verify, org=bool(verify),
                             acc_type=typ, desc=clean_text(it.get("desc", ""), 120)))
    return [x for x in out if x]


SKIP_NESTED = ("retweeted_status", "user", "author", "longText", "page_info", "comments", "hot_comments")


def _walk_dicts(o: Any, depth: int = 0, skip: tuple = ()) -> Iterator[dict]:
    """遍历嵌套字典；skip 中的键不下钻（如微博转发里被转的原帖 retweeted_status 不是本账号发布）。"""
    if depth > 8:
        return
    if isinstance(o, dict):
        yield o
        for k, v in o.items():
            if k not in skip:
                yield from _walk_dicts(v, depth + 1, skip)
    elif isinstance(o, list):
        for v in o:
            yield from _walk_dicts(v, depth + 1, skip)


def _generic_posts(pk: str, o: Any, id_keys: tuple, text_keys: tuple, time_keys: tuple, url_fn: Callable[[str], str], **count_keys) -> list[dict]:
    """结构未完全核验的“账号发布列表”接口：在响应里找同时有 ID、正文、时间的字典。"""
    out, seen = [], set()
    for d in _walk_dicts(o, skip=SKIP_NESTED):
        nid = first(d, *id_keys)
        txt = first(d, *text_keys)
        t = first(d, *time_keys)
        if nid in (None, "") or not isinstance(txt, str) or t in (None, "") or isinstance(nid, (dict, list)) or str(nid) in seen:
            continue
        seen.add(str(nid))
        p = make_post(pk, nid, text=txt, title=d.get("title", "") if d.get("title") != txt else "", publish=parse_time(t), url=url_fn(str(nid)),
                      **{k: first(d, *v, default=0) for k, v in count_keys.items()})
        if p:
            out.append(p)
    return out


def account_posts(client, pk: str, acc: dict) -> list[dict]:
    """官方账号近期发布。返回规范化条目（作者信息由调用方按官方账号填写）。"""
    aid = acc["id"]
    if pk == "douyin":
        j = client.get(EP["douyin"]["user_posts"], {"sec_user_id": aid, "max_cursor": "0", "count": 20})
        return [p for p in (dy_aweme(a) for a in dig(j, "data", "aweme_list", default=[]) or []) if p]
    if pk == "weibo":
        j = client.get(EP["weibo"]["user_posts"], {"uid": aid, "page": 1, "feature": 0})
        return _generic_posts("weibo", j.get("data"), ("idstr", "mid", "id"), ("text_raw", "text"), ("created_at",),
                              lambda i: f"https://weibo.com/{aid}/{i}", likes=("attitudes_count",), comments=("comments_count",), shares=("reposts_count",))
    if pk == "xhs":
        j = client.get(EP["xhs"]["user_posts"], {"user_id": aid})
        return _generic_posts("xhs", j.get("data"), ("note_id", "id"), ("desc", "display_title", "title"), ("time", "timestamp", "create_time", "last_update_time"),
                              lambda i: f"https://www.xiaohongshu.com/explore/{i}", likes=("likes", "liked_count"), comments=("comments_count",),
                              collects=("collected_count",), shares=("share_count",))
    if pk == "kuaishou":
        j = client.get(EP["kuaishou"]["user_posts"], {"user_id": aid, "pcursor": "", "sort": "latest"})
        return _generic_posts("kuaishou", j.get("data"), ("photo_id", "photoId"), ("caption",), ("timestamp",),
                              lambda i: f"https://www.kuaishou.com/short-video/{i}", likes=("like_count", "likeCount"), comments=("comment_count", "commentCount"),
                              views=("view_count", "viewCount"), shares=("share_count", "forward_count"))
    if pk == "bilibili":
        j = client.get(EP["bilibili"]["user_posts"], {"uid": aid, "pn": 1, "ps": 25, "order": "pubdate"})
        return _generic_posts("bilibili", j.get("data"), ("bvid",), ("description", "title"), ("created", "pubdate"),
                              lambda i: f"https://www.bilibili.com/video/{i}", views=("play",), comments=("comment", "review"))
    if pk == "wechat_mp":
        j = client.post(EP["wechat_mp"]["user_posts"], {"username": aid, "raw": False})
        out = []
        for a in dig(j, "data", "articles", default=[]) or []:
            url = _https(a.get("url") or a.get("content_url") or "")
            nid = first(a, "appmsgid", "aid", "msgid", default="") or url
            p = make_post("wechat_mp", nid, title=a.get("title", ""), text=first(a, "digest", "desc", default="") or a.get("title", ""),
                          publish=parse_time(first(a, "create_time", "publish_time", "datetime", "update_time")), url=url, extra=dict(doc_url=url))
            if p:
                out.append(p)
        return out
    if pk == "wechat_channels":
        j = client.post(EP["wechat_channels"]["user_posts"], {"username": aid, "raw": False})
        out = []
        for v in dig(j, "data", "videos", default=[]) or []:
            p = make_post("wechat_channels", first(v, "id", "object_id"), text=first(v, "description", "desc", "title", default=""),
                          publish=ts_to_iso(first(v, "create_time", "createtime")), likes=v.get("like_count"), comments=v.get("comment_count"),
                          shares=v.get("forward_count"), collects=v.get("fav_count"), extra=dict(object_id=str(first(v, "id", "object_id", default=""))))
            if p:
                out.append(p)
        return out
    return []


# ================================================================ 传播追踪：批量/单条互动数
def track_stats(client, pk: str, natives: list[str], urls: Optional[dict] = None) -> dict[str, dict]:
    """→ {native_id: {likes, comments, shares, collects, views}}（接口没给的字段为 None，不覆盖旧值）。"""
    out: dict[str, dict] = {}
    if pk == "douyin":
        for i in range(0, len(natives), 20):
            g = natives[i:i + 20]
            j = client.get(EP["douyin"]["stats"], {"aweme_ids": ",".join(g)})
            for s in dig(j, "data", "statistics_list", default=[]) or []:
                out[str(s.get("aweme_id"))] = dict(likes=s.get("digg_count"), views=s.get("play_count"), shares=s.get("share_count"),
                                                   comments=s.get("comment_count"), collects=s.get("collect_count"))
    elif pk == "kuaishou":
        for i in range(0, len(natives), 40):
            g = natives[i:i + 40]
            j = client.get(EP["kuaishou"]["stats"], {"photo_ids": ",".join(g)})
            for d in _walk_dicts(j.get("data")):
                pid = first(d, "photo_id", "photoId")
                if pid is not None and str(pid) in g and any(k in d for k in ("like_count", "likeCount", "view_count", "viewCount")):
                    out[str(pid)] = dict(likes=first(d, "like_count", "likeCount"), comments=first(d, "comment_count", "commentCount"),
                                         views=first(d, "view_count", "viewCount"), shares=first(d, "share_count", "forward_count", "shareCount"),
                                         collects=first(d, "collect_count", "collectCount"))
    elif pk == "weibo":
        for n in natives:
            s = dig(client.get(EP["weibo"]["stats"], {"status_id": n}), "data", "detailInfo", "status", default={}) or {}
            if s:
                out[n] = dict(likes=s.get("attitudes_count"), comments=s.get("comments_count"), shares=s.get("reposts_count"))
    elif pk == "bilibili":
        for n in natives:
            st = dig(client.get(EP["bilibili"]["stats"], {"bv_id": n}), "data", "data", "stat", default={}) or {}
            if st:
                out[n] = dict(likes=st.get("like"), comments=st.get("reply"), shares=st.get("share"), collects=st.get("favorite"), views=st.get("view"))
    elif pk == "xhs":
        for n in natives:                       # 单条 0.01 美元；20 条以上才值得用 0.2 美元的批量接口（调用方只对一级事件追踪）
            j = client.get(EP["xhs"]["stats"], {"note_id": n})
            for d in _walk_dicts(j.get("data")):
                if any(k in d for k in ("liked_count", "likes")) and any(k in d for k in ("comments_count", "collected_count")):
                    out[n] = dict(likes=first(d, "liked_count", "likes"), comments=first(d, "comments_count"), collects=first(d, "collected_count"),
                                  shares=first(d, "shared_count", "share_count"))
                    break
    elif pk == "wechat_mp":
        for n in natives:
            u = (urls or {}).get(n)
            if u:
                out[n] = wxmp_stats(client, u)
    return out


def native_from_url(pk: str, url: str) -> str:
    """sentinel 条目只有 URL 时反推平台原生ID（传播追踪用）。"""
    u = str(url or "")
    pats = {"douyin": r"/video/(\d+)", "kuaishou": r"(?:short-video/|photoId=)(\w+)", "xhs": r"/(?:explore|discovery/item)/([0-9a-f]{24})",
            "bilibili": r"(BV[0-9A-Za-z]{10})", "weibo": r"weibo\.com/\d+/(\w+)"}
    if pk == "wechat_mp":
        return u if "mp.weixin.qq.com" in u else ""
    m = re.search(pats.get(pk, r"$^"), u)
    return m.group(1) if m else ""


# ================================================================ 小红书蒲公英兜底
def _xsec_from_url(url: Any) -> str:
    try:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(str(url or "")).query)
        return str((qs.get("xsec_token") or [""])[0])
    except Exception:
        return ""


def pgy_note_from_square(item: Any) -> Optional[dict]:
    """蒲公英 get_content_square 单条 → 规范化小红书帖子（platform='xhs'）。"""
    if not isinstance(item, dict):
        return None
    ni = item.get("noteInfo") if isinstance(item.get("noteInfo"), dict) else item
    ui = item.get("userInfo") if isinstance(item.get("userInfo"), dict) else {}
    link = str(ni.get("noteLink") or "")
    nid = str(first(ni, "noteId", "note_id", "id", default="") or native_from_url("xhs", link)).strip()
    if not nid:
        return None
    ex = dict(xsec_token=_xsec_from_url(link), channel="tikhub_pgy", fallback="pgy")
    if ni.get("isAdNote") is not None:
        ex["is_ad"] = int(bool(ni.get("isAdNote")))
    return make_post(
        "xhs", nid,
        title=ni.get("title") or "",
        text=first(ni, "content", "desc", default="") or "",
        author=first(ui, "nickName", "nickname", "name", default=""),
        author_id=first(ui, "userId", "user_id", "id", default=""),
        followers=first(ui, "fansNum", "fans_num", "fans", default=0),
        publish=parse_time(first(ni, "notePublishTime", "createTime", "create_time")),
        url=f"https://www.xiaohongshu.com/explore/{nid}",
        likes=first(ni, "likeNum", "like_num", "likes", default=0),
        comments=first(ni, "cmtNum", "cmt_num", "comments_count", default=0),
        shares=first(ni, "shareNum", "share_num", default=0),
        collects=first(ni, "favNum", "fav_num", "collected_count", default=0),
        views=first(ni, "readNum", "read_num", "impNum", default=0),
        extra=ex,
    )


def pgy_content_square(client, search_word: str, *, page_num: int = 1, page_size: int = 34, date_range: int = 7,
                       biz_type: int = 1) -> tuple[list[dict], bool]:
    """蒲公英内容广场近 N 日热门笔记。返回 (posts, has_more)。"""
    body = {"search_word": search_word, "biz_type": int(biz_type), "date_range": int(date_range),
            "page_num": int(page_num), "page_size": int(page_size)}
    j = client.post(EP["xhs_pgy"]["square"], body) or {}
    d = dig(j, "data", "data")
    if not isinstance(d, dict):
        d = j.get("data") if isinstance(j.get("data"), dict) else {}
    raw = d.get("noteList")
    if not isinstance(raw, list):
        raw = []
    posts = [p for p in (pgy_note_from_square(x) for x in raw) if p]
    pg = d.get("pageInfoDto") if isinstance(d.get("pageInfoDto"), dict) else {}
    total = to_int(first(d, "total", default=0) or first(pg, "total", default=0))
    if not raw:
        has_more = False
    elif total > 0:
        has_more = page_num * page_size < min(total, 100)
    else:
        has_more = len(raw) >= page_size and page_num * page_size < 100
    return posts, has_more


def parse_pgy_note_detail(j: Any, note_id: str = "") -> Optional[dict]:
    """蒲公英 get_note_detail 响应 → 规范化小红书帖子（含正文、发布时间、互动数）。"""
    if not isinstance(j, dict):
        return None
    d = dig(j, "data", "data")
    if not isinstance(d, dict):
        d = j.get("data") if isinstance(j.get("data"), dict) else {}
    if not isinstance(d, dict) or not d:
        return None
    link = str(d.get("noteLink") or "")
    nid = str(first(d, "noteId", "note_id", "id", default="") or native_from_url("xhs", link) or note_id).strip()
    if not nid:
        return None
    ui = d.get("userInfo") if isinstance(d.get("userInfo"), dict) else {}
    t_obj = d.get("time") if isinstance(d.get("time"), dict) else {}
    publish = ts_to_iso(t_obj.get("createTime")) or parse_time(first(d, "createTime", "notePublishTime", "create_time"))
    ex = dict(xsec_token=_xsec_from_url(link), channel="tikhub_pgy", fallback="pgy")
    return make_post(
        "xhs", nid,
        title=d.get("title") or "",
        text=first(d, "content", "desc", default="") or "",
        author=first(d, "name", default="") or first(ui, "nickName", "nickname", "name", default=""),
        author_id=first(d, "userId", default="") or first(ui, "userId", "user_id", "id", default=""),
        followers=first(ui, "fansNum", "fans_num", "fans", default=0),
        publish=publish,
        url=f"https://www.xiaohongshu.com/explore/{nid}",
        likes=first(d, "likeNum", "like_num", "likes", default=0),
        comments=first(d, "cmtNum", "cmt_num", "comments_count", default=0),
        shares=first(d, "shareNum", "share_num", "shared_count", default=0),
        collects=first(d, "favNum", "fav_num", "collected_count", default=0),
        views=first(d, "readNum", "read_num", "impNum", default=0),
        extra=ex,
    )


def pgy_note_detail(client, note_id: str) -> Optional[dict]:
    j = client.post(EP["xhs_pgy"]["detail"], {"note_id": str(note_id)})
    return parse_pgy_note_detail(j, str(note_id))


def parse_pgy_note_comments(j: Any, post: dict) -> list[dict]:
    """蒲公英 get_note_comments 响应 → 规范化小红书一级评论列表。"""
    if not isinstance(j, dict):
        return []
    items = dig(j, "data", "data")
    if not isinstance(items, list):
        items = j.get("data") if isinstance(j.get("data"), list) else []
    out = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        c = entry.get("comment") if isinstance(entry.get("comment"), dict) else None
        if not c:
            continue
        umap = entry.get("userMap") if isinstance(entry.get("userMap"), dict) else {}
        uid_key = str(first(c, "userIdStr", "userId", default=""))
        uinfo = umap.get(uid_key) if isinstance(umap.get(uid_key), dict) else {}
        author = first(uinfo, "userNickName", "nickName", "nickname", "name", default="")
        author_id = str(first(uinfo, "userId", "user_id", default="") or "")
        publish = ts_to_iso(entry.get("createTime")) or parse_time(c.get("createTime"))
        ex = dict(channel="tikhub_pgy", fallback="pgy")
        if author_id:
            ex["author_id"] = author_id
        cm = make_comment(
            post, first(c, "idStr", "id"),
            text=c.get("content") or "",
            author=author,
            publish=publish,
            likes=first(c, "likeCount", "like_count", default=0),
            replies=first(c, "subCommentCount", "sub_comment_count", default=0),
            extra=ex,
        )
        if cm:
            out.append(cm)
    return out


def pgy_note_comments(client, post: dict) -> list[dict]:
    j = client.post(EP["xhs_pgy"]["comments"], {"note_id": post["native_id"]})
    return parse_pgy_note_comments(j, post)


# ================================================================ 信号指标：小红书指数 / 联想词 / 微博话题
_PGY_INDEX_FIELDS = (
    ("searchScore", "小红书搜索指数"),
    ("noteNum", "小红书笔记数"),
    ("userNum", "小红书创作人数"),
    ("impNum", "小红书曝光量"),
    ("readNum", "小红书阅读量"),
    ("engageNum", "小红书互动量"),
)
_PGY_STAT_RATIO_FIELDS = (
    ("searchScore30bm", "小红书搜索指数30日环比"),
    ("noteNum30bm", "小红书笔记数30日环比"),
    ("userNum30bm", "小红书创作人数30日环比"),
    ("impNum30bm", "小红书曝光量30日环比"),
    ("readNum30bm", "小红书阅读量30日环比"),
    ("engageNum30bm", "小红书互动量30日环比"),
    ("shareNum", "小红书分享数"),
    ("followCnt", "小红书关注数"),
)


def _fnum(v: Any) -> Optional[float]:
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_pgy_keyword_stat(j: Any, keyword: str, brand: str = "", date: Optional[str] = None) -> list[dict]:
    """蒲公英 get_keyword_stat 响应 → index_daily 指标行（30日环比 + 分享/关注；核心指标非零或带 dateKey 时也写入）。"""
    if not isinstance(j, dict):
        return []
    sw = dig(j, "data", "data", "searchWordData")
    if not isinstance(sw, dict):
        sw = dig(j, "data", "searchWordData")
    if not isinstance(sw, dict) or not sw:
        return []
    raw_date = str(sw.get("dateKey") or "").strip()[:10]
    d = raw_date if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_date) else (date or C.today())
    has_date = bool(raw_date)
    out = []
    for fk, metric in _PGY_INDEX_FIELDS:
        v = _fnum(sw.get(fk))
        if v is not None and (has_date or v != 0.0):
            out.append(dict(date=d, metric=metric, keyword=keyword, brand=brand, value=v))
    for fk, metric in _PGY_STAT_RATIO_FIELDS:
        v = _fnum(sw.get(fk))
        if v is not None:
            out.append(dict(date=d, metric=metric, keyword=keyword, brand=brand, value=v))
    return out


def parse_pgy_keyword_daily(j: Any, keyword: str, brand: str = "") -> list[dict]:
    """蒲公英 get_keyword_daily 响应 → 逐日 index_daily 指标行。"""
    if not isinstance(j, dict):
        return []
    rows = dig(j, "data", "data", "dailyData")
    if not isinstance(rows, list):
        rows = dig(j, "data", "dailyData")
    if not isinstance(rows, list):
        return []
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        d = str(r.get("dateKey") or "").strip()[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
            continue
        for fk, metric in _PGY_INDEX_FIELDS:
            v = _fnum(r.get(fk))
            if v is not None:
                out.append(dict(date=d, metric=metric, keyword=keyword, brand=brand, value=v))
    return out


def pgy_keyword_stat(client, keyword: str, brand: str = "", date: Optional[str] = None) -> list[dict]:
    j = client.post(EP["xhs_pgy"]["kw_stat"], {"search_word": keyword})
    return parse_pgy_keyword_stat(j, keyword, brand, date)


def pgy_keyword_daily(client, keyword: str, brand: str = "") -> list[dict]:
    j = client.post(EP["xhs_pgy"]["kw_daily"], {"search_word": keyword})
    return parse_pgy_keyword_daily(j, keyword, brand)


def parse_xhs_search_suggest(j: Any) -> list[str]:
    """小红书 web_v3/fetch_search_suggest → 去重联想词列表。"""
    if not isinstance(j, dict):
        return []
    items = dig(j, "data", "data", "sug_items")
    if not isinstance(items, list):
        items = dig(j, "data", "sug_items")
    if not isinstance(items, list):
        return []
    out, seen = [], set()
    for it in items:
        if isinstance(it, str):
            w = clean_text(it, 120)
        elif isinstance(it, dict):
            w = clean_text(first(it, "text", "word", "keyword", "query", "content", default=""), 120)
        else:
            continue
        if w and w not in seen:
            seen.add(w)
            out.append(w)
    return out


def xhs_search_suggest(client, keyword: str) -> list[str]:
    j = client.get(EP["xhs"]["suggest"], {"keyword": keyword})
    return parse_xhs_search_suggest(j)


def parse_douyin_item_sug(j: Any) -> list[str]:
    """抖音 douyin/index/fetch_item_sug → 去重联想词列表（容错多种常见响应结构）。"""
    if not isinstance(j, dict):
        return []
    candidates = [
        dig(j, "data", "data", "sug_list"), dig(j, "data", "data", "word_list"),
        dig(j, "data", "data", "item_list"), dig(j, "data", "data", "sug_items"),
        dig(j, "data", "data", "list"), dig(j, "data", "data"),
        dig(j, "data", "sug_list"), dig(j, "data", "word_list"),
        dig(j, "data", "item_list"), dig(j, "data", "sug_items"),
        dig(j, "data", "list"), j.get("data"),
    ]
    items = next((c for c in candidates if isinstance(c, list)), [])
    out, seen = [], set()
    for it in items:
        if isinstance(it, str):
            w = clean_text(it, 120)
        elif isinstance(it, dict):
            w = clean_text(
                first(it, "word", "content", "text", "name", "keyword", "query", "sug", "title", default="")
                or dig(it, "word_info", "word", default=""),
                120,
            )
        else:
            continue
        if w and w not in seen:
            seen.add(w)
            out.append(w)
    return out


def douyin_item_sug(client, keyword: str) -> list[str]:
    j = client.call("POST", EP["douyin"]["suggest"], params={"query": keyword}, body={})
    return parse_douyin_item_sug(j)


def parse_weibo_topic_search(j: Any) -> list[dict]:
    """微博 web_v2/fetch_topic_search → [{topic, read_count, discuss_count, url}]。"""
    if not isinstance(j, dict):
        return []
    items = dig(j, "data", "parsed_data", "items")
    if not isinstance(items, list):
        items = dig(j, "data", "items")
    if not isinstance(items, list):
        return []
    out, seen = [], set()
    for it in items:
        if not isinstance(it, dict):
            continue
        tp = it.get("topic") if isinstance(it.get("topic"), dict) else {}
        name = clean_text(first(tp, "name_plain", "name") or first(it, "topic_name", "name", "title", default=""), 200)
        name = name.strip("#").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(dict(
            topic=name,
            read_count=to_int(first(it, "read_count", "readCount", "reads", default=0)),
            discuss_count=to_int(first(it, "discuss_count", "discussCount", "discusses", default=0)),
            url=_https(str(first(tp, "url") or it.get("url") or "")),
        ))
    return out


def weibo_topic_search(client, query: str, page: int = 1) -> list[dict]:
    j = client.get(EP["weibo"]["topic"], {"query": query, "page": int(page)})
    return parse_weibo_topic_search(j)
