#!/usr/bin/env python3
"""按实际落盘数据生成 collectors/ext/data/20261127/STATUS.md（途牛补采与全链路跑完后自动执行）。"""
import os, csv, json, glob, collections, datetime as dt
R = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))); D = os.path.join(R, "collectors/ext/data/20261127")
def rd(p):
    return list(csv.DictReader(open(p, encoding="utf-8-sig"))) if os.path.exists(p) and os.path.getsize(p) else []
tp, tr = rd(f"{D}/tuniu_products.csv"), rd(f"{D}/tuniu_reviews.csv")
cp, cr = rd(f"{D}/tongcheng_products.csv"), rd(f"{D}/tongcheng_reviews.csv")
qp = rd(f"{D}/qunar_products.csv"); mw = rd(f"{D}/mafengwo_wenda.csv")
N = {os.path.basename(p)[:-4]: len(rd(p)) for p in glob.glob(f"{R}/sentinel/data/ext/*.csv")}
ext = len(rd(f"{R}/sentinel/data/ext_items.csv"))
tb = collections.Counter(r.get("brand") or "(未识别)" for r in tr)
done = {r.get("product_id") for r in tr}
from importlib import util
spec = util.spec_from_file_location("o", f"{R}/collectors/ext/ota_ext_collect.py"); o = util.module_from_spec(spec); spec.loader.exec_module(o)
empty_brand = [p for p in tp if not (p.get("brand") or "").strip()]
zero_rev = [p for p in tp if (p.get("brand") or "").strip() and int(float(p.get("review_count") or 0)) == 0]
cand = [p for p in tp if (p.get("brand") or "").strip() and int(float(p.get("review_count") or 0)) > 0]
left = [p for p in cand if p.get("product_id") not in done]
lb = collections.Counter(p.get("brand") for p in left)
st = json.load(open(f"{D}/status.json")) if os.path.exists(f"{D}/status.json") else {}
mfw = st.get("mafengwo", {}); mbr = collections.Counter(o.brand_of((r.get("title") or "") + (r.get("answer") or "")) or "(仅三峡游轮话题)" for r in mw)
sent = sorted(glob.glob(f"{R}/sentinel/reports/*_20261127.xlsx"))
def fmt(c): return "，".join(f"{k} {v}" for k, v in c.most_common())
L = [f"# 新增数据源接入状态（2026-11-27，更新于 {dt.datetime.now():%Y-%m-%d %H:%M} 东京时间）", "",
"采集原则：只走公开页面或已有授权服务；遇验证/防护页立即跳过该路径，不破解、不绕过、不登录任何个人账号、不请任何人做验证。残障同事只做确认表勾选。", "",
"## 平台状态与数量", "", "| 平台 | 状态 | 产品 | 评价/内容 | 说明 |", "|---|---|---|---|---|",
f"| 途牛 | {'已接入（名单品牌全部采完）' if not left else '已接入（补采未完成，见剩余）'} | {len(tp)} | {len(tr):,} 条评价，覆盖 {len(done)}/{len(cand)} 个有评价的已识别品牌产品；按品牌：{fmt(tb)} | 每个已识别品牌产品取不满意/一般（每类最多 5 页）+ 全部评价最新 1 页。剩余未采：{len(left)}（{fmt(lb) or '无'}）。列表中点评数为 0 的品牌产品 {len(zero_rev)} 个，无评价可采。品牌栏为空的 {len(empty_brand)} 个为长江观光号、皇家星光、新高湖，非名单品牌，未采。本轮另用 EXTRA_ALIASES 给 23 个原先空品牌的名单产品补打标签并完成评价采集（世纪 1 + 黄金 8 + 总统 10 + 星际雅典娜 4），不重采已有评价。 |",
f"| 同程 | 已接入 | {len(cp)} | {len(cr):,} 条评价 | 按船聚合，9 家品牌。 |",
f"| 去哪儿 | 产品+销量已接入；评价正文无公开来源 | {len(qp)} | 评价 0 | 游轮产品详情页本身没有评价栏目（页面只有供应商“满意度”和已售数）；跟团游详情页直接跳转验证页（已跳过）；UGC 频道无游轮内容、旧版 PC 详情已下线。 |",
f"| 马蜂窝 | 公开问答已接入 | — | {len(mw)} 个三峡/游轮相关问答（问题 + 精选回答摘要 + 浏览/回答/点赞数）；按品牌：{fmt(mbr)}；另有搜索引擎公开索引游记 1 篇 | m 站问答搜索与翻页为公开页，可读。问答详情页、游记详情页、目的地页、商城列表均返回防护页，按规定跳过；游记正文与评论只能走商务渠道。问答列表不显示发布日期，入库日期留空（不会被当作新增事件）。 |",
"| 美团 / 大众点评 | 按用户要求本轮不做 | — | — | 公开页跳转验证中心。 |",
"| 快手 | 采集器已写好，待密钥 | — | 0 | 走 TikHub；配置里仍无 `tikhub.token`，未发请求、无费用。 |",
"| 微信公众号 | 按用户要求暂缓 | — | — | 等用户自有 API 说明。 |",
"| 小红书、抖音、微博、B站、知乎、视频号、携程、飞猪 | 原有渠道 | 沿用 | 沿用 | 无变化。 |", "",
f"规范化入库（sentinel/data/ext/）：{json.dumps(N, ensure_ascii=False)}；合并后 `sentinel/data/ext_items.csv` 共 {ext:,} 条。", "",
"## 文件", "",
"- 原始表：`collectors/ext/data/20261127/`（途牛/同程/去哪儿 products/reviews，`mafengwo_wenda.csv`，`status.json`）",
"- 眼控确认表：`collectors/ext/data/20261127/新增平台数据确认表_20261127.xlsx`（16 号字、每行一项、黄格下拉「确认无误 / 有疑问」；产品核对、评价核对、马蜂窝问答核对三张表，各最多 60 行）",
"- 采集器：`collectors/ext/ota_ext_collect.py`、`collectors/ext/mafengwo_collect.py`、`collectors/ext/tikhub_collect.py`",
"- 哨兵产出：" + "、".join(f"`{os.path.relpath(p, R)}`" for p in sent) + "；看板 `sentinel/web/世纪游轮舆情监控看板_20261127.html`（已脱敏）",
"- 合规渠道清单：`monitor/vendors/合规数据渠道清单_20261127.xlsx`", "",
"## 周采自动化", "",
"`scripts/weekly_ext_sources.py`（已挂入 `scripts/weekly_finalize.py`）与 `sentinel/run.py --collect` 都会跑：途牛（每产品最新 2 页 + 中差评，调用上限 1500）、同程、去哪儿、马蜂窝公开问答、TikHub（有密钥时），然后合并并生成确认表。", "",
"## 还需要用户提供", "", "1. TikHub Token（快手 + 社媒备份）。", "2. 微信公众号自有 API 说明。", "3. 商务/法务渠道：马蜂窝游记正文与评论、美团/点评、去哪儿评价正文（见渠道清单）。"]
open(f"{D}/STATUS.md", "w").write("\n".join(L) + "\n"); print("\n".join(L))
