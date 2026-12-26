"""Markdown → PDF（純 Python：reportlab，不需要系統套件）。

只支援報告模板用到的語法：標題（# ～ ###）、段落、條列、引用、表格（pipe）、粗體、行內程式碼。
中文字型：預設用 PDF 內建的繁體中文 CID 字型 `MSung-Light`（不內嵌，由閱讀器的系統字型顯示，
Acrobat、Chrome、Preview 都能顯示）；要內嵌字型就設定 `OPS_REPORT_PDF_FONT_PATH`（TrueType）。
"""

from __future__ import annotations

import io
import re
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from reportlab.platypus.flowables import Flowable

CID_FONT = "MSung-Light"
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_CODE = re.compile(r"`([^`]+)`")


def _font(path: str | None) -> str:
    if path and Path(path).is_file():
        name = f"report-{Path(path).stem}"
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, path))
        return name
    if CID_FONT not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(CID_FONT))
    return CID_FONT


def _inline(text: str) -> str:
    html = escape(text)
    html = _CODE.sub(r"<font backColor='#eeeeee'>\1</font>", html)
    return _BOLD.sub(r"<u>\1</u>", html)  # CID 字型沒有粗體，用底線強調


def _styles(font: str) -> dict[str, ParagraphStyle]:
    base = ParagraphStyle("base", fontName=font, fontSize=10, leading=15)
    return {
        "p": base,
        "h1": ParagraphStyle("h1", parent=base, fontSize=20, leading=26, spaceAfter=6),
        "h2": ParagraphStyle(
            "h2", parent=base, fontSize=14, leading=20, spaceBefore=12, spaceAfter=4
        ),
        "h3": ParagraphStyle("h3", parent=base, fontSize=11.5, leading=17, spaceBefore=6),
        "li": ParagraphStyle("li", parent=base, leftIndent=12, bulletIndent=2),
        "quote": ParagraphStyle(
            "quote", parent=base, textColor=colors.HexColor("#555555"), fontSize=9
        ),
        "cell": ParagraphStyle("cell", parent=base, fontSize=9, leading=13),
    }


def _table(rows: list[list[str]], styles: dict[str, ParagraphStyle], font: str) -> Flowable:
    data = [[Paragraph(_inline(c), styles["cell"]) for c in row] for row in rows]
    table = Table(data, repeatRows=1, hAlign="LEFT")
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8edf3")),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#b8c0cc")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("FONTNAME", (0, 0), (-1, -1), font),
            ]
        )
    )
    return table


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def markdown_to_pdf(markdown: str, *, title: str, font_path: str | None = None) -> bytes:
    font = _font(font_path)
    styles = _styles(font)
    flow: list[Flowable] = []
    lines = markdown.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        stripped = line.strip()
        if not stripped:
            i += 1
        elif stripped.startswith("|"):
            block = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i])
                i += 1
            rows = [_cells(r) for r in block if not set(r.replace("|", "").strip()) <= set("-: ")]
            flow += [_table(rows, styles, font), Spacer(1, 4)]
        elif stripped.startswith("#"):
            level = min(len(stripped) - len(stripped.lstrip("#")), 3)
            flow.append(Paragraph(_inline(stripped.lstrip("#").strip()), styles[f"h{level}"]))
            i += 1
        elif stripped.startswith(("- ", "* ")):
            flow.append(Paragraph(_inline(stripped[2:]), styles["li"], bulletText="•"))
            i += 1
        elif stripped.startswith(">"):
            flow.append(Paragraph(_inline(stripped.lstrip("> ")), styles["quote"]))
            i += 1
        else:
            flow.append(Paragraph(_inline(stripped), styles["p"]))
            i += 1
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=title,
        author="AI Enterprise Builder",
    )

    def footer(canvas: object, document: object) -> None:
        canvas.saveState()  # type: ignore[attr-defined]
        canvas.setFont(font, 8)  # type: ignore[attr-defined]
        canvas.drawRightString(  # type: ignore[attr-defined]
            A4[0] - 18 * mm,
            10 * mm,
            f"{document.page}",  # type: ignore[attr-defined]
        )
        canvas.restoreState()  # type: ignore[attr-defined]

    doc.build(flow, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
