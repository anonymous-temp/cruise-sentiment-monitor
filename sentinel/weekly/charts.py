"""周报图表（matplotlib，配色与 2026-10 定稿一致：本周藏青/金，上周浅灰蓝，世纪酒红）。"""
from __future__ import annotations

import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

NAVY, BURG, GOLD, GREY, LIGHT, PALE, SOFT = "#1B365D", "#7A1E2C", "#C4A35A", "#5C5854", "#B9C3D1", "#E3D5AE", "#8DA0B8"
plt.rcParams["font.family"] = ["Noto Sans CJK SC", "Noto Sans CJK JP", "sans-serif"]
plt.rcParams["axes.unicode_minus"] = False
for _k in ("axes.spines.top", "axes.spines.right"):
    plt.rcParams[_k] = False


def _save(fig, out, name):
    p = os.path.join(out, name)
    fig.tight_layout()
    fig.savefig(p, dpi=170)
    plt.close(fig)
    return p


def score(out, a, b):
    fig, ax = plt.subplots(figsize=(8.6, 2.3))
    parts = [("口碑基础", "base", 0.4, NAVY), ("本周风险", "risk", 0.25, BURG), ("周度变化", "s_chg", 0.15, GOLD), ("相对位置", "rel", 0.2, "#3D6B6B")]
    for y, (S, lab) in enumerate(((a, "本周"), (b, "上周"))):
        if S["total"] is None:
            ax.barh(y, 100, color="#EFEDE8", height=.6)
            ax.text(50, y, "不出分：" + "；".join(S["reasons"])[:44], ha="center", va="center", fontsize=6.8, color=GREY)
            ax.text(-1, y, f"{lab}\n不出分", ha="right", va="center", fontsize=8, color=NAVY, fontweight="bold")
            continue
        left = 0
        for n, k, w, c in parts:
            v = S[k] * w
            ax.barh(y, v, left=left, color=c, height=.6)
            ax.text(left + v / 2, y, f"{n} {v:.1f}", ha="center", va="center", color="white", fontsize=6.8)
            left += v
        ax.barh(y, 100 - left, left=left, color="#E6E2DA", height=.6)
        ax.text(left + (100 - left) / 2, y, f"失分 {100 - left:.1f}", ha="center", va="center", fontsize=6.8, color=GREY)
        ax.text(-1, y, f"{lab}\n{S['total_i']}分", ha="right", va="center", fontsize=8, color=NAVY, fontweight="bold")
    ax.set_xlim(0, 100)
    ax.set_yticks([])
    ax.invert_yaxis()
    ax.tick_params(axis="x", labelsize=7)
    ax.set_title("综合评分构成（各项得分×权重后相加，满格100）", fontsize=9.5, color=NAVY, loc="left")
    fig.subplots_adjust(left=0.1)
    return _save(fig, out, "c1_score.png")


def platforms(out, rows):
    if not rows:
        return None
    lab = [r["平台"] for r in rows]
    x, wd = np.arange(len(lab)), .38
    fig, axs = plt.subplots(1, 2, figsize=(8.6, 3.1))
    axs[0].bar(x - wd / 2, [r["上周条目"] for r in rows], wd, color=LIGHT, label="上周")
    axs[0].bar(x + wd / 2, [r["本周条目"] for r in rows], wd, color=NAVY, label="本周")
    for i, r in enumerate(rows):
        if r["负面"]:
            axs[0].text(i + wd / 2, r["本周条目"] + 0.5, f"负{r['负面']}", ha="center", fontsize=6.5, color=BURG)
    axs[1].bar(x - wd / 2, [r["上周互动"] for r in rows], wd, color=PALE, label="上周")
    axs[1].bar(x + wd / 2, [r["本周互动"] for r in rows], wd, color=GOLD, label="本周")
    for ax, t in ((axs[0], "世纪分平台条目数（红字：本周负面条数）"), (axs[1], "世纪分平台互动量（交易平台为点评有用数）")):
        ax.set_xticks(x)
        ax.set_xticklabels(lab, fontsize=7)
        ax.legend(fontsize=7, frameon=False)
        ax.set_title(t, fontsize=8.5, color=NAVY, loc="left")
        ax.tick_params(axis="y", labelsize=7)
    return _save(fig, out, "c2_platform.png")


