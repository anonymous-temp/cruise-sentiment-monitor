"""百度指数官方 API：请求格式、参数校验、付费任务不重复提交/中断续轮询、结果文件解析、令牌续期、台账。"""
import io
import json
import os
import zipfile

import pytest

import baidu_index as B
import idx_common as C
from idx_common import Keyword, iter_dates
from idx_testlib import FakeHttp, fixture

API = fixture("baidu_api.json")
CRED = {"userName": "cruise_ops", "accessToken": "OLD_TOKEN"}
KWS = [Keyword("世纪游轮", "世纪"), Keyword("三峡游轮", "行业"), Keyword("世纪绿洲", "世纪")]
URL = "http://example.invalid/index_result_14293.zip?param=foo"


def result_zip(start, end, words=("世纪游轮", "三峡游轮"), blank=None):
    buf = io.StringIO()
    buf.write("关键词,日期,设备,地域,指数\n")
    for w in words:
        for i, d in enumerate(iter_dates(start, end)):
            v = "" if blank == (w, d) else str(100 * (i + 1) + len(w))
            buf.write(f"{w},{d},全部,全国,{v}\n")
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("search_index.csv", buf.getvalue().encode("utf-8-sig"))
    return z.getvalue()


def test_request_format_and_check_keywords():
    http = FakeHttp({"checkKeywords": API["checkKeywords"]})
    api = B.BaiduIndexAPI("cruise_ops", "TKN", http=http)
    assert api.check_keywords(["世纪游轮", "三峡游轮", "世纪绿洲"]) == {"世纪游轮": True, "三峡游轮": True, "世纪绿洲": False}
    c = http.calls[0]
    assert c["url"] == "https://api.baidu.com/json/sms/service/IndexApiService/checkKeywords"
    assert c["body"] == {"header": {"userName": "cruise_ops", "accessToken": "TKN"}, "body": {"keyword": ["世纪游轮", "三峡游轮", "世纪绿洲"]}}
    assert c["headers"]["Content-Type"].startswith("application/json")


def test_check_keywords_batches_of_100():
    http = FakeHttp({"checkKeywords": API["checkKeywords"]})
    B.BaiduIndexAPI("u", "t", http=http).check_keywords([f"词{i:03d}" for i in range(250)])
    assert [len(c["body"]["body"]["keyword"]) for c in http.calls] == [100, 100, 50]


def test_api_error_header_status():
    http = FakeHttp({"refreshAccessToken": API["error_no_permission"]})
    with pytest.raises(B.BaiduApiError) as e:
        B.BaiduIndexAPI("u", "t", http=http).refresh_access_token()
    assert e.value.codes == [9016002]


def test_validate_task_body():
    s, e = C.date_range(3)
    B.validate_task_body(B.task_body("search", s, e, ["pc", "mobile"], ["世纪游轮"]))
    bad = [B.task_body("search", s, e, ["all", "pc"], ["世纪游轮"]),            # all 不能与 pc/mobile 同传
           B.task_body("search", s, e, ["all"], [f"w{i}" for i in range(101)]),   # 超过 100 词
           B.task_body("search", s, C.today().isoformat(), ["all"], ["世纪游轮"]),  # 结束日晚于 T-1
           B.task_body("feed", "2017-01-01", "2017-02-01", ["all"], ["世纪游轮"]),  # 资讯指数最早 2017-07-03
           B.task_body("news", s, e, ["all"], ["世纪游轮"])]
    for b in bad:
        with pytest.raises(ValueError):
            B.validate_task_body(b)
    # 关键词顺序不同 = 同一个任务
    assert B.task_key(B.task_body("search", s, e, ["all"], ["a", "b"])) == B.task_key(B.task_body("search", s, e, ["all"], ["b", "a"]))


