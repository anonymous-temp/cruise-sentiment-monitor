"""马蜂窝公开问答采集（m 站问答搜索 + 公开分页 JSON），不登录、不过任何验证；遇验证页即跳过该词。
输出：collectors/ext/data/<日期>/mafengwo_wenda.csv，sentinel/data/ext/mafengwo.csv"""
import os, sys, re, json, csv, html, time, random, urllib.parse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ota_ext_collect as O

KEYS = ["三峡游轮", "长江游轮", "长江三峡游轮", "世纪游轮", "世纪荣耀", "世纪凯歌", "世纪传奇", "世纪神话", "世纪绿洲", "世纪宝石", "世纪天子",
        "世纪梦想", "世纪远航", "世纪辉煌", "美维游轮", "美维凯娜", "维多利亚游轮", "黄金游轮", "长江黄金", "总统游轮", "长江行", "长江探索",
        "长航游轮", "重庆轮船", "华夏神女", "楚天游轮", "星际游轮", "三峡邮轮", "宜昌游轮", "重庆游轮"]
TOPIC = re.compile(r"游轮|邮轮|游船|三峡|长江|船票|登船|下水|上水|美维|维多利亚|楚天|华夏神女|星际|长航|世纪(荣耀|凯歌|传奇|神话|绿洲|宝石|天子|梦想|远航|辉煌|钻石)")
BASE = "https://m.mafengwo.cn"

def parse(h, key):
    out = []
    for li in re.findall(r"<li>\s*<a href=\"/wenda/detail-(\d+)\.html\">(.*?)</a>\s*</li>", h, re.S):
        qid, b = li
        t = O.clean(html.unescape((re.findall(r"<h2>(.*?)</h2>", b, re.S) or [""])[0]))
        ans = O.clean(html.unescape((re.findall(r'<div class="ans-nr">.*?<p\s*>(.*?)</p>', b, re.S) or [""])[0]))
        user = O.clean((re.findall(r"<span\s*>([^<]*)</span>", b) or [""])[0])
        mdd = O.clean((re.findall(r'class="fl-l">([^<]*)<', b) or [""])[0])
        nums = re.findall(r"<b>(?:<em>)?(\d+)", b)
        v, a, z = (list(map(int, nums)) + [0, 0, 0])[:3]
        out.append(dict(qid=qid, key=key, title=t, answer=ans, user=user, mdd=mdd, views=v, answers=a, likes=z,
                        url=f"{BASE}/wenda/detail-{qid}.html"))
    return out

def main():
    src = "mafengwo"; rows = {}; stat = {}
    for k in KEYS:
        ref = f"{BASE}/wenda/list/search?key={urllib.parse.quote(k)}"
        try:
            h = O.req(src, ref, headers={"Accept": "text/html"})
        except Exception as e:
            stat[k] = f"skip:{type(e).__name__}"; O.pause(); continue
        got = parse(h, k); m = re.search(r'data-more="(\d)"', h); more = m and m.group(1) == "1"; page = 2; total = None; miss = 0
        while more and page <= 30:
            O.pause()
            try:
                d = json.loads(O.req(src, f"{BASE}/wenda/ajax_qa/more?" + urllib.parse.urlencode(dict(type="", mddid="", tid="", sort=0, key=k, page=page)),
                                     headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"}, referer=ref))
            except Exception as e:
                stat[k + "_p%d" % page] = f"stop:{type(e).__name__}"; break
            dd = d.get("data") or {}; total = dd.get("total", total)
            pg_rows = parse(dd.get("html", ""), k); got += pg_rows; more = bool(dd.get("has_more")); page += 1
            # 模糊搜索后段多为无关问题：连续 2 页没有游轮/三峡相关内容就停止翻页
            miss = 0 if any(TOPIC.search(r["title"] + r["answer"]) for r in pg_rows) else miss + 1
            if miss >= 2: break
        n0 = len(rows)
        for r in got:
            if r["qid"] in rows: rows[r["qid"]]["key"] += "|" + k; continue
            rows[r["qid"]] = r
        stat[k] = dict(found=len(got), new=len(rows) - n0, total=total)
        print("mfw", k, stat[k], flush=True); O.pause()
    rs = [r for r in rows.values() if TOPIC.search(r["title"] + r["answer"])]
    O.write("mafengwo_wenda.csv", rs)
    normalize(rs, stat)

def normalize(rs, stat):
    src = "mafengwo"
    rs = [r for r in rs if TOPIC.search(r["title"] + r["answer"])]
    items = []
    for r in rs:
        txt = (r["title"] + "\n" + r["answer"]).strip()
        it = O.item("马蜂窝", O.brand_of(txt), "|".join(O.ships_of(txt)), r["title"], txt, "", r["url"], "", "", likes=r["likes"], parent=r["qid"])
        it.update(source_type="问答", platform_key="mafengwo", author=r["user"], comments=r["answers"], views=r["views"], query=r["key"], theme="问答/攻略")
        items.append(it)
    n = O.write_norm(src, items)
    sp = os.path.join(O.OUTD, "status.json"); st = json.load(open(sp)) if os.path.exists(sp) else {}
    st["mafengwo"] = dict(route="m站问答搜索(公开)", questions=len(rs), normalized=n, per_key=stat, calls=O.CALLS.get(src, 0),
                          note="问答详情页/游记详情页/目的地页返回验证页，按规定跳过，仅取列表公开的问题+精选回答摘要")
    json.dump(st, open(sp, "w"), ensure_ascii=False, indent=1)
    print("mafengwo done", len(rs), n)

if __name__ == "__main__":
    if "--renorm" in sys.argv:  # 只用已采到的列表重新过滤/归一化，不发请求
        rs = list(csv.DictReader(open(os.path.join(O.OUTD, "mafengwo_wenda.csv"), encoding="utf-8-sig")))
        for r in rs: r["likes"] = int(r["likes"] or 0); r["answers"] = int(r["answers"] or 0); r["views"] = int(r["views"] or 0)
        sp = os.path.join(O.OUTD, "status.json"); st = json.load(open(sp)) if os.path.exists(sp) else {}
        normalize(rs, (st.get("mafengwo") or {}).get("per_key", {}))
    else:
        main()
