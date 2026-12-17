"""端到端（合成数据、临时目录）：OTA 登录采集库 → 导出 ext CSV → merge_ext → engine → 专项盯防 → workflow → analytics 看板数据。
验证新字段一路带到条目表、标志位评分不进星级均分、采集台账的“未采到”能传到看板。"""
import json
import os
import sqlite3
import sys
from unittest.mock import patch

import pandas as pd

S = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(S)
sys.path.insert(0, S)
sys.path.insert(0, os.path.join(ROOT, "collectors", "ota"))
sys.path.insert(0, os.path.join(ROOT, "collectors", "ext"))


def test_pipeline(tmp_path, monkeypatch):
    import store as ST
    from common import Review, Target
    import merge_ext as MX
    import engine as E
    import workflow as WF
    import analytics as A

    ext = tmp_path / "ext"; ext.mkdir()
    cdb = str(tmp_path / "collect.db"); sdb = str(tmp_path / "sentinel.db")
    monkeypatch.setattr(ST, "EXT_DIR", str(ext))
    st = ST.Store(cdb)
    # 同程：一条差评（标志位3）、一条五星好评里写了摔伤；美团/点评双端展示同一条
    t = Target(platform="同程", object_type="ship", object_id="182", title="世纪梦想号", brand="世纪", ship="世纪梦想号", mapping_status="已核验")
    rid = st.start_run("同程", "2026-12-06", "2026-12-13")
    st.save_object(rid, "同程", t, [
        Review(platform="同程", review_id="tc1", object_type="ship", object_id="182", content="世纪梦想号房间有霉味，空调坏了也没人修，很失望", publish_time="2026-12-12",
               rating_raw=3, rating_scale="tc_flag", brand="世纪", ship="世纪梦想号", mapping_status="已核验"),
        Review(platform="同程", review_id="tc2", object_type="ship", object_id="182", content="世纪梦想号服务很好，但是我妈在甲板滑倒骨折了", publish_time="2026-12-13",
               rating_raw=1, rating_scale="tc_flag", brand="世纪", ship="世纪梦想号", mapping_status="已核验")])
    st.finish_run(rid, "ok", 1)
    rid = st.start_run("美团", "2026-12-06", "2026-12-13")
    st.finish_run(rid, "auth_expired", 3, "二维码超时未扫")
    for pf, rid_ in (("美团", "m1"), ("大众点评", "d1")):
        tt = Target(platform=pf, object_type="poi", object_id="p1", title="世纪游轮重庆码头", brand="世纪")
        r2 = st.start_run(pf + "x", "", "")
        st.save_object(r2, pf, tt, [Review(platform=pf, review_id=rid_, object_type="poi", object_id="p1", content="世纪游轮码头排队登船太慢，等了两个小时",
                                           publish_time="2026-12-11", rating_raw=20, rating_scale="5star", rating_5=2.0, brand="世纪", native_link_id="X9")])
    for pf in ("同程", "美团", "大众点评"):
        st.export_ext(pf)
    # merge
    monkeypatch.setattr(MX, "EXT", str(ext)); monkeypatch.setattr(MX, "OUT", str(tmp_path / "ext_items.csv")); monkeypatch.setattr(MX, "STATUS", str(tmp_path / "ms.json"))
    (ext / "broken.csv").write_bytes(b"\x00\x01not,a\ncsv")
    MX.main()
    ms = json.load(open(tmp_path / "ms.json"))
    assert ms["failed_files"] and ms["by_platform"] == {"同程": 2, "美团": 1, "大众点评": 1}
    # engine
    monkeypatch.setattr(E, "DATA", str(tmp_path)); monkeypatch.setattr(E, "DB", sdb)
    monkeypatch.setattr(E, "load_ota", lambda: []); monkeypatch.setattr(E, "load_social", lambda: [])
    items, events = E.build("2026-12-13")
    watch = E.W_.run(items, E.RISK.get("case_watch") or [], E.neutralize)
    E.save(items, events, watch)
    tc = items[items.platform == "同程"].set_index("review_id")
    assert tc.loc["tc1", "sentiment"] == "负面" and pd.isna(tc.loc["tc1", "rating_star"]) and tc.loc["tc1", "rating_scale"] == "tc_flag"
    assert tc.loc["tc2", "category"] == "重大风险" and tc.loc["tc2", "needs_review"] == 1 and tc.loc["tc2", "risk_level"] <= 2
    dup = items[items.platform.isin(["美团", "大众点评"])]
    assert (dup.dup_of != "").sum() == 1                    # 双端展示：一条标为重复
    # workflow
    monkeypatch.setattr(WF, "DB", sdb); monkeypatch.setattr(WF, "OUTBOX", str(tmp_path)); monkeypatch.setattr(WF, "wecom_cfg", lambda: {})
    with patch.object(WF, "send_wecom", return_value=("dry_run", "outbox")):
        WF.sync("2026-12-13")
    c = sqlite3.connect(sdb)
    assert c.execute("select count(*) from alerts").fetchone()[0] >= 1
    assert c.execute("select count(*) from cases").fetchone()[0] >= 1
    c.close()
    # analytics
    monkeypatch.setattr(A, "DATA", str(tmp_path)); monkeypatch.setattr(A, "COLLECT_DB", cdb)
    D = A.build("2026-12-13")
    gaps = {g["渠道"] for g in D["data_gaps"]}
    assert "美团" in gaps and "同程" not in gaps
    assert any(r.get("risk_signal") for r in D["review_queue"])
