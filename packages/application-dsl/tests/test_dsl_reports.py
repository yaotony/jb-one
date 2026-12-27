"""reports 段落（P6-e #66）：結構、引用檢查（欄位、實體、聚合欄位型別、圖表形狀）與相容性。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from jb_one_dsl import load_dsl, mvp_example, validate, validate_sections
from jb_one_dsl.v1_0 import models

Dsl = dict[str, Any]
Mutation = Callable[[Dsl], object]


def _report(dsl: Dsl, code: str = "requests_by_department") -> Dsl:
    found: Dsl = next(r for r in dsl["reports"] if r["code"] == code)
    return found


def _issues(mutate: Mutation) -> list[tuple[str, str]]:
    dsl = mvp_example()
    mutate(dsl)
    result = validate(dsl)
    assert not result.ok
    return [(issue.path, issue.code) for issue in result.issues]


def test_mvp_example_has_aggregate_trend_and_detail_reports() -> None:
    dsl = load_dsl(mvp_example())

    reports = {r.code: r for r in dsl.reports}
    assert set(reports) == {"requests_by_department", "monthly_trend", "closed_requests"}
    assert reports["requests_by_department"].is_aggregate
    assert not reports["closed_requests"].is_aggregate
    assert reports["monthly_trend"].group_by[0].period == "month"
    pages = [p for p in dsl.pages if isinstance(p, models.ReportPage)]
    assert {p.report for p in pages} == set(reports)
    widgets = [w for w in dsl.dashboards[0].widgets if isinstance(w, models.ReportWidget)]
    assert [w.report for w in widgets] == ["monthly_trend"]


def test_reports_section_is_optional_for_older_dsl() -> None:
    dsl = mvp_example()
    del dsl["reports"]
    dsl["pages"] = [p for p in dsl["pages"] if p["type"] != "report"]
    dsl["menu"] = [m for m in dsl["menu"] if m["name"] != "報表"]
    widgets = dsl["dashboards"][0]["widgets"]
    dsl["dashboards"][0]["widgets"] = [w for w in widgets if w["type"] != "report"]

    result = validate(dsl)

    assert result.ok, result.issues
    assert result.dsl is not None and result.dsl.reports == []
    # 省略的段落轉回 JSON 時也省略（舊版 DSL 的內容不變）
    assert "reports" not in result.dsl.to_json()


def test_validate_sections_accepts_reports() -> None:
    assert validate_sections({"reports": mvp_example()["reports"]}) == ()
    issues = validate_sections({"reports": [{"code": "x", "name": "x"}]})
    assert [(i.path, i.code) for i in issues] == [("$.reports[0].entity", "schema.required")]


def _set(path: list[Any], value: Any, code: str = "requests_by_department") -> Mutation:
    def mutate(dsl: Dsl) -> None:
        target: Any = _report(dsl, code)
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return mutate


def _drop(key: str, code: str = "requests_by_department") -> Mutation:
    return lambda dsl: _report(dsl, code).pop(key)


CASES: list[tuple[str, Mutation, str, str]] = [
    (
        "未知實體",
        _set(["entity"], "nope"),
        "$.reports[0].entity",
        "ref.unknown_entity",
    ),
    (
        "未知角色",
        _set(["roles"], ["nobody"]),
        "$.reports[0].roles[0]",
        "ref.unknown_role",
    ),
    (
        "條件引用未知欄位",
        _set(["condition"], {"field": "nope", "op": "eq", "value": 1}),
        "$.reports[0].condition.field",
        "ref.unknown_field",
    ),
    (
        "分組欄位不存在",
        _set(["group_by"], [{"field": "nope"}]),
        "$.reports[0].group_by[0].field",
        "ref.unknown_field",
    ),
    (
        "文字欄位不能分組",
        _set(["group_by"], [{"field": "title"}]),
        "$.reports[0].group_by[0].field",
        "ref.invalid_field_type",
    ),
    (
        "日期欄位分組沒有 period",
        _set(["group_by"], [{"field": "created_at"}]),
        "$.reports[0].group_by[0].period",
        "ref.invalid_value",
    ),
    (
        "非日期欄位不能有 period",
        _set(["group_by"], [{"field": "category", "period": "month"}]),
        "$.reports[0].group_by[0].period",
        "ref.invalid_value",
    ),
    (
        "分組欄位重複",
        _set(["group_by"], [{"field": "category"}, {"field": "category"}]),
        "$.reports[0].group_by[1].field",
        "ref.duplicate_code",
    ),
    (
        "sum 文字欄位",
        _set(["measures", 1, "field"], "title"),
        "$.reports[0].measures[1].field",
        "ref.invalid_field_type",
    ),
    (
        "avg 日期欄位",
        _set(["measures", 2, "field"], "expected_date"),
        "$.reports[0].measures[2].field",
        "ref.invalid_field_type",
    ),
    (
        "sum 沒有 field",
        lambda dsl: _report(dsl)["measures"][1].pop("field"),
        "$.reports[0].measures[1].field",
        "ref.invalid_value",
    ),
    (
        "count 帶 field",
        _set(["measures", 0, "field"], "estimated_hours"),
        "$.reports[0].measures[0].field",
        "ref.invalid_value",
    ),
    (
        "measure 代碼重複",
        _set(["measures", 1, "code"], "total"),
        "$.reports[0].measures[1].code",
        "ref.duplicate_code",
    ),
    (
        "measure 和分組欄位同名",
        _set(["measures", 0, "code"], "created_department_id"),
        "$.reports[0].measures[0].code",
        "ref.duplicate_code",
    ),
    (
        "排序引用未知 measure",
        _set(["sort", 0, "by"], "nope"),
        "$.reports[0].sort[0].by",
        "ref.unknown_measure",
    ),
    (
        "圖表引用未知 measure",
        _set(["chart", "measure"], "nope"),
        "$.reports[0].chart.measure",
        "ref.unknown_measure",
    ),
    (
        "圓餅圖要剛好一個分組",
        lambda dsl: _report(dsl).update(
            group_by=[{"field": "created_department_id"}, {"field": "category"}],
            chart={"type": "pie"},
        ),
        "$.reports[0].chart.type",
        "ref.invalid_report",
    ),
    (
        "數字卡不能有分組",
        _set(["chart"], {"type": "number"}),
        "$.reports[0].chart.type",
        "ref.invalid_report",
    ),
    (
        "date_field 必須是日期欄位",
        _set(["parameters", "date_field"], "title"),
        "$.reports[0].parameters.date_field",
        "ref.invalid_field_type",
    ),
    (
        "department_field 必須是部門欄位",
        _set(["parameters", "department_field"], "assignee"),
        "$.reports[0].parameters.department_field",
        "ref.invalid_field_type",
    ),
    (
        "default_range 需要 date_field",
        lambda dsl: _report(dsl)["parameters"].pop("date_field"),
        "$.reports[0].parameters.default_range",
        "ref.invalid_value",
    ),
    (
        "統計與明細不能並存",
        _set(["columns"], ["title"]),
        "$.reports[0].columns",
        "ref.invalid_report",
    ),
    (
        "明細欄位不存在",
        _set(["columns"], ["title", "nope"], "closed_requests"),
        "$.reports[2].columns[1]",
        "ref.unknown_field",
    ),
    (
        "明細報表不能有分組",
        _set(["group_by"], [{"field": "category"}], "closed_requests"),
        "$.reports[2].group_by",
        "ref.invalid_report",
    ),
    (
        "明細報表的排序欄位不存在",
        _set(["sort", 0, "by"], "nope", "closed_requests"),
        "$.reports[2].sort[0].by",
        "ref.unknown_field",
    ),
    (
        "明細報表不能畫長條圖",
        _set(["chart"], {"type": "bar"}, "closed_requests"),
        "$.reports[2].chart.type",
        "ref.invalid_report",
    ),
    (
        "明細報表的圖表不能指定 measure",
        _set(["chart"], {"type": "table", "measure": "total"}, "closed_requests"),
        "$.reports[2].chart.measure",
        "ref.invalid_report",
    ),
    (
        "報表代碼重複",
        _set(["code"], "requests_by_department", "monthly_trend"),
        "$.reports[1].code",
        "ref.duplicate_code",
    ),
    (
        "報表頁引用不存在的報表",
        lambda dsl: next(p for p in dsl["pages"] if p["type"] == "report").update(report="nope"),
        "$.pages[4].report",
        "ref.unknown_report",
    ),
    (
        "widget 引用不存在的報表",
        lambda dsl: dsl["dashboards"][0]["widgets"][3].update(report="nope"),
        "$.dashboards[0].widgets[3].report",
        "ref.unknown_report",
    ),
]


@pytest.mark.parametrize(("title", "mutate", "path", "code"), CASES, ids=[c[0] for c in CASES])
def test_report_reference_violations(title: str, mutate: Mutation, path: str, code: str) -> None:
    assert (path, code) in _issues(mutate), title


def test_report_without_measures_or_columns() -> None:
    def mutate(dsl: Dsl) -> None:
        report = _report(dsl, "closed_requests")
        report.pop("columns")
        report.pop("chart")
        report.pop("sort")

    assert ("$.reports[2]", "ref.invalid_report") in _issues(mutate)


@pytest.mark.parametrize(
    ("mutate", "path", "code"),
    [
        (_set(["chart", "type"], "radar"), "$.reports[0].chart.type", "schema.enum"),
        (
            _set(["measures", 0, "aggregate"], "median"),
            "$.reports[0].measures[0].aggregate",
            "schema.enum",
        ),
        (
            _set(["group_by", 0, "period"], "quarter"),
            "$.reports[0].group_by[0].period",
            "schema.enum",
        ),
        (_set(["max_rows"], 0), "$.reports[0].max_rows", "schema.minimum"),
        (_set(["max_rows"], 10001), "$.reports[0].max_rows", "schema.maximum"),
        (
            _set(["parameters", "default_range"], "next_month"),
            "$.reports[0].parameters.default_range",
            "schema.enum",
        ),
        (
            _set(["group_by"], [{"field": "a"}, {"field": "b"}, {"field": "c"}]),
            "$.reports[0].group_by",
            "schema.max_items",
        ),
        (
            _set(["condition"], "state = 'closed'"),
            "$.reports[0].condition",
            "schema.expression_not_allowed",
        ),
        (_set(["extra"], True), "$.reports[0].extra", "schema.additional_properties"),
        (_drop("entity"), "$.reports[0].entity", "schema.required"),
    ],
)
def test_report_structure_errors(mutate: Mutation, path: str, code: str) -> None:
    assert (path, code) in _issues(mutate)


def test_min_and_max_accept_dates_and_avg_accepts_numbers() -> None:
    dsl = mvp_example()
    _report(dsl)["measures"] += [
        {"code": "first", "label": "最早提出", "aggregate": "min", "field": "created_at"},
        {"code": "latest_due", "label": "最晚期望日", "aggregate": "max", "field": "expected_date"},
        {"code": "avg_progress", "label": "平均進度", "aggregate": "avg", "field": "progress"},
    ]

    result = validate(dsl)

    assert result.ok, result.issues


def test_number_chart_without_group_by_is_valid() -> None:
    dsl = mvp_example()
    report = _report(dsl)
    report.pop("group_by")
    report["sort"] = [{"by": "total", "direction": "desc"}]
    report["chart"] = {"type": "number", "measure": "hours"}

    assert validate(dsl).ok
