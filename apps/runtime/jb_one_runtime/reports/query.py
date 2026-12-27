"""報表查詢：DSL `reports[]` → SQL → 前端與匯出共用的結果格式。

權限與限制（docs/APPLICATION_DSL.md「reports」）：

- **誰能看**：報表的 `roles` 與使用者的應用角色有交集（空＝所有應用角色）；否則 403。報表不存在
  404。使用者對報表實體沒有 `read`：403（不是回空結果，避免誤以為沒有資料）。
- **資料列範圍**：和列表同一套（`records.access.scope_condition`，各角色讀取範圍的聯集）；
  軟刪除的記錄不算。
- **逾時**：查詢在應用交易內先 `SET LOCAL statement_timeout`
  （`RUNTIME_REPORT_STATEMENT_TIMEOUT_MS`），逾時回 504 `REPORT_TIMEOUT`。
- **筆數上限**：最多 `min(DSL max_rows（預設 1000）, RUNTIME_REPORT_MAX_ROWS)` 列；超過的不回傳，
  `meta.truncated=true`。畫面分頁（`page`、`page_size`）只在這個範圍內分。

結果格式（`ReportResult.as_dict`）：`columns[]`（`key`、`label`、`kind`＝group／measure／field、
`type`＝邏輯型別、`aggregate`、`period`）與 `rows[][]`（每格 `{value, label}`：`value` 是和 Record
相同格式的 JSON 值，`label` 是給人看的文字——enum／state 是選項名稱、boolean 是「是／否」、user／
department／reference 是名稱、日期分組是期間，其他型別是 null，由前端依 `type` 格式化）。
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.sql import ColumnElement

from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.db import app_role_connection
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.logging import get_logger
from jb_one_runtime.records.access import scope_condition
from jb_one_runtime.records.conditions import to_sql
from jb_one_runtime.records.context import RequestContext
from jb_one_runtime.records.serialize import format_decimal, to_json
from jb_one_runtime.records.tables import EntityTable, FieldSpec, build_entity_table
from jb_one_runtime.records.validation import (
    APP_TIMEZONE,
    DEFAULT_DECIMAL_SCALE,
    FieldError,
    validation_error,
)
from jb_one_runtime.reports.params import ReportParams

logger = get_logger(__name__)

DEFAULT_MAX_ROWS = 1000
NULL_LABEL = "（未填）"
_QUERY_CANCELED = "57014"
_NAMED = frozenset({"user", "department", "reference"})
# period 與時區只來自 DSL 的列舉值，查表轉成 SQL 常數（GROUP BY 不能用綁定參數）
_PERIOD_SQL: dict[str, ColumnElement[Any]] = {
    p: sa.literal_column(f"'{p}'") for p in ("day", "week", "month", "year")
}
_TIMEZONE_SQL: ColumnElement[Any] = sa.literal_column("'Asia/Taipei'")
_AGGREGATES: dict[str, Any] = {
    "sum": sa.func.sum,
    "avg": sa.func.avg,
    "min": sa.func.min,
    "max": sa.func.max,
}
_UUID_ARRAY = postgresql.ARRAY(postgresql.UUID(as_uuid=True))


@dataclass(frozen=True)
class Column:
    key: str
    label: str
    kind: str  # group／measure／field
    type: str
    spec: FieldSpec | None = None
    aggregate: str | None = None
    period: str | None = None
    scale: int | None = None

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "key": self.key,
            "label": self.label,
            "kind": self.kind,
            "type": self.type,
        }
        if self.aggregate is not None:
            result["aggregate"] = self.aggregate
            result["field"] = self.spec.code if self.spec is not None else None
        if self.period is not None:
            result["period"] = self.period
        if self.scale is not None:
            result["scale"] = self.scale
        return result


@dataclass
class ReportResult:
    report: m.Report
    entity_name: str
    columns: list[Column]
    rows: list[list[dict[str, Any]]]
    params: ReportParams
    department_name: str | None
    total: int
    truncated: bool
    max_rows: int
    generated_at: datetime
    page: int | None = None
    page_size: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def chart(self) -> dict[str, Any]:
        report = self.report
        kind = report.chart.type if report.chart is not None else "table"
        measure = report.chart.measure if report.chart is not None else None
        if measure is None and report.measures:
            measure = report.measures[0].code
        groups = [g.field for g in report.group_by]
        return {
            "type": kind,
            "measure": measure,
            "category": groups[0] if groups else None,
            "series": groups[1] if len(groups) > 1 and kind in ("bar", "line") else None,
        }

    def parameters(self) -> dict[str, Any]:
        params = self.report.parameters or m.ReportParameters()
        return {
            "date_field": params.date_field,
            "department_field": params.department_field,
            "default_range": params.default_range,
            "from": self.params.date_from.isoformat() if self.params.date_from else None,
            "to": self.params.date_to.isoformat() if self.params.date_to else None,
            "range": self.params.range,
            "department": (
                {"id": str(self.params.department_id), "name": self.department_name}
                if self.params.department_id is not None
                else None
            ),
        }

    def as_dict(self) -> dict[str, Any]:
        report = self.report
        return {
            "code": report.code,
            "name": report.name,
            "description": report.description,
            "entity": {"code": report.entity, "name": self.entity_name},
            "kind": "aggregate" if report.is_aggregate else "detail",
            "chart": self.chart,
            "parameters": self.parameters(),
            "columns": [column.as_dict() for column in self.columns],
            "rows": self.rows,
            "generated_at": self.generated_at.isoformat(),
        }

    def meta(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "truncated": self.truncated,
            "max_rows": self.max_rows,
            "page": self.page,
            "page_size": self.page_size,
        }


def _visible(roles: Collection[str], role_codes: Collection[str]) -> bool:
    return not roles or any(role in role_codes for role in roles)


def find_report(ctx: RequestContext, code: str) -> m.Report:
    report = next((r for r in ctx.dsl.reports if r.code == code), None)
    if report is None:
        raise RuntimeAppError(404, ErrorCode.NOT_FOUND, "找不到這份報表")
    if not _visible(report.roles, ctx.role_codes):
        raise RuntimeAppError(403, ErrorCode.FORBIDDEN, "你沒有檢視這份報表的權限")
    return report


def visible_reports(dsl_reports: Sequence[m.Report], role_codes: Collection[str]) -> list[m.Report]:
    return [r for r in dsl_reports if _visible(r.roles, role_codes)]


# ---- 欄位與 SQL ----


def _scale(spec: FieldSpec | None) -> int:
    if spec is not None and isinstance(spec.field, m.DecimalField) and spec.field.scale is not None:
        return spec.field.scale
    return DEFAULT_DECIMAL_SCALE


def _field_label(et: EntityTable, code: str) -> str:
    declared = next((f for f in et.entity.fields if f.code == code), None)
    if declared is not None:
        return declared.name
    return {
        "id": "ID",
        "state": "狀態",
        "created_by": "建立者",
        "created_department_id": "建立部門",
        "created_at": "建立時間",
        "updated_at": "更新時間",
    }.get(code, code)


def _period_expr(spec: FieldSpec, column: Any, period: str) -> ColumnElement[Any]:
    """日期分組：Asia/Taipei 的期間起日（date）。週從週一開始（PostgreSQL date_trunc）。"""
    source = sa.func.timezone(_TIMEZONE_SQL, column) if spec.type == "datetime" else column
    return sa.cast(sa.func.date_trunc(_PERIOD_SQL[period], source), sa.Date)


def _measure_expr(et: EntityTable, measure: m.ReportMeasure) -> ColumnElement[Any]:
    if measure.aggregate == "count":
        return sa.func.count()
    column = et.col(measure.field or "")
    expr: ColumnElement[Any] = _AGGREGATES[measure.aggregate](column)
    return expr


def _measure_column(et: EntityTable, measure: m.ReportMeasure) -> Column:
    spec = et.spec(measure.field) if measure.field else None
    if measure.aggregate == "count":
        kind = "integer"
    elif measure.aggregate == "avg":
        kind = "decimal"
    else:
        kind = spec.type if spec is not None else "decimal"
    scale: int | None = None
    if kind == "decimal":
        scale = _scale(spec)
    return Column(
        measure.code,
        measure.label,
        "measure",
        kind,
        spec=spec,
        aggregate=measure.aggregate,
        scale=scale,
    )


def _order_key(spec: FieldSpec, et: EntityTable, expr: Any) -> Any:
    """enum、state 依 DSL 的選項順序排；其他依值。"""
    options: list[str] = []
    if spec.type == "state":
        options = list(et.state_codes())
    elif isinstance(spec.field, m.EnumField):
        options = [o.value for o in spec.field.options]
    if not options:
        return expr
    order = {value: index for index, value in enumerate(options)}
    return sa.case(order, value=expr, else_=len(options))


def _date_condition(spec: FieldSpec, column: Any, params: ReportParams) -> list[Any]:
    parts: list[Any] = []
    if spec.type == "datetime":
        if params.date_from is not None:
            start = datetime.combine(params.date_from, time.min, APP_TIMEZONE).astimezone(UTC)
            parts.append(column >= start)
        if params.date_to is not None:
            end = datetime.combine(params.date_to + timedelta(days=1), time.min, APP_TIMEZONE)
            parts.append(column < end.astimezone(UTC))
    else:
        if params.date_from is not None:
            parts.append(column >= params.date_from)
        if params.date_to is not None:
            parts.append(column <= params.date_to)
    return parts


@dataclass(frozen=True)
class _Plan:
    columns: list[Column]
    select: Any
    count: Any
    order_by: list[Any]


def _where(
    ctx: RequestContext,
    et: EntityTable,
    report: m.Report,
    params: ReportParams,
    read: frozenset[str],
    department_tree: Sequence[uuid.UUID],
    now: datetime,
) -> list[Any]:
    where: list[Any] = [
        et.col("deleted_at").is_(None),
        scope_condition(et.table, read, ctx),
        to_sql(et, report.condition, now),
    ]
    settings = report.parameters or m.ReportParameters()
    if settings.date_field is not None:
        spec = et.spec(settings.date_field)
        if spec is not None:
            where += _date_condition(spec, et.col(settings.date_field), params)
    if settings.department_field is not None and department_tree:
        tree = sa.literal(list(department_tree), _UUID_ARRAY)
        where.append(et.col(settings.department_field) == sa.any_(tree))
    return where


def _aggregate_plan(et: EntityTable, report: m.Report, where: list[Any]) -> _Plan:
    columns: list[Column] = []
    dims: list[Any] = []
    labeled: dict[str, Any] = {}
    order_keys: list[Any] = []
    for group in report.group_by:
        spec = et.spec(group.field)
        assert spec is not None  # noqa: S101 - DSL 驗證已確認欄位存在
        expr: Any = et.col(group.field)
        kind = spec.type
        if group.period is not None:
            expr = _period_expr(spec, expr, group.period)
            kind = "date"
        dims.append(expr)
        order_keys.append(_order_key(spec, et, expr) if group.period is None else expr)
        columns.append(
            Column(
                group.field,
                _field_label(et, group.field),
                "group",
                kind,
                spec=spec,
                period=group.period,
            )
        )
    measures: list[Any] = []
    for i, measure in enumerate(report.measures):
        label = _measure_expr(et, measure).label(f"m{i}")
        measures.append(label)
        labeled[measure.code] = label
        columns.append(_measure_column(et, measure))
    stmt = (
        sa.select(*(d.label(f"g{i}") for i, d in enumerate(dims)), *measures)
        .select_from(et.table)
        .where(*where)
    )
    if dims:
        stmt = stmt.group_by(*dims)
        count = sa.select(sa.func.count()).select_from(stmt.subquery())
    else:
        count = sa.select(sa.literal(1))
    order_by: list[Any] = []
    group_fields = [g.field for g in report.group_by]
    for sort in report.sort:
        if sort.by in group_fields:
            target = order_keys[group_fields.index(sort.by)]
        else:
            target = labeled[sort.by]
        order_by.append((target.desc() if sort.direction == "desc" else target.asc()).nulls_last())
    order_by += [key.asc().nulls_last() for key in order_keys]
    return _Plan(columns, stmt, count, order_by)


def _detail_plan(et: EntityTable, report: m.Report, where: list[Any]) -> _Plan:
    columns: list[Column] = []
    selected: list[Any] = []
    for code in report.columns:
        spec = et.spec(code)
        assert spec is not None  # noqa: S101 - DSL 驗證已確認欄位存在
        selected.append(et.col(code))
        scale = _scale(spec) if spec.type == "decimal" else None
        columns.append(
            Column(code, _field_label(et, code), "field", spec.type, spec=spec, scale=scale)
        )
    stmt = sa.select(*selected, et.col("id").label("__id")).select_from(et.table).where(*where)
    count = sa.select(sa.func.count()).select_from(et.table).where(*where)
    order_by: list[Any] = []
    for sort in report.sort:
        spec = et.spec(sort.by)
        assert spec is not None  # noqa: S101
        key = _order_key(spec, et, et.col(sort.by))
        order_by.append((key.desc() if sort.direction == "desc" else key.asc()).nulls_last())
    if not report.sort:
        order_by.append(et.col("created_at").desc())
    order_by.append(et.col("id").asc())
    return _Plan(columns, stmt, count, order_by)


# ---- 值與名稱 ----


def _cell_value(column: Column, value: Any) -> Any:
    if value is None:
        if column.aggregate == "count":
            return 0
        if column.aggregate == "sum":  # 沒有資料的加總是 0（和 Dashboard 一致）
            return 0 if column.type == "integer" else format_decimal(Decimal(0), column.scale or 0)
        return None
    if column.kind == "measure":
        if column.aggregate == "count":
            return int(value)
        if column.type == "integer":
            return int(value)
        if column.type == "decimal":
            scale = DEFAULT_DECIMAL_SCALE if column.scale is None else column.scale
            exact = Decimal(value).quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_UP)
            return format_decimal(exact, scale)
        assert column.spec is not None  # noqa: S101
        return to_json(column.spec, value)
    if column.period is not None:
        return value.isoformat() if isinstance(value, date) else str(value)
    assert column.spec is not None  # noqa: S101
    return to_json(column.spec, value)


def _period_label(period: str, value: date) -> str:
    if period == "year":
        return f"{value.year}"
    if period == "month":
        return f"{value.year}-{value.month:02d}"
    if period == "week":
        return f"{value.isoformat()} 當週"
    return value.isoformat()


def _static_label(et: EntityTable, column: Column, value: Any) -> str | None:
    if value is None:
        return NULL_LABEL if column.kind == "group" else None
    if column.period is not None:
        return _period_label(column.period, value)
    spec = column.spec
    if spec is None or column.kind == "measure":
        return None
    if spec.type == "boolean":
        return "是" if value else "否"
    if spec.type == "state":
        return next(
            (s.name for s in (et.approval.states if et.approval else []) if s.code == value),
            str(value),
        )
    if isinstance(spec.field, m.EnumField):
        return next((o.label for o in spec.field.options if o.value == value), str(value))
    return None


async def _reference_titles(
    conn: AsyncConnection, ctx: RequestContext, spec: FieldSpec, ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """reference 的顯示名稱：被參照實體的 `title_field`，同樣受讀取範圍限制（範圍外為 null）。"""
    target_code = spec.field.entity if isinstance(spec.field, m.ReferenceField) else ""
    target = build_entity_table(ctx.dsl, ctx.target, target_code) if target_code else None
    read = ctx.action_scopes(target_code).get("read")
    title = target.entity.title_field if target else None
    if target is None or read is None or title is None or not ids:
        return {}
    stmt = sa.select(target.col("id"), sa.cast(target.col(title), sa.Text).label("title")).where(
        target.col("id").in_(set(ids)),
        target.col("deleted_at").is_(None),
        scope_condition(target.table, read, ctx),
    )
    return {row.id: row.title for row in await conn.execute(stmt)}


def _is_timeout(exc: DBAPIError) -> bool:
    orig = exc.orig
    for candidate in (orig, getattr(orig, "__cause__", None)):
        code = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        if code == _QUERY_CANCELED:
            return True
    return False


async def fetch_rows(conn: AsyncConnection, stmt: Any) -> list[Any]:
    """執行查詢（測試會包一層，在同一個交易先跑耗時的語句驗證逾時）。"""
    return list((await conn.execute(stmt)).all())


async def _run(
    ctx: RequestContext,
    et: EntityTable,
    plan: _Plan,
    limit: int,
    offset: int,
    timeout_ms: int,
    references: Sequence[Column],
) -> tuple[int, list[Any], dict[str, dict[uuid.UUID, str]]]:
    titles: dict[str, dict[uuid.UUID, str]] = {}
    try:
        async with app_role_connection(ctx.engine, ctx.target) as conn:
            await conn.execute(
                sa.text("SELECT set_config('statement_timeout', :ms, true)"),
                {"ms": str(timeout_ms)},
            )
            total = int(await conn.scalar(plan.count) or 0)
            rows: list[Any] = []
            if limit > 0:
                stmt = plan.select.order_by(*plan.order_by).limit(limit).offset(offset)
                rows = await fetch_rows(conn, stmt)
            for column in references:
                index = plan.columns.index(column)
                ids = {row[index] for row in rows if isinstance(row[index], uuid.UUID)}
                assert column.spec is not None  # noqa: S101
                titles[column.key] = await _reference_titles(conn, ctx, column.spec, ids)
    except DBAPIError as exc:
        if _is_timeout(exc):
            logger.warning(
                "runtime_report_timeout", app=ctx.app_code, entity=et.code, timeout_ms=timeout_ms
            )
            raise RuntimeAppError(
                504,
                ErrorCode.REPORT_TIMEOUT,
                "報表查詢超過時間限制，請縮小日期區間或加上篩選條件後再試",
            ) from None
        raise
    return total, rows, titles


async def run_report(
    ctx: RequestContext,
    report: m.Report,
    params: ReportParams,
    *,
    timeout_ms: int,
    max_rows_cap: int,
    paged: bool = True,
) -> ReportResult:
    """查詢一份報表。`paged=False`（匯出）回傳全部列（仍受筆數上限限制）。"""
    et = build_entity_table(ctx.dsl, ctx.target, report.entity)
    assert et is not None  # noqa: S101 - DSL 驗證已確認實體存在
    read = ctx.action_scopes(et.code).get("read")
    if not read:
        raise RuntimeAppError(
            403, ErrorCode.FORBIDDEN, f"你沒有讀取「{et.entity.name}」的權限，無法檢視這份報表"
        )
    department_tree: list[uuid.UUID] = []
    department_name: str | None = None
    if params.department_id is not None:
        async with ctx.identity.session() as ident:
            if not await ident.existing_department_ids([params.department_id]):
                raise validation_error(
                    [FieldError("department_id", "invalid_value", "找不到這個部門")]
                )
            department_tree = await ident.department_tree_ids(params.department_id)
            names = await ident.department_names([params.department_id])
            department_name = names.get(params.department_id)
        department_tree = department_tree or [params.department_id]

    now = datetime.now(UTC)
    where = _where(ctx, et, report, params, read, department_tree, now)
    build = _aggregate_plan if report.is_aggregate else _detail_plan
    plan = build(et, report, where)
    max_rows = min(report.max_rows or DEFAULT_MAX_ROWS, max_rows_cap)
    if paged:
        offset = min(params.offset, max_rows)
        limit = max(0, min(params.page_size, max_rows - offset))
    else:
        offset, limit = 0, max_rows
    references = [c for c in plan.columns if c.kind != "measure" and c.type == "reference"]
    total, raw_rows, titles = await _run(ctx, et, plan, limit, offset, timeout_ms, references)

    # user、department 的名稱在應用交易結束後用平台連線查
    user_ids: set[uuid.UUID] = set()
    department_ids: set[uuid.UUID] = set()
    for row in raw_rows:
        for index, column in enumerate(plan.columns):
            value = row[index]
            if column.kind == "measure" or not isinstance(value, uuid.UUID):
                continue
            if column.type == "user":
                user_ids.add(value)
            elif column.type == "department":
                department_ids.add(value)
    users: dict[uuid.UUID, str] = {}
    departments: dict[uuid.UUID, str] = {}
    if user_ids or department_ids:
        async with ctx.identity.session() as ident:
            users = await ident.user_names(user_ids) if user_ids else {}
            departments = await ident.department_names(department_ids) if department_ids else {}

    rows: list[list[dict[str, Any]]] = []
    for row in raw_rows:
        cells: list[dict[str, Any]] = []
        for index, column in enumerate(plan.columns):
            raw = row[index]
            label = _static_label(et, column, raw)
            if raw is not None and column.kind != "measure" and column.type in _NAMED:
                lookup = {
                    "user": users,
                    "department": departments,
                    "reference": titles.get(column.key, {}),
                }[column.type]
                label = lookup.get(raw)
            cells.append({"value": _cell_value(column, raw), "label": label})
        rows.append(cells)

    logger.info(
        "runtime_report_queried",
        app=ctx.app_code,
        environment=ctx.entry.environment,
        report=report.code,
        user_id=str(ctx.user_id),
        rows=len(rows),
        total=total,
    )
    return ReportResult(
        report=report,
        entity_name=et.entity.name,
        columns=plan.columns,
        rows=rows,
        params=params,
        department_name=department_name,
        total=min(total, max_rows),
        truncated=total > max_rows,
        max_rows=max_rows,
        generated_at=now,
        page=params.page if paged else None,
        page_size=params.page_size if paged else None,
    )
