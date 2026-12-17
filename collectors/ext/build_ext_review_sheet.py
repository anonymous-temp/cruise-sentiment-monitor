#!/usr/bin/env python3
"""新增平台（途牛/同程/去哪儿/TikHub）只读确认表 —— 给眼控审核同事用。
与飞猪审核表同一规范：16 号字、每行一项、最右黄色下拉「确认无误 / 有疑问」，不需要打开任何网页、不需要登录或验证。
为减少工作量：产品只列 世纪+名单竞品；评价只列 需人工把关的（中差评、含风险词、我方品牌），好评自动通过不进表；每张表最多 60 行。
用法: python3 collectors/ext/build_ext_review_sheet.py [--date YYYYMMDD]
"""
import os, re, csv, argparse, datetime as dt
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ap = argparse.ArgumentParser(); ap.add_argument("--date", default=dt.date.today().strftime("%Y%m%d")); a = ap.parse_args()
D = os.path.join(ROOT, "collectors", "ext", "data", a.date)
OUT = os.path.join(D, f"新增平台数据确认表_{a.date}.xlsx")
F = Font(name="Microsoft YaHei", size=16); FB = Font(name="Microsoft YaHei", size=16, bold=True, color="FFFFFF")
HF = PatternFill("solid", fgColor="1F4E79"); ALT = PatternFill("solid", fgColor="F2F2F2"); NEG = PatternFill("solid", fgColor="FCE4D6"); YEL = PatternFill("solid", fgColor="FFF200")
TH = Border(*(Side(style="thin", color="BFBFBF"),) * 4); WR = Alignment(wrap_text=True, vertical="center")
RISK = re.compile(r"投诉|退款|骗|坑|欺诈|受伤|事故|安全|食物中毒|拉肚子|维权|报警|曝光|虚假|强制消费|购物点|隐性|不退|霸王")
def rd(n):
    p = os.path.join(D, n)
    return list(csv.DictReader(open(p, encoding="utf-8-sig"))) if os.path.exists(p) and os.path.getsize(p) else []
def sheet(wb, title, head, rows, widths, neg_col=None):
    ws = wb.create_sheet(title); ws.append(head + ["审核结果"])
    for c in ws[1]: c.font = FB; c.fill = HF; c.alignment = WR; c.border = TH
    dv = DataValidation(type="list", formula1='"确认无误,有疑问"', allow_blank=True); ws.add_data_validation(dv)
    for i, r in enumerate(rows, 2):
        ws.append(r + [None]); fill = NEG if (neg_col is not None and r[neg_col] in ("负面", "中差评", "一般", "不满意", "含风险词")) else (ALT if i % 2 else None)
        for c in ws[i]:
            c.font = F; c.alignment = WR; c.border = TH
            if fill: c.fill = fill
        last = ws.cell(i, len(head) + 1); last.fill = YEL; dv.add(last.coordinate); ws.row_dimensions[i].height = 90
    for j, w in enumerate(widths + [16], 1): ws.column_dimensions[chr(64 + j)].width = w
    ws.freeze_panes = "A2"; ws.sheet_view.zoomScale = 110
    return len(rows)
wb = Workbook(); info = wb.active; info.title = "说明"
P = [r for r in rd("tuniu_products.csv") + rd("tongcheng_products.csv") + rd("qunar_products.csv") if r.get("brand")]
P.sort(key=lambda r: (r["brand"] != "世纪", r["platform"], r["brand"]))
prow = []
for k, r in enumerate(P[:60], 1):
    sales = r.get("sold_90d") and f"近90天{r['sold_90d']}/累计{r.get('sold_total')}" or (r.get("review_count") and f"{r['review_count']}条点评") or "—"
    prow.append([k, r["platform"], r["brand"], (r.get("title") or "")[:60], r.get("ship") or r.get("ships") or "—", r.get("price_from") or "—", sales,
                 r.get("satisfaction_pct") and r["satisfaction_pct"] + "%" or r.get("score") or r.get("vendor_score") or "—"])
