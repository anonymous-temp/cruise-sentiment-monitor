#!/usr/bin/env python3
"""把 sentinel/data/ext/*.csv（途牛/同程/去哪儿/飞猪/美团/点评登录采集、TikHub、人工网页检索等）合并为 sentinel/data/ext_items.csv，
供 engine.load_ext() 读入。每次全量重建，可重复执行。

2026-12-15 修订（monitor-review 第3节第4条）：
 - 保留全部列：OTA 登录采集新增的原生评价ID、原始评分与口径、商家回复、追评、修改时间、映射状态、双端关联ID 等一并带入引擎；
 - 同一 item_id 出现多份时保留“最新的一份”（version / collected_at 最大），不再默认取第一份；
 - 读取失败的文件不再静默跳过：写入 sentinel/data/ext_merge_status.json，并打印到 stderr；--strict 时退出码非零；
 - 只接受评论/内容类记录（source_type ∈ 商品评价/内容/评论区）；商品经营快照、指数点位不进入舆情条目表。
用法: python3 collectors/ext/merge_ext.py [--strict]
"""
import argparse, glob, hashlib, json, os, sys, datetime as dt
import pandas as pd
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXT = os.path.join(ROOT, "sentinel", "data", "ext"); OUT = os.path.join(ROOT, "sentinel", "data", "ext_items.csv")
STATUS = os.path.join(ROOT, "sentinel", "data", "ext_merge_status.json")
COLS = ["item_id", "source_type", "platform", "platform_key", "brand_hint", "ship_hint", "title", "text", "author", "date", "url", "rating", "likes",
        "comments", "shares", "collects", "views", "product", "query", "theme", "parent_id", "collected_at", "parent_text"]  # parent_text：评论所属帖子的标题+正文（可选，供评论语境关联品牌）
REVIEW_TYPES = {"商品评价", "内容", "评论区"}
NUM = ("likes", "comments", "shares", "collects", "views")


def main(strict=False):
    fs = sorted(glob.glob(os.path.join(EXT, "*.csv"))); parts = []; failed = []; skipped_rows = {}
    for f in fs:
        try:
            d = pd.read_csv(f, dtype=str, keep_default_na=False)
        except Exception as e:
            failed.append(dict(file=os.path.basename(f), error=f"{type(e).__name__}: {e}"[:300])); continue
        if "text" not in d or "item_id" not in d:
            failed.append(dict(file=os.path.basename(f), error="缺少 item_id/text 列（不是条目文件）")); continue
        for c in COLS:
            if c not in d: d[c] = ""
        bad = ~d.source_type.isin(REVIEW_TYPES)
        if bad.any(): skipped_rows[os.path.basename(f)] = int(bad.sum())
        d["_src"] = os.path.basename(f)
        parts.append(d[~bad])
    df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=COLS)
    df = df[df.text.fillna("").str.strip() != ""]
    # 同一条多份：保留版本号/采集时间最新的一份
    df["_v"] = pd.to_numeric(df.get("version", pd.Series("", index=df.index)), errors="coerce").fillna(0)
    df = df.sort_values(["_v", "collected_at"]).drop_duplicates("item_id", keep="last")
    # 途牛的点评是按品牌系列汇总展示的：同一条点评会出现在该系列的几十个打包产品下。
    # 入库前按（平台+日期+正文）折叠为一条，船名/产品置空（汇总点评不能对应到具体船或产品）。
    tn = df.platform == "途牛"
    if tn.any():
        t = df[tn].copy()
        t["k"] = t.date.fillna("") + "|" + t.text.str.replace(r"\s+", "", regex=True).str[:100]
        t = t.drop_duplicates("k", keep="last")
        t["item_id"] = ["tn" + hashlib.md5(("途牛|" + k).encode()).hexdigest()[:14] for k in t.k]
        t["ship_hint"] = ""; t["title"] = ""; t["product"] = "途牛（品牌系列汇总点评）"; t["parent_id"] = ""
        print("途牛折叠: %d 行 -> %d 条不重复点评" % (tn.sum(), len(t)))
        df = pd.concat([df[~tn], t.drop(columns="k")], ignore_index=True)
    for c in df.columns:
        if c not in ("rating",) + NUM and not c.startswith("_"): df[c] = df[c].fillna("")
    for c in NUM: df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0).astype(int)
    df["rating"] = pd.to_numeric(df["rating"], errors="coerce")
    df = df.drop(columns=[c for c in df.columns if c.startswith("_")])
    tmp = OUT + ".tmp"; df.to_csv(tmp, index=False, encoding="utf-8-sig"); os.replace(tmp, OUT)
    st = dict(merged_at=dt.datetime.now().isoformat(timespec="seconds"), files=len(fs), rows=len(df), by_platform=df.groupby("platform").size().to_dict(),
              failed_files=failed, skipped_non_review_rows=skipped_rows)
    json.dump(st, open(STATUS, "w"), ensure_ascii=False, indent=1)
    print("ext_items:", len(df), st["by_platform"])
    if failed:
        print("WARN 以下文件未能合并（本期这些来源按“未采到”处理）：", json.dumps(failed, ensure_ascii=False), file=sys.stderr)
        if strict: sys.exit(2)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--strict", action="store_true"); main(ap.parse_args().strict)