def test_task_resume_never_resubmits_paid_task(idx):
    start, end = C.date_range(3)
    # 第 1 次运行：提交任务，轮询一次仍在计算 → 留给下次
    h1 = FakeHttp({"refreshAccessToken": API["refreshAccessToken"], "checkKeywords": API["checkKeywords"],
                   "createTask": API["createTask"], "getResult": API["getResult_running"]})
    r1 = B.crawl_api(idx, KWS, start, end, CRED, poll_s=0, max_wait_s=0, http=h1, log=lambda *_: None, sleep=lambda s: None)
    assert h1.count("createTask") == 1 and r1["status"] == "partial"
    sent = h1.calls[[c["method"] for c in h1.calls].index("createTask")]["body"]
    assert sent["header"]["accessToken"] == "eyJhbGciOiJIUzM4NCJ9.NEW.TOKEN"       # 先续期再用新令牌
    assert sent["body"] == {"datasource": "search", "dateRange": {"start": start, "end": end}, "device": ["all"],
                            "region": {"isAll": True}, "keyword": ["世纪游轮", "三峡游轮"]}            # 未收录词不提交（不花配额）
    t = idx.tasks_open()
    assert len(t) == 1 and t[0]["task_id"] == "14293" and t[0]["status"] == "running"
    ni = idx.c.execute("select count(*), max(value) from index_daily where keyword='世纪绿洲' and status='not_indexed'").fetchone()
    assert ni[0] == 3 and ni[1] is None
    # 第 2 次运行（模拟进程被杀后重跑）：不得再次 createTask，只续轮询 → 完成 → 下载 → 解析入库
    h2 = FakeHttp({"checkKeywords": API["checkKeywords"], "getResult": API["getResult_finished"]}, files={URL: result_zip(start, end)})
    r2 = B.crawl_api(idx, KWS, start, end, CRED, poll_s=0, max_wait_s=0, http=h2, log=lambda *_: None, sleep=lambda s: None)
    assert h2.count("createTask") == 0 and h2.count("refreshAccessToken") == 0
    assert h2.calls[0]["body"]["header"]["accessToken"] == "eyJhbGciOiJIUzM4NCJ9.NEW.TOKEN"   # 用续期后保存的令牌
    assert r2["status"] == "ok_new" and r2["done"] == 3
    assert idx.c.execute("select count(*) from index_daily where provider='baidu_api' and status='ok'").fetchone()[0] == 6
    assert idx.task_get(t[0]["task_key"])["status"] == "parsed"
    assert os.path.exists(os.path.join(C.DATA_DIR, "baidu_api", "14293.zip"))
    # 第 3 次运行：库内已齐 → 不提交新任务（同日重跑幂等、不花配额）
    h3 = FakeHttp({"checkKeywords": API["checkKeywords"]})
    r3 = B.crawl_api(idx, KWS, start, end, CRED, poll_s=0, max_wait_s=0, http=h3, log=lambda *_: None, sleep=lambda s: None)
    assert h3.count("createTask") == 0 and r3["status"] == "ok_no_new"
    runs = idx.c.execute("select platform, status from runs order by started_at").fetchall()
    assert [tuple(r) for r in runs] == [("百度指数", "partial"), ("百度指数", "ok_new"), ("百度指数", "ok_no_new")]


def test_interrupted_submit_is_not_retried(idx):
    s, e = C.date_range(2)
    body = B.task_body("search", s, e, ["all"], ["世纪游轮"])
    idx.task_put(B.task_key(body), provider="baidu_api", status="submitting", request=json.dumps(body))
    http = FakeHttp({})
    with pytest.raises(B.BaiduApiError, match="中断"):
        B.BaiduApiRunner(B.BaiduIndexAPI("u", "t", http=http), idx, log=lambda *_: None).ensure_task(body)
    assert http.calls == []


def test_expired_task_needs_explicit_resubmit(idx):
    s, e = C.date_range(2)
    body = B.task_body("search", s, e, ["all"], ["世纪游轮"])
    http = FakeHttp({"createTask": API["createTask"], "getResult": API["getResult_expired"]})
    run = B.BaiduApiRunner(B.BaiduIndexAPI("u", "t", http=http), idx, poll_s=0, max_wait_s=0, sleep=lambda s: None, log=lambda *_: None)
    t = run.ensure_task(body)
    with pytest.raises(B.BaiduApiError, match="过期"):
        run.wait_result(t)
    with pytest.raises(B.BaiduApiError, match="allow-resubmit"):
        run.ensure_task(body)
    run.allow_resubmit_expired = True
    run.ensure_task(body)
    assert http.count("createTask") == 2


def test_create_task_api_error_clears_submitting(idx):
    s, e = C.date_range(2)
    body = B.task_body("search", s, e, ["all"], ["世纪游轮"])
    http = FakeHttp({"createTask": API["error_no_permission"]})
    run = B.BaiduApiRunner(B.BaiduIndexAPI("u", "t", http=http), idx, log=lambda *_: None)
    with pytest.raises(B.BaiduApiError):
        run.ensure_task(body)
    assert idx.task_get(B.task_key(body))["status"] == "abandoned"     # 接口明确拒绝 = 没建任务，下次可以正常提交


def test_parse_result_long_with_missing_day(tmp_path):
    s, e = C.date_range(3)
    p = tmp_path / "r.zip"
    p.write_bytes(result_zip(s, e, blank=("三峡游轮", s)))
    rows = B.parse_result_file(str(p), "search", ["all"], {"世纪游轮": "世纪", "三峡游轮": "行业"}, s, e)
    assert len(rows) == 6
    miss = [r for r in rows if r.status == "missing"]
    assert len(miss) == 1 and miss[0].keyword == "三峡游轮" and miss[0].value is None
    assert {r.device for r in rows} == {"all"} and {r.metric for r in rows} == {"search_index"} and {r.brand for r in rows} == {"世纪", "行业"}