R = rd("tuniu_reviews.csv") + rd("tongcheng_reviews.csv")
_seen = set(); _R = []   # 途牛点评按品牌系列汇总展示，同一条会出现在几十个产品下：按（平台+日期+正文）去重后再进表
for r in R:
    k = (r["platform"], r.get("date"), re.sub(r"\s+", "", r.get("text") or "")[:100])
    if k in _seen: continue
    _seen.add(k); _R.append(r)
R = _R
def need(r):
    rt = float(r.get("rating_5") or 5)
    return (r.get("date") or "") >= "2025-01-01" and (rt <= 3 or RISK.search(r.get("text") or ""))
Rn = [r for r in R if need(r)]
Rn.sort(key=lambda r: (r["brand"] != "世纪", r.get("date") or ""), reverse=False)
# 世纪优先，同一品牌内按日期从新到旧，减轻眼控核对工作量
Rn.sort(key=lambda r: (r["brand"] != "世纪", 0 - int((r.get("date") or "0000-00-00").replace("-","") or 0)))
rrow = []
for k, r in enumerate(Rn[:60], 1):
    rt = float(r.get("rating_5") or 5); tag = "负面" if rt <= 2 else ("一般" if rt <= 3 else "含风险词")
    rrow.append([k, r["platform"], r["brand"], r.get("date"), (r.get("text") or "")[:160], tag])
np_ = sheet(wb, "产品核对", ["序号", "平台", "品牌", "产品", "船", "起价(元)", "销量/点评", "评分"], prow, [8, 10, 10, 50, 16, 12, 22, 10])
nr = sheet(wb, "评价核对", ["序号", "平台", "品牌", "日期", "评价摘录", "系统判断"], rrow, [8, 10, 10, 14, 70, 14], neg_col=5)
# 马蜂窝公开问答：只列提到世纪/名单竞品或含风险词的，世纪优先、热度高优先
import sys as _s; _s.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from ota_ext_collect import brand_of as _bo
except Exception:
    _bo = lambda t: ""
M = rd("mafengwo_wenda.csv"); mrow = []
for r in M: r["_b"] = _bo((r.get("title") or "") + (r.get("answer") or "")); r["_risk"] = bool(RISK.search(r.get("answer") or ""))
M = [r for r in M if r["_b"] or r["_risk"]]
M.sort(key=lambda r: (r["_b"] != "世纪", -int(r.get("views") or 0)))
for k, r in enumerate(M[:60], 1):
    mrow.append([k, r["_b"] or "—", (r.get("title") or "")[:60], re.sub(r"https?://\S+|www\.\S+", "", r.get("answer") or "")[:140], "含风险词" if r["_risk"] else "提及品牌"])
nm = sheet(wb, "马蜂窝问答核对", ["序号", "品牌", "问题", "精选回答摘录", "系统判断"], mrow, [8, 10, 40, 70, 14], neg_col=4) if mrow else 0
for t in [f"新增平台数据确认表（{a.date}）", "数据已由系统自动采集、分类、分级完成，您只需确认。",
          "请在「产品核对」「评价核对」「马蜂窝问答核对」各表最右边的黄色格子里，每行选一项：确认无误 / 有疑问。",
          f"本周共 {np_} 行产品、{nr} 行评价、{nm} 行马蜂窝问答（好评已自动通过，不需要看）。",
          "不需要打开任何网页，也不需要做任何验证。", "空着不选的行，系统按「确认无误」处理。"]:
    info.append([t])
for row in info.iter_rows():
    for c in row: c.font = Font(name="Microsoft YaHei", size=22 if c.row > 1 else 26, bold=c.row == 1); c.alignment = WR
info.column_dimensions["A"].width = 110
wb.save(OUT); print(OUT, "products", np_, "reviews", nr, "of", len(R))