def brands(out, rows):
    v = [r for r in rows if r["年内点评"]]
    if not v:
        return None
    lab = [f"{r['品牌']}（{r['年内点评']}）" for r in v]
    y = np.arange(len(v))
    col = [BURG if r["key"] == "世纪" else SOFT for r in v]
    fig, axs = plt.subplots(1, 2, figsize=(8.6, 3.5))
    axs[0].barh(y, [r["年内均分"] or 0 for r in v], color=col, height=.55, label="年内平均分")
    wk = [(i, r["本周均分"]) for i, r in enumerate(v) if r["本周均分"] is not None and r["携程点评"] >= 3]
    if wk:
        axs[0].scatter([s for _, s in wk], [i for i, _ in wk], color=GOLD, zorder=3, s=18, label="本周平均分（≥3条）")
    for i, r in enumerate(v):
        axs[0].text((r["年内均分"] or 0) + .01, i, f"{r['年内均分']:.2f}", va="center", fontsize=6.5)
    axs[0].set_xlim(3.8, 5.08)
    axs[0].legend(fontsize=6.5, frameon=False, loc="lower right")
    axs[0].set_title("携程平均评分：年内（柱）与本周（点）", fontsize=9, color=NAVY, loc="left")
    axs[1].barh(y, [r["年内低分占比"] or 0 for r in v], color=col, height=.55)
    for i, r in enumerate(v):
        axs[1].text((r["年内低分占比"] or 0) + .2, i, f"{r['年内低分占比']:.1f}%", va="center", fontsize=6.5)
    axs[1].set_title("年内低分点评占比（评分低于3.5分）", fontsize=9, color=NAVY, loc="left")
    for ax in axs:
        ax.set_yticks(y)
        ax.set_yticklabels(lab, fontsize=7)
        ax.invert_yaxis()
        ax.tick_params(axis="x", labelsize=7)
    return _save(fig, out, "c3_brands.png")


def themes(out, rows):
    v = [r for r in rows if r["本周提及"]][:12]
    if not v:
        return None
    fig, ax = plt.subplots(figsize=(8.6, 3.4))
    y = np.arange(len(v))
    ax.barh(y, [r["本周提及"] for r in v], color=LIGHT, label="提及")
    ax.barh(y, [r["含不满"] for r in v], color=BURG, label="其中含不满")
    for i, r in enumerate(v):
        ax.text(r["本周提及"] + .3, i, f"{r['本周提及']}（不满{r['含不满']}）", va="center", fontsize=6.8)
    ax.set_yticks(y)
    ax.set_yticklabels([r["子话题"] for r in v], fontsize=7.5)
    ax.invert_yaxis()
    ax.legend(fontsize=7, frameon=False, loc="lower right")
    ax.tick_params(axis="x", labelsize=7)
    ax.set_title("世纪本周子话题：提及数与含不满数", fontsize=9.5, color=NAVY, loc="left")
    return _save(fig, out, "c4_themes.png")


def ships(out, rows):
    v = [r for r in rows if r["携程点评"] or r["上周点评"]]
    if not v:
        return None
    x = np.arange(len(v))
    fig, ax = plt.subplots(figsize=(8.6, 2.8))
    ax.bar(x - .2, [r["上周均分"] or 0 for r in v], .4, color=LIGHT, label="上周")
    ax.bar(x + .2, [r["本周均分"] or 0 for r in v], .4, color=NAVY, label="本周")
    for i, r in enumerate(v):
        if r["本周均分"]:
            ax.text(i + .2, r["本周均分"] + .02, f"{r['本周均分']:.2f}\n({r['携程点评']}条)", ha="center", fontsize=6, color=NAVY)
    ax.set_ylim(3.0, 5.3)
    ax.set_xticks(x)
    ax.set_xticklabels([r["船"] for r in v], fontsize=7)
    ax.legend(fontsize=7, frameon=False, ncol=2, loc="upper right")
    ax.tick_params(axis="y", labelsize=7)
    ax.set_title("世纪各船携程平均评分：本周 vs 上周（柱上为本周均分与点评条数）", fontsize=9.5, color=NAVY, loc="left")
    return _save(fig, out, "c5_ships.png")


