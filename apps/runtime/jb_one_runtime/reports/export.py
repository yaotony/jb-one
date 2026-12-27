"""報表匯出：同一份 `ReportResult` 轉成 Excel（openpyxl）或 PDF（reportlab），純 Python。

- **Excel**：一個工作表「報表」：前幾列是報表名稱、條件（日期區間、部門）、產生時間與截斷提示，
  空一列後是表頭與資料。數字是數值格（decimal 以 `Decimal` 寫入、不轉浮點數），date／datetime
  是日期格（datetime 換成 Asia/Taipei 時間），其他一律是**文字格**（`data_type = "s"`，`=` 開頭的值
  也不會被當成公式）。
- **PDF**：A4（超過 6 欄改橫式），表頭每頁重複。中文字型預設用 PDF 內建的繁體中文 CID 字型
  `MSung-Light`（不內嵌，由閱讀器的系統字型顯示：Acrobat、Chrome、Preview 都能顯示；少數沒有
  CJK 字型的閱讀器會顯示方框）；設定 `RUNTIME_REPORT_PDF_FONT_PATH`（TrueType .ttf／.ttc）時內嵌
  該字型。只輸出表格，不畫圖表。
- 檔名：`<報表名稱>_<YYYYMMDD>.<副檔名>`（Asia/Taipei 的日期），`Content-Disposition` 同時給 ASCII
  的 `filename`（報表代碼）與 RFC 5987 的 `filename*`（中文名稱）。
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from jb_one_runtime.records.validation import APP_TIMEZONE
from jb_one_runtime.reports.query import Column, ReportResult

FORMATS: dict[str, tuple[str, str]] = {
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"),
    "pdf": ("application/pdf", "pdf"),
}
CID_FONT = "MSung-Light"
_UNSAFE_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_RANGE_LABELS = {
    "today": "今天",
    "this_week": "本週",
    "this_month": "本月",
    "this_year": "今年",
    "last_7_days": "最近 7 天",
    "last_30_days": "最近 30 天",
    "last_week": "上週",
    "last_month": "上個月",
    "last_year": "去年",
    "all": "不限日期",
}


@dataclass(frozen=True)
class ExportFile:
    content: bytes
    content_type: str
    filename: str
    ascii_filename: str

    @property
    def content_disposition(self) -> str:
        return (
            f'attachment; filename="{self.ascii_filename}"; '
            f"filename*=UTF-8''{quote(self.filename, safe='')}"
        )


def _local_stamp(moment: datetime) -> str:
    return moment.astimezone(APP_TIMEZONE).strftime("%Y%m%d")


def _filenames(result: ReportResult, extension: str) -> tuple[str, str]:
    stamp = _local_stamp(result.generated_at)
    name = _UNSAFE_FILENAME.sub("_", result.report.name).strip(" ._") or result.report.code
    return f"{name}_{stamp}.{extension}", f"{result.report.code}_{stamp}.{extension}"


def summary_lines(result: ReportResult) -> list[str]:
    """匯出檔開頭的說明（條件、產生時間、截斷提示）。"""
    params = result.parameters()
    lines: list[str] = []
    if params["date_field"]:
        start, end = params["from"], params["to"]
        span = f"{start or '不限'} ～ {end or '不限'}" if start or end else "不限日期"
        keyword = result.params.range
        if keyword:
            span = f"{_RANGE_LABELS.get(keyword, keyword)}（{span}）" if keyword != "all" else span
        field = next((c.label for c in result.columns if c.key == params["date_field"]), None)
        lines.append(f"日期區間：{span}" + (f"（依{field}）" if field else ""))
    department = params["department"]
    if department:
        lines.append(f"部門：{department['name'] or department['id']}（含下層部門）")
    generated = result.generated_at.astimezone(APP_TIMEZONE).strftime("%Y-%m-%d %H:%M")
    lines.append(f"產生時間：{generated}（Asia/Taipei）")
    if result.truncated:
        lines.append(f"注意：資料超過上限 {result.max_rows} 列，只輸出前 {result.max_rows} 列")
    return lines


# ---- Excel ----


def _number(value: Any) -> Decimal | int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _excel_value(column: Column, cell: dict[str, Any]) -> tuple[Any, str | None]:
    """（值, number_format）；文字一律回 str。"""
    value, label = cell.get("value"), cell.get("label")
    if label is not None:
        return str(label), None
    if value is None:
        return None, None
    if column.type in ("integer", "decimal"):
        number = _number(value)
        if number is not None:
            scale = column.scale or 0
            return number, ("#,##0" if column.type == "integer" else "#,##0." + "0" * scale)
    if column.type == "date" and isinstance(value, str):
        try:
            return date.fromisoformat(value), "yyyy-mm-dd"
        except ValueError:
            return value, None
    if column.type == "datetime" and isinstance(value, str):
        try:
            local = datetime.fromisoformat(value).astimezone(APP_TIMEZONE).replace(tzinfo=None)
        except ValueError:
            return value, None
        return local, "yyyy-mm-dd hh:mm"
    return str(value), None


def render_xlsx(result: ReportResult) -> bytes:
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("報表")
    title = WriteOnlyCell(sheet, value=result.report.name)
    title.font = Font(bold=True, size=14)
    title.data_type = "s"
    sheet.append([title])
    for line in summary_lines(result):
        cell = WriteOnlyCell(sheet, value=line)
        cell.data_type = "s"
        sheet.append([cell])
    sheet.append([])
    header: list[Any] = []
    for column in result.columns:
        cell = WriteOnlyCell(sheet, value=column.label)
        cell.font = Font(bold=True)
        cell.data_type = "s"
        header.append(cell)
    sheet.append(header)
    for row in result.rows:
        cells: list[Any] = []
        for column, raw in zip(result.columns, row, strict=True):
            value, number_format = _excel_value(column, raw)
            cell = WriteOnlyCell(sheet, value=value)
            if isinstance(value, str):
                cell.data_type = "s"  # 不讓 `=…` 變成公式
            if number_format:
                cell.number_format = number_format
            cells.append(cell)
        sheet.append(cells)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


# ---- PDF ----


def _font(path: str | None) -> str:
    if path and Path(path).is_file():
        name = f"report-{Path(path).stem}"
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, path))
        return name
    if CID_FONT not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(CID_FONT))
    return CID_FONT


def _text(column: Column, cell: dict[str, Any]) -> str:
    value, label = cell.get("value"), cell.get("label")
    if label is not None:
        return str(label)
    if value is None:
        return ""
    if column.type in ("integer", "decimal") and not isinstance(value, bool):
        number = _number(value)
        if number is not None:
            text = f"{number:,}"
            return text
    if column.type == "datetime" and isinstance(value, str):
        try:
            return datetime.fromisoformat(value).astimezone(APP_TIMEZONE).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return value
    return str(value)


def render_pdf(result: ReportResult, *, font_path: str | None = None) -> bytes:
    font = _font(font_path)
    base = ParagraphStyle("base", fontName=font, fontSize=9, leading=12)
    title_style = ParagraphStyle("title", parent=base, fontSize=16, leading=22, spaceAfter=4)
    note_style = ParagraphStyle("note", parent=base, textColor=colors.HexColor("#555555"))
    head_style = ParagraphStyle("head", parent=base, fontSize=9)
    numeric = {i for i, c in enumerate(result.columns) if c.type in ("integer", "decimal")}
    right = ParagraphStyle("right", parent=base, alignment=2)

    page = landscape(A4) if len(result.columns) > 6 else A4
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=page,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=result.report.name,
    )
    story: list[Any] = [Paragraph(escape(result.report.name), title_style)]
    if result.report.description:
        story.append(Paragraph(escape(result.report.description), note_style))
    for line in summary_lines(result):
        story.append(Paragraph(escape(line), note_style))
    story.append(Spacer(1, 4 * mm))
    data: list[list[Any]] = [[Paragraph(escape(c.label), head_style) for c in result.columns]]
    for row in result.rows:
        data.append(
            [
                Paragraph(escape(_text(column, cell)), right if i in numeric else base)
                for i, (column, cell) in enumerate(zip(result.columns, row, strict=True))
            ]
        )
    if not result.rows:
        story.append(Paragraph("沒有符合條件的資料", base))
    width = page[0] - 28 * mm
    widths = [width / len(result.columns)] * len(result.columns)
    table = LongTable(data, repeatRows=1, hAlign="LEFT", colWidths=widths)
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
    story.append(table)
    doc.build(story)
    return buffer.getvalue()


def render(result: ReportResult, export_format: str, *, font_path: str | None = None) -> ExportFile:
    content_type, extension = FORMATS[export_format]
    content = (
        render_xlsx(result) if export_format == "xlsx" else render_pdf(result, font_path=font_path)
    )
    filename, ascii_filename = _filenames(result, extension)
    return ExportFile(content, content_type, filename, ascii_filename)
