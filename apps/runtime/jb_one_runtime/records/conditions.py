"""DSL 條件（`{field, op, value}`、`and`、`or`、`not`）的兩種求值方式。

- `evaluate`：對一筆記錄（Python 值：`Decimal`、`date`、`datetime`、`uuid.UUID`…）求值，
  給 transition 的前提條件與簽核步驟的條件用。
- `to_sql`：轉成 SQLAlchemy 條件，給 Dashboard 的 widget 用。值一律參數綁定。

兩邊語意一致：
- `eq`／`in` 遇到 null 為 false；`ne`／`not_in` 遇到 null 為 **true**（null 不等於任何值，SQL 用
  `IS DISTINCT FROM`）。
- `gt`、`gte`、`lt`、`lte`、`contains`、`within` 遇到 null 為 false。
- `is_empty`：null 或空字串；`is_not_empty` 相反。
- `contains` 不分大小寫。
- `within` 以 **Asia/Taipei** 的日曆計算：`today`、`this_week`（週一起）、`this_month`、
  `this_year`、`last_7_days`（含今天共 7 天）、`last_30_days`（含今天共 30 天）。datetime 欄位
  換算成 UTC 區間。
- 條件裡的固定值無法轉成欄位型別（例如 date 欄位寫了不是日期的字串）時，該條件視為 false
  （DSL 驗證只檢查 JSON 型別，不檢查日期格式）。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import sqlalchemy as sa
from sqlalchemy.sql import ColumnElement

from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.records.directory import escape_like
from jb_one_runtime.records.tables import EntityTable, FieldSpec
from jb_one_runtime.records.validation import APP_TIMEZONE


class _BadLiteralError(Exception):
    """條件的固定值無法轉成欄位型別。"""


@dataclass(frozen=True)
class Window:
    """`within` 的區間（含 start、不含 end）。date 欄位用 `start_date`／`end_date`。"""

    start_date: date
    end_date: date

    @property
    def start_utc(self) -> datetime:
        return datetime.combine(self.start_date, time.min, APP_TIMEZONE).astimezone(UTC)

    @property
    def end_utc(self) -> datetime:
        return datetime.combine(self.end_date, time.min, APP_TIMEZONE).astimezone(UTC)


def within_window(keyword: str, now: datetime) -> Window | None:
    today = now.astimezone(APP_TIMEZONE).date()
    match keyword:
        case "today":
            return Window(today, today + timedelta(days=1))
        case "this_week":
            start = today - timedelta(days=today.weekday())
            return Window(start, start + timedelta(days=7))
        case "this_month":
            start = today.replace(day=1)
            end = (start + timedelta(days=32)).replace(day=1)
            return Window(start, end)
        case "this_year":
            return Window(date(today.year, 1, 1), date(today.year + 1, 1, 1))
        case "last_7_days":
            return Window(today - timedelta(days=6), today + timedelta(days=1))
        case "last_30_days":
            return Window(today - timedelta(days=29), today + timedelta(days=1))
    return None


def _coerce_literal(spec: FieldSpec, value: Any) -> Any:
    """DSL 的 JSON 固定值 → 欄位的 Python 型別。"""
    if value is None:
        return None
    kind = spec.type
    try:
        if kind == "integer":
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise _BadLiteralError
            return int(value) if float(value).is_integer() else Decimal(str(value))
        if kind == "decimal":
            if isinstance(value, bool) or not isinstance(value, int | float | str):
                raise _BadLiteralError
            return Decimal(str(value))
        if kind == "boolean":
            if not isinstance(value, bool):
                raise _BadLiteralError
            return value
        if kind == "date":
            return date.fromisoformat(str(value))
        if kind == "datetime":
            parsed = datetime.fromisoformat(str(value))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=APP_TIMEZONE)
            return parsed.astimezone(UTC)
        if kind in ("user", "department", "reference", "id"):
            return uuid.UUID(str(value))
    except (ValueError, InvalidOperation, TypeError):
        raise _BadLiteralError from None
    return value if isinstance(value, str) else str(value)


def _literals(spec: FieldSpec, cond: m.FieldCondition) -> list[Any]:
    raw = cond.value
    items = raw if isinstance(raw, list) else [raw]
    return [_coerce_literal(spec, item) for item in items]


def _is_empty(value: Any) -> bool:
    return value is None or value == ""


def _compare(op: str, left: Any, right: Any) -> bool:
    try:
        if op == "gt":
            return bool(left > right)
        if op == "gte":
            return bool(left >= right)
        if op == "lt":
            return bool(left < right)
        return bool(left <= right)
    except TypeError:
        return False


def _as_utc(value: Any) -> Any:
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(UTC)
    return value


def _evaluate_field(
    et: EntityTable, cond: m.FieldCondition, values: Mapping[str, Any], now: datetime
) -> bool:
    spec = et.spec(cond.field)
    if spec is None:
        return False
    current = _as_utc(values.get(cond.field))
    op = cond.op
    if op == "is_empty":
        return _is_empty(current)
    if op == "is_not_empty":
        return not _is_empty(current)
    if op == "within":
        window = within_window(str(cond.value), now)
        if current is None or window is None:
            return False
        if isinstance(current, datetime):
            return window.start_utc <= current < window.end_utc
        if isinstance(current, date):
            return window.start_date <= current < window.end_date
        return False
    try:
        literals = _literals(spec, cond)
    except _BadLiteralError:
        return False
    if op == "eq":
        return current is not None and current == literals[0]
    if op == "ne":
        return current is None or current != literals[0]
    if op == "in":
        return current is not None and current in literals
    if op == "not_in":
        return current is None or current not in literals
    if op == "contains":
        if not isinstance(current, str) or not isinstance(literals[0], str):
            return False
        return literals[0].casefold() in current.casefold()
    if current is None:
        return False
    return _compare(op, current, literals[0])


def evaluate(
    et: EntityTable, condition: m.Condition | None, values: Mapping[str, Any], now: datetime
) -> bool:
    """對一筆記錄求值；`condition` 是 None 視為成立。"""
    if condition is None:
        return True
    if isinstance(condition, m.AndCondition):
        return all(evaluate(et, sub, values, now) for sub in condition.and_)
    if isinstance(condition, m.OrCondition):
        return any(evaluate(et, sub, values, now) for sub in condition.or_)
    if isinstance(condition, m.NotCondition):
        return not evaluate(et, condition.not_, values, now)
    return _evaluate_field(et, condition, values, now)


def _field_sql(
    et: EntityTable, cond: m.FieldCondition, table: sa.FromClause, now: datetime
) -> ColumnElement[bool]:
    spec = et.spec(cond.field)
    if spec is None:
        return sa.false()
    column: ColumnElement[Any] = table.c[cond.field]
    op = cond.op
    textual = spec.type in ("string", "text")
    if op == "is_empty":
        return sa.or_(column.is_(None), column == "") if textual else column.is_(None)
    if op == "is_not_empty":
        return sa.and_(column.is_not(None), column != "") if textual else column.is_not(None)
    if op == "within":
        window = within_window(str(cond.value), now)
        if window is None:
            return sa.false()
        if spec.type == "datetime":
            return sa.and_(column >= window.start_utc, column < window.end_utc)
        return sa.and_(column >= window.start_date, column < window.end_date)
    try:
        literals = _literals(spec, cond)
    except _BadLiteralError:
        return sa.false()
    first: ColumnElement[Any] = sa.literal(literals[0])
    if op == "eq":
        return column == first
    if op == "ne":
        return column.is_distinct_from(first)
    if op == "in":
        return column.in_(literals)
    if op == "not_in":
        return sa.or_(column.is_(None), column.not_in(literals))
    if op == "contains":
        pattern = "%" + escape_like(str(literals[0])) + "%"
        return column.ilike(pattern, escape="\\")
    if op == "gt":
        return column > first
    if op == "gte":
        return column >= first
    if op == "lt":
        return column < first
    return column <= first


def to_sql(
    et: EntityTable,
    condition: m.Condition | None,
    now: datetime,
    table: sa.FromClause | None = None,
) -> ColumnElement[bool]:
    """條件 → SQLAlchemy 條件；`condition` 是 None 回 `true`。"""
    source = et.table if table is None else table
    if condition is None:
        return sa.true()
    if isinstance(condition, m.AndCondition):
        return sa.and_(sa.true(), *(to_sql(et, sub, now, source) for sub in condition.and_))
    if isinstance(condition, m.OrCondition):
        return sa.or_(sa.false(), *(to_sql(et, sub, now, source) for sub in condition.or_))
    if isinstance(condition, m.NotCondition):
        # SQL 的 NULL 是第三種值：先把「未知」當成 false，再取反，才和 `evaluate` 一致
        return sa.not_(sa.func.coalesce(to_sql(et, condition.not_, now, source), sa.false()))
    return _field_sql(et, condition, source, now)
