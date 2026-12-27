"""應用 Dashboard：依 DSL 的 widget 算計數、加總與分組統計。

- 只有看得到的 dashboard 頁（`pages[].type == "dashboard"`，`roles` 與使用者角色有交集）引用的
  Dashboard 可以查：不存在 404、看不到 403。
- 每個 widget 套用使用者對該實體的**讀取範圍**（和列表同一套聯集規則）；沒有 read 的實體一律是 0。
  軟刪除的記錄不算。沒有資料時計數與加總都是 0。
- `group_by`：enum、`state`、boolean 會列出全部選項（沒有資料的是 0，依 DSL 順序；值是 null 的群
  排最後）；user、department、reference 只列有資料的群，依數值大到小。user 的名稱是 username、
  department 是部門名稱、reference 是被參照記錄的 `title_field`（不在讀取範圍內為 null）。
- 加總：integer 欄位是數字，decimal 欄位是字串（依 `scale` 補齊，和 Record 的格式相同）。
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.db import app_role_connection
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.records.access import scope_condition
from jb_one_runtime.records.conditions import to_sql
from jb_one_runtime.records.context import RequestContext
from jb_one_runtime.records.serialize import to_json
from jb_one_runtime.records.tables import EntityTable, FieldSpec, build_entity_table

_NULL_LABEL = "（未填）"
_FINITE = frozenset({"enum", "state", "boolean"})
_NAMED = frozenset({"user", "department", "reference"})


def _visible(page_roles: Collection[str], role_codes: Collection[str]) -> bool:
    return not page_roles or any(role in role_codes for role in page_roles)


def find_dashboard(ctx: RequestContext, code: str) -> m.Dashboard:
    dashboard = next((d for d in ctx.dsl.dashboards if d.code == code), None)
    if dashboard is None:
        raise RuntimeAppError(404, ErrorCode.NOT_FOUND, "找不到這個 Dashboard")
    if not any(
        isinstance(page, m.DashboardPage)
        and page.dashboard == code
        and _visible(page.roles, ctx.role_codes)
        for page in ctx.dsl.pages
    ):
        raise RuntimeAppError(403, ErrorCode.FORBIDDEN, "你沒有檢視這個 Dashboard 的權限")
    return dashboard


def _number(spec: FieldSpec | None, value: Any) -> Any:
    """加總的 JSON 值：integer → 數字，decimal → 字串；沒有資料 → 0。"""
    if spec is None:
        return int(value or 0)
    if spec.type == "integer":
        return int(value or 0)
    return to_json(spec, Decimal(value or 0))


def _where(ctx: RequestContext, et: EntityTable, widget: Any, now: datetime) -> list[Any]:
    read = ctx.action_scopes(et.code).get("read", frozenset())
    return [
        et.col("deleted_at").is_(None),
        scope_condition(et.table, read, ctx),
        to_sql(et, widget.condition, now),
    ]


async def _scalar_widget(
    conn: AsyncConnection, ctx: RequestContext, et: EntityTable, widget: Any, now: datetime
) -> dict[str, Any]:
    where = _where(ctx, et, widget, now)
    if isinstance(widget, m.SumWidget):
        spec = et.spec(widget.field)
        total = await conn.scalar(
            sa.select(sa.func.sum(et.col(widget.field))).select_from(et.table).where(*where)
        )
        return {"field": widget.field, "value": _number(spec, total)}
    count = await conn.scalar(sa.select(sa.func.count()).select_from(et.table).where(*where))
    return {"value": int(count or 0)}


async def _group_rows(
    conn: AsyncConnection,
    ctx: RequestContext,
    et: EntityTable,
    widget: m.GroupByWidget,
    now: datetime,
) -> list[tuple[Any, Any]]:
    key = et.col(widget.group_by)
    if widget.aggregate == "sum" and widget.field is not None:
        measure: Any = sa.func.sum(et.col(widget.field))
    else:
        measure = sa.func.count()
    stmt = (
        sa.select(key.label("key"), measure.label("value"))
        .select_from(et.table)
        .where(*_where(ctx, et, widget, now))
        .group_by(key)
    )
    return [(row.key, row.value) for row in await conn.execute(stmt)]


async def _reference_titles(
    conn: AsyncConnection, ctx: RequestContext, spec: FieldSpec, ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, str]:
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


def _finite_options(et: EntityTable, spec: FieldSpec) -> list[tuple[Any, str]]:
    if spec.type == "state":
        return [(s.code, s.name) for s in (et.approval.states if et.approval else [])]
    if spec.type == "boolean":
        return [(True, "是"), (False, "否")]
    if isinstance(spec.field, m.EnumField):
        return [(o.value, o.label) for o in spec.field.options]
    return []


def _key_json(spec: FieldSpec, key: Any) -> Any:
    return to_json(spec, key)


async def _group_widget(
    conn: AsyncConnection,
    ctx: RequestContext,
    et: EntityTable,
    widget: m.GroupByWidget,
    now: datetime,
    names: dict[str, dict[uuid.UUID, str]],
) -> dict[str, Any]:
    spec = et.spec(widget.group_by)
    assert spec is not None  # noqa: S101 - DSL 驗證已確認欄位存在
    sum_spec = et.spec(widget.field) if widget.aggregate == "sum" and widget.field else None
    rows = await _group_rows(conn, ctx, et, widget, now)
    values = {key: value for key, value in rows}
    groups: list[dict[str, Any]] = []
    if spec.type in _FINITE:
        for key, label in _finite_options(et, spec):
            groups.append(
                {
                    "key": _key_json(spec, key),
                    "label": label,
                    "value": _number(sum_spec, values.pop(key, 0)),
                }
            )
        extra = [(k, v) for k, v in values.items() if k is not None]
        for key, value in extra:  # DSL 改版後留下的舊值
            groups.append(
                {"key": _key_json(spec, key), "label": str(key), "value": _number(sum_spec, value)}
            )
    else:
        if spec.type == "reference":
            titles = await _reference_titles(conn, ctx, spec, [k for k in values if k is not None])
            names[widget.code] = titles
        named = [
            {"key": _key_json(spec, key), "raw": key, "value": value}
            for key, value in values.items()
            if key is not None
        ]
        named.sort(key=lambda g: (-(g["value"] or 0), str(g["key"])))
        groups = [
            {"key": g["key"], "label": g["raw"], "value": _number(sum_spec, g["value"])}
            for g in named
        ]
    if None in values:
        groups.append({"key": None, "label": _NULL_LABEL, "value": _number(sum_spec, values[None])})
    return {
        "group_by": widget.group_by,
        "aggregate": widget.aggregate,
        "field": widget.field,
        "groups": groups,
    }


async def _fill_labels(
    ctx: RequestContext,
    dashboard: m.Dashboard,
    results: list[dict[str, Any]],
    titles: Mapping[str, dict[uuid.UUID, str]],
) -> None:
    """user／department 的名稱（平台連線，在應用交易結束後查）；reference 用交易內查好的 title。"""
    user_ids: set[uuid.UUID] = set()
    department_ids: set[uuid.UUID] = set()
    kinds: dict[str, str] = {}
    for widget in dashboard.widgets:
        if not isinstance(widget, m.GroupByWidget):
            continue
        et = build_entity_table(ctx.dsl, ctx.target, widget.entity)
        spec = et.spec(widget.group_by) if et else None
        if spec is None or spec.type not in _NAMED:
            continue
        kinds[widget.code] = spec.type
    for result in results:
        kind = kinds.get(result["code"])
        for group in result.get("groups", []):
            raw = group["label"]
            if kind == "user" and isinstance(raw, uuid.UUID):
                user_ids.add(raw)
            elif kind == "department" and isinstance(raw, uuid.UUID):
                department_ids.add(raw)
    users: dict[uuid.UUID, str] = {}
    departments: dict[uuid.UUID, str] = {}
    if user_ids or department_ids:
        async with ctx.identity.session() as ident:
            users = await ident.user_names(user_ids)
            departments = await ident.department_names(department_ids)
    for result in results:
        kind = kinds.get(result["code"])
        if kind is None:
            continue
        for group in result.get("groups", []):
            raw = group["label"]
            if not isinstance(raw, uuid.UUID):
                continue
            if kind == "user":
                group["label"] = users.get(raw)
            elif kind == "department":
                group["label"] = departments.get(raw)
            else:
                group["label"] = titles.get(result["code"], {}).get(raw)


async def dashboard_data(ctx: RequestContext, code: str) -> dict[str, Any]:
    dashboard = find_dashboard(ctx, code)
    now = datetime.now(UTC)
    results: list[dict[str, Any]] = []
    titles: dict[str, dict[uuid.UUID, str]] = {}
    async with app_role_connection(ctx.engine, ctx.target) as conn:
        for widget in dashboard.widgets:
            if isinstance(widget, m.ReportWidget):
                # 報表 widget 只回引用；資料由前端呼叫報表 API（各自套用報表的 roles 與限制）
                results.append(
                    {
                        "code": widget.code,
                        "type": widget.type,
                        "title": widget.title,
                        "report": widget.report,
                    }
                )
                continue
            et = build_entity_table(ctx.dsl, ctx.target, widget.entity)
            assert et is not None  # noqa: S101 - DSL 驗證已確認實體存在
            base = {
                "code": widget.code,
                "type": widget.type,
                "title": widget.title,
                "entity": widget.entity,
            }
            if isinstance(widget, m.GroupByWidget):
                base.update(await _group_widget(conn, ctx, et, widget, now, titles))
            else:
                base.update(await _scalar_widget(conn, ctx, et, widget, now))
            results.append(base)
    await _fill_labels(ctx, dashboard, results, titles)
    return {
        "code": dashboard.code,
        "name": dashboard.name,
        "generated_at": now.isoformat(),
        "widgets": results,
    }
