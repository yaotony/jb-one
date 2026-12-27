"""報表的純函式（P6-e #66）：日期區間關鍵字、參數解析、匯出檔（不需要資料庫）。"""

from __future__ import annotations

import io
import uuid
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import unquote

import pytest
from openpyxl import load_workbook
from pypdf import PdfReader

from jb_one_dsl import load_dsl, mvp_example
from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.errors import RuntimeAppError
from jb_one_runtime.reports.export import render, summary_lines
from jb_one_runtime.reports.params import ReportParams, parse_report_params, range_window
from jb_one_runtime.reports.query import Column, ReportResult

# 2026-12-28 是週一；Asia/Taipei 的 01:00 是 UTC 前一天 17:00
NOW = datetime(2026, 12, 27, 17, 0, tzinfo=UTC)


def _report(code: str) -> m.Report:
    return next(r for r in load_dsl(mvp_example()).reports if r.code == code)


@pytest.mark.parametrize(
    ("keyword", "start", "end"),
    [
        ("today", date(2026, 12, 28), date(2026, 12, 28)),
        ("this_week", date(2026, 12, 28), date(2027, 1, 3)),
        ("last_week", date(2026, 12, 21), date(2026, 12, 27)),
        ("this_month", date(2026, 12, 1), date(2026, 12, 31)),
        ("last_month", date(2026, 11, 1), date(2026, 11, 30)),
        ("this_year", date(2026, 1, 1), date(2026, 12, 31)),
        ("last_year", date(2025, 1, 1), date(2025, 12, 31)),
        ("last_7_days", date(2026, 12, 22), date(2026, 12, 28)),
        ("last_30_days", date(2026, 11, 29), date(2026, 12, 28)),
    ],
)
def test_range_window_uses_taipei_calendar(keyword: str, start: date, end: date) -> None:
    assert range_window(keyword, NOW) == (start, end)


def test_last_month_in_january_is_previous_december() -> None:
    assert range_window("last_month", datetime(2027, 1, 10, tzinfo=UTC)) == (
        date(2026, 12, 1),
        date(2026, 12, 31),
    )


def test_default_range_and_overrides() -> None:
    report = _report("requests_by_department")  # default_range: this_month

    default = parse_report_params([], report, NOW)
    assert (default.date_from, default.date_to, default.range) == (
        date(2026, 12, 1),
        date(2026, 12, 31),
        "this_month",
    )
    everything = parse_report_params([("range", "all")], report, NOW)
    assert (everything.date_from, everything.date_to, everything.range) == (None, None, "all")
    explicit = parse_report_params([("from", "2026-03-01")], report, NOW)
    assert (explicit.date_from, explicit.date_to, explicit.range) == (date(2026, 3, 1), None, None)
    department = uuid.uuid4()
    paged = parse_report_params(
        {"department_id": str(department), "page": "2", "page_size": "10"}, report, NOW
    )
    assert paged.department_id == department and paged.offset == 10


@pytest.mark.parametrize(
    ("items", "field"),
    [
        ([("range", "this_month"), ("to", "2026-01-01")], "range"),
        ([("range", "yesterday")], "range"),
        ([("from", "2026-1-1")], "from"),
        ([("from", "2026-02-30")], "from"),
        ([("from", "2026-02-02"), ("to", "2026-02-01")], "from"),
        ([("from", "2026-02-02"), ("from", "2026-02-03")], "from"),
        ([("department_id", "x")], "department_id"),
        ([("page", "0")], "page"),
        ([("page_size", "1001")], "page_size"),
    ],
)
def test_invalid_parameters(items: list[tuple[str, str]], field: str) -> None:
    with pytest.raises(RuntimeAppError) as info:
        parse_report_params(items, _report("requests_by_department"), NOW)
    assert info.value.status_code == 422
    assert field in {d["field"] for d in info.value.details}


def test_parameters_the_report_does_not_declare() -> None:
    report = m.Report(code="r", name="r", entity="work_request", columns=["title"])
    with pytest.raises(RuntimeAppError) as info:
        parse_report_params([("range", "today"), ("department_id", str(uuid.uuid4()))], report, NOW)
    assert {(d["field"], d["code"]) for d in info.value.details} == {
        ("range", "unknown_field"),
        ("department_id", "unknown_field"),
    }


def _result(rows: list[list[dict[str, Any]]], *, truncated: bool = False) -> ReportResult:
    report = _report("closed_requests")
    columns = [
        Column("title", "需求標題", "field", "string"),
        Column("category", "分類", "field", "enum"),
        Column("actual_hours", "實際工時", "field", "decimal", scale=1),
        Column("closed_at", "結案時間", "field", "datetime"),
    ]
    return ReportResult(
        report=report,
        entity_name="需求單",
        columns=columns,
        rows=rows,
        params=ReportParams(
            date_from=date(2026, 11, 1),
            date_to=date(2026, 11, 30),
            range="last_month",
            department_id=uuid.uuid4(),
        ),
        department_name="資訊部",
        total=len(rows),
        truncated=truncated,
        max_rows=1000,
        generated_at=NOW,
    )


ROWS: list[list[dict[str, Any]]] = [
    [
        {"value": "=cmd|' /C calc'!A0", "label": None},
        {"value": "report", "label": "報表"},
        {"value": "12.5", "label": None},
        {"value": "2026-11-30T16:30:00+00:00", "label": None},
    ],
    [
        {"value": "第二張", "label": None},
        {"value": None, "label": None},
        {"value": None, "label": None},
        {"value": None, "label": None},
    ],
]


def test_xlsx_types_and_formula_injection() -> None:
    exported = render(_result(ROWS, truncated=True), "xlsx")

    assert exported.content_type.endswith("spreadsheetml.sheet")
    assert exported.ascii_filename == "closed_requests_20261228.xlsx"
    assert exported.filename == "結案明細_20261228.xlsx"
    assert unquote(exported.content_disposition.split("UTF-8''")[1]) == "結案明細_20261228.xlsx"
    sheet = load_workbook(io.BytesIO(exported.content)).active
    assert sheet is not None
    values = [[cell.value for cell in row] for row in sheet.iter_rows()]
    header = values.index(["需求標題", "分類", "實際工時", "結案時間"])
    first = next(sheet.iter_rows(min_row=header + 2, max_row=header + 2))
    assert first[0].value == "=cmd|' /C calc'!A0" and first[0].data_type == "s"
    assert first[1].value == "報表"
    assert float(first[2].value) == 12.5 and first[2].number_format == "#,##0.0"  # type: ignore[arg-type]
    assert first[3].value == datetime(2026, 12, 1, 0, 30)  # Asia/Taipei
    lines = [str(row[0]) for row in values[:header]]
    assert "日期區間：上個月（2026-11-01 ～ 2026-11-30）（依結案時間）" in lines
    assert "部門：資訊部（含下層部門）" in lines
    assert any("只輸出前 1000 列" in line for line in lines)


def test_pdf_has_title_and_pages() -> None:
    many = [ROWS[1]] * 200
    exported = render(_result(many), "pdf")

    assert exported.content.startswith(b"%PDF-")
    reader = PdfReader(io.BytesIO(exported.content))
    assert len(reader.pages) >= 2  # 200 列會分頁，表頭每頁重複
    assert reader.metadata is not None and reader.metadata.title == "結案明細"
    assert exported.content_type == "application/pdf"


def test_summary_without_dates() -> None:
    result = _result([])
    result.params = ReportParams(range="all")
    result.department_name = None
    assert summary_lines(result)[0] == "日期區間：不限日期（依結案時間）"
