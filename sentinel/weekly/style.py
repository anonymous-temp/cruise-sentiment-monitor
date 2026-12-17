"""周报 Word 版式：沿用 2026-10 定稿周报的版式（藏青标题、金色分隔线、酒红小标题、沙色说明框、斑马纹表格、页眉页脚）。
由早期周报生成脚本的样式函数改写为不带全局状态的类，供 sentinel/weekly/build.py 使用。"""
from __future__ import annotations

import re

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Mm, Pt, RGBColor

NAVY, BURG, GOLD, INK, MUTED, LINE = "1B365D", "7A1E2C", "C4A35A", "2B2B2B", "5C5854", "C5C1B8"
SAND, ROWALT, WHITE, HL = "F4F1EC", "F7F4EF", "FFFFFF", "F3E6E8"
SERIF, SANS = "Noto Serif CJK SC", "Noto Sans CJK SC"


def rgb(h):
    return RGBColor.from_string(h)


def font(run, east=SERIF, ascii_font="Times New Roman", size=11, bold=False, italic=False, color=None):
    run.bold, run.italic = bold, italic
    run.font.size = Pt(size)
    run.font.name = ascii_font
    if color:
        run.font.color.rgb = rgb(color)
    rf = run._element.get_or_add_rPr().get_or_add_rFonts()
    for k in ("w:ascii", "w:hAnsi", "w:cs"):
        rf.set(qn(k), ascii_font)
    rf.set(qn("w:eastAsia"), east)


def text(p, s, **kw):
    r = p.add_run(s)
    font(r, **kw)
    return r


LINK = re.compile(r"⟦([A-Za-z][A-Za-z0-9_]{0,39})\|([^⟧]+)⟧")


def link(anchor: str, label: str) -> str:
    """正文里的内部跳转标记：⟦书签|显示文字⟧，写入 Word 时变成可点击的内部链接。"""
    return f"⟦{anchor}|{label}⟧"


def plain(s: str) -> str:
    """去掉跳转标记，只留显示文字（企业微信、纯文本用）。"""
    return LINK.sub(lambda m: m.group(2), str(s))


def rich(p, s, **kw):
    """写入一段可能带跳转标记的文字：普通文字照常，⟦书签|文字⟧ 写成指向书签的内部超链接（蓝色下划线）。"""
    s, pos = str(s), 0
    for m in LINK.finditer(s):
        if m.start() > pos:
            text(p, s[pos:m.start()], **kw)
        h = OxmlElement("w:hyperlink")
        h.set(qn("w:anchor"), m.group(1))
        h.set(qn("w:history"), "1")
        r = p.add_run(m.group(2))
        font(r, **dict(kw, color="1F5FA8"))
        r.font.underline = True
        h.append(r._r)
        p._p.append(h)
        pos = m.end()
    if pos < len(s) or not s:
        text(p, s[pos:], **kw)


_BM = [0]


def bookmark(p, name: str):
    """在段落开头加书签（Word 内部链接的目标）。"""
    _BM[0] += 1
    a, b = OxmlElement("w:bookmarkStart"), OxmlElement("w:bookmarkEnd")
    a.set(qn("w:id"), str(_BM[0])); a.set(qn("w:name"), name)
    b.set(qn("w:id"), str(_BM[0]))
    p._p.insert(1 if p._p.pPr is not None else 0, a)
    p._p.append(b)


def _tcpr(cell):
    return cell._tc.get_or_add_tcPr()


def shade(cell, h):
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), h)
    shd.set(qn("w:val"), "clear")
    _tcpr(cell).append(shd)


def border(cell, color=LINE, sz="4"):
    b = OxmlElement("w:tcBorders")
    for e in ("top", "left", "bottom", "right"):
        el = OxmlElement(f"w:{e}")
        for k, v in (("w:val", "single"), ("w:sz", sz), ("w:space", "0"), ("w:color", color)):
            el.set(qn(k), v)
        b.append(el)
    _tcpr(cell).append(b)