def waterfall(out, a, b, deltas):
    """综合评分变动瀑布图：上周精确分 → 四个维度各自的增减 → 本周精确分（2026-12-17 Gemini 讨论稿）。"""
    if a["total"] is None or b["total"] is None:
        return None
    steps = [(n, d) for n, k, w, d in deltas if d is not None]
    labels = [f"上周\n{b['total_i']}分"] + [n for n, _ in steps] + [f"本周\n{a['total_i']}分"]
    fig, ax = plt.subplots(figsize=(8.6, 2.9))
    lo = min(b["total"], a["total"], *(b["total"] + sum(d for _, d in steps[:i + 1]) for i in range(len(steps)))) - 3
    ax.bar(0, b["total"] - lo, bottom=lo, color=LIGHT, width=.55)
    ax.text(0, b["total"] + .3, f"{b['total']:.1f}", ha="center", va="bottom", fontsize=8, color=NAVY)
    run = b["total"]
    for i, (n, d) in enumerate(steps, 1):
        col = "#3D7A4E" if d > 0.04 else BURG if d < -0.04 else "#C9C4BA"
        h = d if abs(d) >= 0.04 else 0.06
        ax.bar(i, h, bottom=run if d >= 0 else run + d, color=col, width=.55)
        ax.text(i, max(run, run + d) + .3, ("持平" if abs(d) < 0.05 else f"{d:+.1f}".replace("-", "−")), ha="center", va="bottom", fontsize=8,
                color=col if abs(d) >= 0.05 else GREY, fontweight="bold")
        ax.plot([i - .7, i + .3], [run, run], color="#B0AA9F", lw=.6, ls=":")
        run += d
    k = len(steps) + 1
    ax.bar(k, a["total"] - lo, bottom=lo, color=NAVY, width=.55)
    ax.text(k, a["total"] + .3, f"{a['total']:.1f}", ha="center", va="bottom", fontsize=8, color=NAVY, fontweight="bold")
    ax.set_xticks(range(k + 1))
    ax.set_xticklabels(labels, fontsize=8)
    ax.set_ylim(lo, max(b["total"], a["total"], run) + 3)
    ax.tick_params(axis="y", labelsize=7)
    ax.set_title("综合评分变动（各维度影响＝权重×该项得分之差，四项相加等于精确分之差）", fontsize=9.5, color=NAVY, loc="left")
    return _save(fig, out, "c1_waterfall.png")


def topics(out, series):
    """不满与待改进按话题 × 层级堆叠的横向条形图，条末标编号与船；三条及以上才画。"""
    if sum(sum(s["n"]) for s in series) < 3:
        return None
    s = list(reversed(series[:8]))
    y = np.arange(len(s))
    fig, ax = plt.subplots(figsize=(8.6, 0.45 * len(s) + 1.0))
    left = np.zeros(len(s))
    for k, (lab, col) in enumerate((("低分差评/社媒负面", BURG), ("中分不满", "#D08A3C"), ("高分待改进", "#C9C4BA"))):
        v = np.array([x["n"][k] for x in s], dtype=float)
        ax.barh(y, v, left=left, color=col, height=.55, label=lab)
        left += v
    for i, x in enumerate(s):
        ax.text(left[i] + .08, i, x["label"], va="center", fontsize=7.4, color=GREY)
    ax.set_yticks(y)
    ax.set_yticklabels([x["topic"] for x in s], fontsize=8.5)
    ax.set_xlim(0, max(left) * 1.9 + 1)
    ax.set_xticks(range(0, int(max(left)) + 1))           # 刻度只到最大条数（右侧留白给编号）
    ax.tick_params(axis="x", labelsize=7)
    ax.legend(fontsize=7, frameon=False, loc="lower right")
    ax.set_title("不满与待改进按话题（条数，按层级堆叠；条末为编号与船）", fontsize=9.5, color=NAVY, loc="left")
    return _save(fig, out, "c2_topics.png")
