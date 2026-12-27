"""#84 單元測試（不需要資料庫）：條件求值與 SQL、`within` 區間、核准／退回的狀態計算、body 解析、
固定表升級的 SQL。"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy as sa
from pydantic import TypeAdapter
from records_dsl import compile_pg

from jb_one_dsl import load_dsl, mvp_example
from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.approvals.engine import _apply_decision, _parse_body
from jb_one_runtime.approvals.inbox import detail_page
from jb_one_runtime.approvals.view import step_status
from jb_one_runtime.db import AppTarget
from jb_one_runtime.ddl.fixed_tables import (
    RUNTIME_SCHEMA_VERSION,
    fixed_table_operations,
    upgrade_operations,
)
from jb_one_runtime.records.conditions import evaluate, to_sql, within_window
from jb_one_runtime.records.tables import EntityTable, build_entity_table

DSL = load_dsl(mvp_example())


def _work_request() -> EntityTable:
    et = build_entity_table(DSL, AppTarget("demo"), "work_request")
    assert et is not None
    return et


ET = _work_request()
CONDITION: TypeAdapter[Any] = TypeAdapter(m.Condition)
# 2026-12-26 10:00（台北）＝ 02:00 UTC，星期六
NOW = datetime(2026, 12, 26, 2, 0, tzinfo=UTC)


def cond(raw: dict[str, Any]) -> Any:
    return CONDITION.validate_python(raw)


def record(**values: Any) -> dict[str, Any]:
    base: dict[str, Any] = {code: None for code in ET.fields}
    base.update(state="draft", created_by=uuid.uuid4(), created_department_id=uuid.uuid4())
    base.update(values)
    return base


# ---- evaluate ----


@pytest.mark.parametrize(
    ("raw", "values", "expected"),
    [
        (
            {"field": "estimated_hours", "op": "gt", "value": 40},
            {"estimated_hours": Decimal("40.5")},
            True,
        ),
        (
            {"field": "estimated_hours", "op": "gt", "value": 40},
            {"estimated_hours": Decimal("40")},
            False,
        ),
        (
            {"field": "estimated_hours", "op": "gte", "value": 40},
            {"estimated_hours": Decimal("40")},
            True,
        ),
        ({"field": "estimated_hours", "op": "lt", "value": 40}, {"estimated_hours": None}, False),
        ({"field": "priority", "op": "eq", "value": "high"}, {"priority": "high"}, True),
        ({"field": "priority", "op": "ne", "value": "high"}, {"priority": None}, True),
        (
            {"field": "priority", "op": "in", "value": ["high", "urgent"]},
            {"priority": "urgent"},
            True,
        ),
        ({"field": "priority", "op": "not_in", "value": ["high"]}, {"priority": None}, True),
        ({"field": "title", "op": "contains", "value": "報表"}, {"title": "月報表需求"}, True),
        ({"field": "title", "op": "contains", "value": "abc"}, {"title": "xABCx"}, True),
        ({"field": "assignee", "op": "is_empty"}, {"assignee": None}, True),
        ({"field": "title", "op": "is_empty"}, {"title": ""}, True),
        ({"field": "assignee", "op": "is_not_empty"}, {"assignee": uuid.uuid4()}, True),
        ({"field": "state", "op": "eq", "value": "closed"}, {"state": "draft"}, False),
        (
            {"field": "expected_date", "op": "lt", "value": "2027-01-01"},
            {"expected_date": date(2026, 12, 31)},
            True,
        ),
        # 日期格式不對的固定值：條件不成立
        (
            {"field": "expected_date", "op": "lt", "value": "明天"},
            {"expected_date": date(2026, 12, 31)},
            False,
        ),
        (
            {"field": "closed_at", "op": "within", "value": "this_month"},
            {"closed_at": datetime(2026, 12, 1, 0, 0, tzinfo=UTC)},
            True,
        ),
        # 2026-11-30 16:00 UTC ＝ 台北 12/1 00:00 → 本月
        (
            {"field": "closed_at", "op": "within", "value": "this_month"},
            {"closed_at": datetime(2026, 11, 30, 16, 0, tzinfo=UTC)},
            True,
        ),
        (
            {"field": "closed_at", "op": "within", "value": "this_month"},
            {"closed_at": datetime(2026, 11, 30, 15, 59, tzinfo=UTC)},
            False,
        ),
        (
            {"field": "expected_date", "op": "within", "value": "today"},
            {"expected_date": date(2026, 12, 26)},
            True,
        ),
        (
            {"field": "expected_date", "op": "within", "value": "last_7_days"},
            {"expected_date": date(2026, 12, 20)},
            True,
        ),
        (
            {"field": "expected_date", "op": "within", "value": "last_7_days"},
            {"expected_date": date(2026, 12, 19)},
            False,
        ),
    ],
)
def test_evaluate_field_conditions(
    raw: dict[str, Any], values: dict[str, Any], expected: bool
) -> None:
    assert evaluate(ET, cond(raw), record(**values), NOW) is expected


def test_evaluate_and_or_not() -> None:
    big_urgent = record(estimated_hours=Decimal("50"), priority="urgent")
    tree = cond(
        {
            "and": [
                {"field": "estimated_hours", "op": "gt", "value": 40},
                {
                    "or": [
                        {"field": "priority", "op": "eq", "value": "urgent"},
                        {"field": "priority", "op": "eq", "value": "high"},
                    ]
                },
                {"not": {"field": "state", "op": "eq", "value": "closed"}},
            ]
        }
    )
    assert evaluate(ET, tree, big_urgent, NOW) is True
    assert evaluate(ET, tree, record(estimated_hours=Decimal("50"), priority="low"), NOW) is False
    assert evaluate(ET, None, big_urgent, NOW) is True


def test_within_windows_use_taipei_calendar() -> None:
    week = within_window("this_week", NOW)
    assert week is not None and week.start_date == date(2026, 12, 21)  # 週一
    assert week.end_date == date(2026, 12, 28)
    year = within_window("this_year", NOW)
    assert year is not None and year.start_utc == datetime(2025, 12, 31, 16, 0, tzinfo=UTC)
    month = within_window("this_month", datetime(2026, 12, 31, 17, 0, tzinfo=UTC))  # 台北 1/1
    assert month is not None and month.start_date == date(2027, 1, 1)
    assert within_window("someday", NOW) is None


# ---- to_sql ----


def sql(raw: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    compiled = compile_pg(sa.select(ET.col("id")).where(to_sql(ET, cond(raw), NOW)))
    return str(compiled).replace("app_demo_test.", ""), dict(compiled.params)


def test_to_sql_binds_values_and_null_semantics() -> None:
    text, params = sql({"field": "priority", "op": "ne", "value": "high"})
    assert "IS DISTINCT FROM" in text and "high" in params.values()
    text, params = sql({"field": "priority", "op": "not_in", "value": ["high"]})
    assert "priority IS NULL OR" in text
    text, params = sql({"field": "title", "op": "contains", "value": "100%"})
    assert "ILIKE" in text and "%100\\%%" in params.values()
    text, _ = sql({"not": {"field": "priority", "op": "eq", "value": "high"}})
    assert "coalesce" in text.lower()  # NOT 先把 NULL 當成 false
    text, params = sql({"field": "closed_at", "op": "within", "value": "this_month"})
    assert datetime(2026, 11, 30, 16, 0, tzinfo=UTC) in params.values()
    text, _ = sql({"field": "expected_date", "op": "lt", "value": "不是日期"})
    assert "false" in text.lower()


# ---- 核准／退回的狀態計算 ----


def rows(spec: list[tuple[int, str, str]], mode: str) -> list[dict[str, Any]]:
    """(群, 使用者代號, 狀態) → 步驟列。"""
    return [
        {
            "id": uuid.uuid5(uuid.NAMESPACE_DNS, f"{group}-{user}"),
            "approver_group": group,
            "approver_user_id": uuid.uuid5(uuid.NAMESPACE_DNS, user),
            "status": status,
            "mode": mode,
        }
        for group, user, status in spec
    ]


def uid(name: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_DNS, name)


def by_user(
    current: list[dict[str, Any]], updates: dict[uuid.UUID, str]
) -> dict[tuple[int, str], str]:
    names = {uid(n): n for n in ("a", "b", "c", "d")}
    return {
        (r["approver_group"], names[r["approver_user_id"]]): updates.get(r["id"], r["status"])
        for r in current
    }


def test_any_mode_one_approval_completes_the_step() -> None:
    current = rows([(0, "a", "pending"), (0, "b", "pending"), (1, "c", "pending")], "any")
    outcome = _apply_decision(current, uid("a"), "approve")
    assert outcome.step_done is True
    assert by_user(current, outcome.updates) == {
        (0, "a"): "approved",
        (0, "b"): "skipped",
        (1, "c"): "skipped",
    }


def test_all_mode_waits_for_every_group() -> None:
    current = rows([(0, "a", "pending"), (0, "b", "pending"), (1, "c", "pending")], "all")
    outcome = _apply_decision(current, uid("a"), "approve")
    assert outcome.step_done is False
    assert by_user(current, outcome.updates) == {
        (0, "a"): "approved",
        (0, "b"): "skipped",
        (1, "c"): "pending",
    }
    assert outcome.groups == {0: "approved", 1: "pending"}


def test_reject_rules_per_mode() -> None:
    all_mode = rows([(0, "a", "pending"), (1, "c", "pending")], "all")
    assert _apply_decision(all_mode, uid("a"), "reject").step_done is True
    any_mode = rows([(0, "a", "pending"), (1, "c", "pending")], "any")
    first = _apply_decision(any_mode, uid("a"), "reject")
    assert first.step_done is False  # 還有群沒表示
    after = [{**r, "status": first.updates.get(r["id"], r["status"])} for r in any_mode]
    assert _apply_decision(after, uid("c"), "reject").step_done is True


def test_user_in_two_groups_decides_for_both() -> None:
    current = rows([(0, "a", "pending"), (1, "a", "pending"), (1, "c", "pending")], "all")
    outcome = _apply_decision(current, uid("a"), "approve")
    assert outcome.step_done is True


def test_step_status() -> None:
    def groups(*statuses: str) -> dict[int, list[dict[str, Any]]]:
        return {i: [{"status": s}] for i, s in enumerate(statuses)}

    assert step_status("all", groups("approved", "approved")) == "approved"
    assert step_status("all", groups("approved", "pending")) == "pending"
    assert step_status("all", groups("rejected", "pending")) == "rejected"
    assert step_status("any", groups("rejected", "pending")) == "pending"
    assert step_status("any", groups("rejected", "rejected")) == "rejected"
    assert step_status("any", groups("waiting")) == "waiting"
    assert step_status("all", groups("cancelled")) == "cancelled"


# ---- body ----


def test_parse_body() -> None:
    parsed = _parse_body({"comment": "  ", "values": {"a": 1}}, allow_values=True)
    assert parsed.comment is None and parsed.values == {"a": 1} and parsed.errors == []
    parsed = _parse_body({"comment": 1, "values": [], "x": 1}, allow_values=True)
    assert {(e.field, e.code) for e in parsed.errors} == {
        ("comment", "invalid_type"),
        ("values", "invalid_type"),
        ("x", "unknown_field"),
    }
    parsed = _parse_body({"values": {}}, allow_values=False)
    assert [(e.field, e.code) for e in parsed.errors] == [("values", "not_allowed")]
    parsed = _parse_body({"comment": "x" * 2001}, allow_values=False)
    assert [(e.field, e.code) for e in parsed.errors] == [("comment", "too_long")]
    assert _parse_body([], allow_values=True).errors[0].field == "_record"


# ---- 固定表 ----


def test_fixed_tables_v3_and_upgrade() -> None:
    assert RUNTIME_SCHEMA_VERSION == 3
    create = {op.target: op.sql for op in fixed_table_operations("app_demo_test")}
    assert "approver_group integer NOT NULL DEFAULT 0" in create["approval_steps"]
    assert "overdue_notified_at timestamptz NULL" in create["approval_steps"]
    assert "transition varchar(48) NULL" in create["record_history"]
    upgrades = upgrade_operations("app_demo_test", 1)
    assert {op.kind for op in upgrades} == {"upgrade_fixed_table"}
    assert {op.target for op in upgrades} == {
        "approval_instances",
        "approval_steps",
        "record_history",
    }
    steps_sql = "\n".join(op.sql for op in upgrades if op.target == "approval_steps")
    assert 'ALTER TABLE "app_demo_test"."approval_steps" ADD COLUMN IF NOT EXISTS' in steps_sql
    assert 'CREATE INDEX IF NOT EXISTS "ix_approval_steps_instance"' in steps_sql
    assert "overdue_notified_at" in steps_sql  # v1 → v3 一次補齊
    [v3] = upgrade_operations("app_demo_test", 2)
    assert v3.target == "approval_steps"
    assert v3.sql == (
        'ALTER TABLE "app_demo_test"."approval_steps" '
        "ADD COLUMN IF NOT EXISTS overdue_notified_at timestamptz NULL"
    )
    assert upgrade_operations("app_demo_test", 3) == []


# ---- 待簽的明細頁代碼 ----


def test_inbox_detail_page_is_first_detail_page_of_entity() -> None:
    assert detail_page(DSL, "work_request") == "request_detail"
    raw = mvp_example()
    raw["pages"] = [p for p in raw["pages"] if p["type"] != "detail"]
    raw["menu"] = [item for item in raw["menu"] if item.get("page") != "request_detail"]
    assert detail_page(load_dsl(raw), "work_request") is None
    assert detail_page(DSL, "nothing") is None