def margins(cell, top=28, bottom=28, left=50, right=50):
    m = OxmlElement("w:tcMar")
    for k, v in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        n = OxmlElement(f"w:{k}")
        n.set(qn("w:w"), str(v))
        n.set(qn("w:type"), "dxa")
        m.append(n)
    _tcpr(cell).append(m)


def no_split(row):
    row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))


def widths(table, cms):
    table.autofit = False
    tw = [int(Cm(w).twips) for w in cms]
    pr = table._tbl.tblPr
    for ch in list(pr):
        if ch.tag == qn("w:tblW"):
            pr.remove(ch)
    w = OxmlElement("w:tblW")
    w.set(qn("w:w"), str(sum(tw)))
    w.set(qn("w:type"), "dxa")
    pr.append(w)
    lay = OxmlElement("w:tblLayout")
    lay.set(qn("w:type"), "fixed")
    pr.append(lay)
    for i, g in enumerate(list(table._tbl.tblGrid)):
        if i < len(tw):
            g.set(qn("w:w"), str(tw[i]))
    for row in table.rows:
        for i, cell in enumerate(row.cells):
            if i < len(tw):
                pr_ = _tcpr(cell)
                for ch in list(pr_):
                    if ch.tag == qn("w:tcW"):
                        pr_.remove(ch)
                x = OxmlElement("w:tcW")
                x.set(qn("w:w"), str(tw[i]))
                x.set(qn("w:type"), "dxa")
                pr_.append(x)


def bottom_rule(p, color=GOLD, sz="12"):
    pbdr = OxmlElement("w:pBdr")
    b = OxmlElement("w:bottom")
    for k, v in (("w:val", "single"), ("w:sz", sz), ("w:space", "4"), ("w:color", color)):
        b.set(qn(k), v)
    pbdr.append(b)
    p._p.get_or_add_pPr().append(pbdr)