def test_parse_result_wide_per_device_files(tmp_path):
    s, e = C.date_range(2)
    d1, d2 = iter_dates(s, e)
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("pc.csv", f"关键词,{d1},{d2}\n世纪游轮,10,11\n".encode("gb18030"))
        f.writestr("mobile.csv", f"关键词,{d1},{d2}\n世纪游轮,90,-\n".encode("gb18030"))
    p = tmp_path / "w.zip"
    p.write_bytes(z.getvalue())
    rows = B.parse_result_file(str(p), "search", ["pc", "mobile"], {"世纪游轮": "世纪"}, s, e)
    by = {(r.device, r.date): (r.value, r.status) for r in rows}
    assert by[("pc", d1)] == (10.0, "ok") and by[("wise", d1)] == (90.0, "ok") and by[("wise", d2)] == (None, "missing")


def test_parse_result_unknown_layout(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("foo,bar\n1,2\n", encoding="utf-8")
    with pytest.raises(B.LayoutChanged):
        B.parse_result_file(str(p), "search", ["all"], {"世纪游轮": "世纪"}, *C.date_range(2))


def test_token_refresh_state(idx):
    http = FakeHttp({"refreshAccessToken": API["refreshAccessToken"]})
    api = B.BaiduIndexAPI(CRED["userName"], B.effective_token(CRED), http=http)
    assert B.refresh_token(api, CRED)["refreshed"] is True
    assert B.refresh_token(api, CRED)["refreshed"] is False            # 12 小时内不重复续期
    assert B.effective_token(CRED).endswith("NEW.TOKEN")
    p = os.path.join(C.DATA_DIR, B.AUTH_STATE)
    assert oct(os.stat(p).st_mode & 0o777) == "0o600"
    # 人工在配置里换了新令牌 → 以配置为准
    assert B.effective_token({"userName": "cruise_ops", "accessToken": "MANUAL"}) == "MANUAL"


def test_selftest_uses_free_combo():
    http = FakeHttp({"createTask": API["createTask"], "getResult": API["getResult_finished"]})
    r = B.selftest(CRED, http=http, sleep=lambda s: None)
    body = http.calls[0]["body"]["body"]
    assert body == {"datasource": "search", "dateRange": {"start": "2020-01-01", "end": "2020-01-31"}, "device": ["all"],
                    "region": {"isAll": True}, "keyword": ["百度指数"]}
    assert r["status"] == "finished"


def _old_task(idx, start, end, task_id="9001", status="running", words=("世纪游轮", "三峡游轮")):
    body = B.task_body("search", start, end, ["all"], list(words))
    idx.task_put(B.task_key(body), provider="baidu_api", task_id=task_id, status=status, request=json.dumps(body, ensure_ascii=False, sort_keys=True))
    return body


def test_previous_window_task_resumed_before_new_submit(idx):
    """昨天提交、今天窗口已变（task_key 不同）的任务：先续轮询入库，不因窗口变化而重复付费。"""
    start, end = C.date_range(3)
    old_s, old_e = iter_dates(start, end)[0], iter_dates(start, end)[1]
    _old_task(idx, old_s, old_e)
    # 旧任务仍在计算 → 本次不提交任何新任务
    h1 = FakeHttp({"refreshAccessToken": API["refreshAccessToken"], "checkKeywords": API["checkKeywords"], "getResult": API["getResult_running"]})
    r1 = B.crawl_api(idx, KWS, start, end, CRED, poll_s=0, max_wait_s=0, http=h1, log=lambda *_: None, sleep=lambda s: None)
    assert h1.count("createTask") == 0 and r1["status"] == "partial" and "仍在计算" in r1["error"]
    # 旧任务完成 → 先入库旧窗口，再只为缺的日期提交新任务
    fin = dict(API["getResult_finished"])
    h2 = FakeHttp({"checkKeywords": API["checkKeywords"], "getResult": [fin, API["getResult_running"]], "createTask": API["createTask"]},
                  files={URL: result_zip(old_s, old_e)})
    B.crawl_api(idx, KWS, start, end, CRED, poll_s=0, max_wait_s=0, http=h2, log=lambda *_: None, sleep=lambda s: None)
    assert idx.c.execute("select count(*) from index_daily where provider='baidu_api' and status='ok'").fetchone()[0] == 4
    assert h2.count("createTask") == 1
    new_body = [c for c in h2.calls if c["method"] == "createTask"][0]["body"]["body"]
    assert new_body["dateRange"] == {"start": end, "end": end}            # 只补缺的那天


def test_unparseable_result_blocks_new_paid_tasks(idx):
    start, end = C.date_range(2)
    _old_task(idx, start, end, status="running")
    bad = io.BytesIO()
    with zipfile.ZipFile(bad, "w") as f:
        f.writestr("x.csv", "foo,bar\n1,2\n")
    h = FakeHttp({"refreshAccessToken": API["refreshAccessToken"], "checkKeywords": API["checkKeywords"], "getResult": API["getResult_finished"],
                  "createTask": API["createTask"]}, files={URL: bad.getvalue()})
    r = B.crawl_api(idx, KWS, start, end, CRED, poll_s=0, max_wait_s=0, http=h, log=lambda *_: None, sleep=lambda s: None)
    assert r["status"] == "parser_broken" and h.count("createTask") == 0
    t = idx.tasks_open()[0]
    assert t["status"] == "downloaded" and "无法识别" in t["error"]       # 文件保留，修好解析器后重跑即可入库，不必重新付费


def test_token_refresh_failure_is_auth_expired(idx):
    start, end = C.date_range(2)
    h = FakeHttp({"refreshAccessToken": API["error_no_permission"]})
    r = B.crawl_api(idx, KWS, start, end, CRED, http=h, log=lambda *_: None, sleep=lambda s: None)
    assert r["status"] == "auth_expired" and "手动获取新令牌" in r["error"] and h.count("createTask") == 0


def test_invalid_body_leaves_no_submitting_marker(idx):
    body = B.task_body("search", "2026-01-01", C.today().isoformat(), ["all"], ["世纪游轮"])
    with pytest.raises(ValueError):
        B.BaiduApiRunner(B.BaiduIndexAPI("u", "t", http=FakeHttp({})), idx, log=lambda *_: None).ensure_task(body)
    assert idx.task_get(B.task_key(body)) is None


# ---- 2026-12-15 复核修复：不重复购买、网关错误不当作“未建任务”、缺词不当作未收录 ----
def test_missing_window_does_not_rebuy_known_gaps(idx):
    from idx_common import IndexRow
    s, e = "2026-11-01", "2026-11-30"
    rows = [IndexRow(d, "baidu_api", "百度", "search_index", "世纪游轮", "世纪", "全国", "all", 10.0, "ok", "v") for d in iter_dates(s, e)]
    rows[3] = IndexRow("2026-11-04", "baidu_api", "百度", "search_index", "世纪游轮", "世纪", "全国", "all", None, "not_indexed", "v")
    rows[5] = IndexRow("2026-11-06", "baidu_api", "百度", "search_index", "世纪游轮", "世纪", "全国", "all", None, "missing", "v")
    idx.upsert(rows)
    assert B.missing_window(idx, "baidu_api", "search_index", ["世纪游轮"], ["all"], s, e) is None      # 旧的未收录/缺失不再花配额
    idx.upsert([IndexRow("2026-11-30", "baidu_api", "百度", "search_index", "世纪游轮", "世纪", "全国", "all", None, "missing", "v2")])
    idx.c.execute("update index_daily set status='missing', value=null where date='2026-11-30'"); idx.c.commit()
    assert B.missing_window(idx, "baidu_api", "search_index", ["世纪游轮"], ["all"], s, e) == ("2026-11-30", e)   # 最近3天的缺失（T-1 未更新）可补
    assert B.missing_window(idx, "baidu_api", "search_index", ["世纪游轮"], ["all"], s, "2026-12-02") == ("2026-11-30", "2026-12-02")


def test_create_task_gateway_error_keeps_submitting(idx):
    from idx_testlib import Resp
    s, e = C.date_range(2)
    body = B.task_body("search", s, e, ["all"], ["世纪游轮"])
    http = FakeHttp({"createTask": Resp({"message": "gateway timeout"}, status_code=504)})
    run = B.BaiduApiRunner(B.BaiduIndexAPI("u", "t", http=http), idx, log=lambda *_: None)
    with pytest.raises(B.BaiduApiError):
        run.ensure_task(body)
    assert idx.task_get(B.task_key(body))["status"] == "submitting"     # 结果未知：保留标记，阻止下次重复提交
    with pytest.raises(B.BaiduApiError, match="中断"):
        run.ensure_task(body)
    assert http.count("createTask") == 1


def test_partial_failure_with_task_id_is_accepted(idx):
    s, e = C.date_range(2)
    body = B.task_body("search", s, e, ["all"], ["世纪游轮"])
    ok = API["createTask"]
    partial = dict(ok, header=dict(ok.get("header") or {}, status=1, failures=[{"code": 9999, "message": "部分失败"}]))
    http = FakeHttp({"createTask": partial})
    t = B.BaiduApiRunner(B.BaiduIndexAPI("u", "t", http=http), idx, log=lambda *_: None).ensure_task(body)
    assert t["task_id"] and t["status"] == "running"