class Doc:
    W = 17.0   # 版心宽度（厘米）

    def __init__(self, header_title: str, period: str, org: str = "冠达世纪游轮  品牌部"):
        self.d = d = Document()
        st = d.styles["Normal"]
        st.font.name, st.font.size = "Times New Roman", Pt(11)
        st.font.color.rgb = rgb(INK)
        rf = st.element.get_or_add_rPr().get_or_add_rFonts()
        rf.set(qn("w:eastAsia"), SERIF)
        st.paragraph_format.line_spacing, st.paragraph_format.space_after = 1.22, Pt(6)
        s = d.sections[0]
        s.page_width, s.page_height = Mm(210), Mm(297)
        s.left_margin = s.right_margin = Cm(2.0)
        s.top_margin = s.bottom_margin = Cm(1.8)
        s.header_distance = s.footer_distance = Cm(1.0)
        hp = s.header.paragraphs[0]
        text(hp, "内部资料", east=SANS, ascii_font=SANS, size=8, bold=True, color=BURG)
        text(hp, f"    {header_title}    ", east=SANS, ascii_font=SANS, size=8, color=NAVY)
        text(hp, period, east=SANS, ascii_font=SANS, size=8, color=MUTED)
        bottom_rule(hp, NAVY, "10")
        fp = s.footer.paragraphs[0]
        text(fp, f"{org}    不得对外转发    第 ", east=SANS, ascii_font=SANS, size=8, color=MUTED)
        for kind, val in (("begin", None), (None, " PAGE "), ("end", None)):
            r = fp.add_run()
            font(r, east=SANS, ascii_font=SANS, size=8, color=MUTED)
            if kind:
                f = OxmlElement("w:fldChar")
                f.set(qn("w:fldCharType"), kind)
                r._r.append(f)
            else:
                it = OxmlElement("w:instrText")
                it.set(qn("xml:space"), "preserve")
                it.text = val
                r._r.append(it)
        text(fp, " 页", east=SANS, ascii_font=SANS, size=8, color=MUTED)

    # ------------------------------------------------------------ 段落
    def title(self, org_line: str, title: str):
        k = self.d.add_paragraph()
        k.paragraph_format.space_after = Pt(2)
        text(k, org_line + "    ", east=SANS, ascii_font=SANS, size=9, bold=True, color=BURG)
        text(k, "内部资料，不得对外转发", east=SANS, ascii_font=SANS, size=9, color=MUTED)
        t = self.d.add_paragraph()
        t.paragraph_format.space_after, t.paragraph_format.line_spacing = Pt(4), 1.1
        text(t, title, size=20, bold=True, color=NAVY)
        bottom_rule(t, GOLD, "22")

    def meta(self, rows):
        """四列信息表：[(标签, 值, 标签, 值), ...]"""
        t = self.d.add_table(rows=len(rows), cols=4)
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        widths(t, [3.0, 5.5, 3.0, 5.5])
        for i, (a, b, c, d) in enumerate(rows):
            for j, (v, lab) in enumerate(((a, 1), (b, 0), (c, 1), (d, 0))):
                self.cell(t.rows[i].cells[j], v, bold=bool(lab), size=8, color=WHITE if lab else INK, fill=NAVY if lab else SAND, center=bool(lab))
            no_split(t.rows[i])
        self.spacer(6)

    def h1(self, s, anchor=""):
        p = self.d.add_paragraph()
        text(p, s, east=SANS, ascii_font=SANS, size=16, bold=True, color=NAVY)
        if anchor:
            bookmark(p, anchor)
        p.paragraph_format.space_before, p.paragraph_format.space_after, p.paragraph_format.keep_with_next = Pt(8), Pt(6), True
        bottom_rule(p, GOLD, "14")

    def h2(self, s, anchor=""):
        p = self.d.add_paragraph()
        text(p, s, east=SANS, ascii_font=SANS, size=12.5, bold=True, color=BURG)
        if anchor:
            bookmark(p, anchor)
        p.paragraph_format.space_before, p.paragraph_format.space_after, p.paragraph_format.keep_with_next = Pt(8), Pt(4), True

    def h3(self, s, anchor=""):
        p = self.d.add_paragraph()
        text(p, s, east=SANS, ascii_font=SANS, size=10.5, bold=True, color=NAVY)
        if anchor:
            bookmark(p, anchor)
        p.paragraph_format.space_before, p.paragraph_format.space_after, p.paragraph_format.keep_with_next = Pt(4), Pt(2), True

    def para(self, s, size=11, first_line=0.74, color=INK, bold_lead=""):
        p = self.d.add_paragraph()
        if bold_lead:
            text(p, bold_lead, east=SANS, ascii_font=SANS, size=size - 0.5, bold=True, color=NAVY)
        rich(p, s, size=size, color=color)
        p.paragraph_format.space_after, p.paragraph_format.line_spacing = Pt(8), 1.25
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        if first_line and not bold_lead:
            p.paragraph_format.first_line_indent = Cm(first_line)
        return p

    def caption(self, s):
        p = self.d.add_paragraph()
        text(p, s, east=SANS, ascii_font=SANS, size=8.5, italic=True, color=MUTED)
        p.paragraph_format.space_before, p.paragraph_format.space_after = Pt(2), Pt(10)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER

    def tcap(self, s):
        """正文表格题注，自动连续编号（评审：章节跳过时表号不连续）。"""
        self._t = getattr(self, "_t", 0) + 1
        self.caption(f"表{self._t}  {s}")

    def fcap(self, s):
        self._f = getattr(self, "_f", 0) + 1
        self.caption(f"图{self._f}  {s}")

    def bullet(self, s, lead=""):
        p = self.d.add_paragraph()
        text(p, "•  ", east=SANS, ascii_font=SANS, size=11, color=BURG, bold=True)
        if lead:
            text(p, lead, east=SANS, ascii_font=SANS, size=10.5, bold=True, color=NAVY)
        rich(p, s, size=11)
        pf = p.paragraph_format
        pf.left_indent, pf.first_line_indent, pf.space_after, pf.line_spacing = Cm(0.4), Cm(-0.3), Pt(4), 1.22
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY

    def quote(self, label, s):
        p = self.d.add_paragraph()
        text(p, label, east=SANS, ascii_font=SANS, size=10, bold=True, color=BURG)
        rich(p, s, size=10)
        pf = p.paragraph_format
        pf.left_indent, pf.space_after, pf.line_spacing = Cm(0.4), Pt(3), 1.22
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY

    def note(self, label, s, color=NAVY, fill=SAND):
        t = self.d.add_table(rows=1, cols=1)
        widths(t, [self.W])
        c = t.cell(0, 0)
        c.text = ""
        p = c.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p.paragraph_format.line_spacing = 1.25
        text(p, label, east=SANS, ascii_font=SANS, size=10, bold=True, color=color)
        rich(p, s, size=10)
        shade(c, fill)
        border(c, color, "8")
        margins(c, 80, 80, 120, 120)
        no_split(t.rows[0])
        self.spacer(2)

    def spacer(self, pt=4):
        s = self.d.add_paragraph()
        s.paragraph_format.space_after, s.paragraph_format.space_before = Pt(pt), Pt(0)

    # ------------------------------------------------------------ 表格与图
    def cell(self, cell, v, *, header=False, bold=False, center=False, size=9, color=INK, fill=None, anchor=""):
        cell.text = ""
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER if (center or header) else WD_ALIGN_PARAGRAPH.LEFT
        p.paragraph_format.space_before = p.paragraph_format.space_after = Pt(1)
        p.paragraph_format.line_spacing = 1.1
        rich(p, "" if v is None else str(v), east=SANS, ascii_font=SANS, size=size, bold=header or bold, color=WHITE if header else color)
        if anchor:
            bookmark(p, anchor)
        if header:
            shade(cell, NAVY)
        elif fill:
            shade(cell, fill)
        border(cell)
        margins(cell)
        va = OxmlElement("w:vAlign")
        va.set(qn("w:val"), "center")
        _tcpr(cell).append(va)

    def table(self, headers, rows, cms, highlight="世纪", size=8.5, center_from=1, anchors=None, left=()):
        """anchors：与 rows 等长的书签名列表（空串＝不加），加在该行第一格，供正文跳转到这一行。"""
        t = self.d.add_table(rows=1 + len(rows), cols=len(headers))
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        widths(t, cms)
        for j, h in enumerate(headers):
            self.cell(t.rows[0].cells[j], h, header=True, size=8.5)
        no_split(t.rows[0])
        t.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))     # 跨页时续页重复表头
        for i, row in enumerate(rows):
            hl = bool(highlight) and row and str(row[0]).startswith(highlight)
            fill = HL if hl else (ROWALT if i % 2 else None)
            for j, v in enumerate(row):
                self.cell(t.rows[i + 1].cells[j], v, center=j >= center_from and j not in left, size=size, bold=hl, color=BURG if hl else INK, fill=fill,
                          anchor=(anchors[i] if anchors and j == 0 and i < len(anchors) else ""))
            no_split(t.rows[i + 1])
        for row in (t.rows[0], t.rows[-1]):             # 表头不与首行分离；末行与表注不分离
            for c in row.cells:
                for p in c.paragraphs:
                    p.paragraph_format.keep_with_next = True
        if len(t.rows) <= 8:                              # 短表整体不跨页（Gemini 复审：最后一行孤行掉到下一页）
            for row in t.rows:
                for c in row.cells:
                    for p in c.paragraphs:
                        p.paragraph_format.keep_with_next = True
        return t

    def image(self, path, cm=16.2):
        p = self.d.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before, p.paragraph_format.space_after = Pt(4), Pt(2)
        p.add_run().add_picture(str(path), width=Cm(cm))

    def save(self, path):
        self.d.save(path)
        return path
