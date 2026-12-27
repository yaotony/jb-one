"""實體記錄的查詢與寫入流程（list／get／create／update／delete／history）。

- 應用資料一律在 `app_role_connection` 之內存取；平台表（users、departments）另開
  `runtime_engine.connect()`（在進入應用角色之前或交易結束之後）查名稱與檢查。
- 寫入流程在單一應用交易裡完成：檢查 → 寫入 → `record_history` → 應用事件（`record.created`／
  `updated`／`deleted`，同一個交易寫平台 `event_outbox`，見 `app_events`）；任何 `RuntimeAppError`
  都 rollback。
- 錯誤順序：404 實體 → 403 動作（沒有 read／create）→ 404 記錄（不存在、已刪除、不在讀取範圍，
  三者回應完全相同）→ 403 範圍（update／delete）→ 409 不可編輯 → 422 驗證。
- 沒有底線開頭的 helper（`entity_table`、`require_scopes`、`parse_record_id`、`record_not_found`、
  `fetch_rows`、`lock_row`、`load_for_write`、`build_records`、`platform_checks`、`reference_errors`、
  `unique_errors`、`unique_violation`、`write_history`）是公開介面，給 #84 的 transition 重用。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.sql import ColumnElement

from jb_one_dsl.v1_0 import models as m
from jb_one_runtime import app_events
from jb_one_runtime.app_events import AppEvent, ApprovalRef, RecordRef
from jb_one_runtime.approvals.access import is_approver
from jb_one_runtime.db import app_role_connection
from jb_one_runtime.ddl.sql import index_name
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.records.access import record_allows, scope_condition
from jb_one_runtime.records.context import RequestContext, app_access_denied
from jb_one_runtime.records.query import ListQuery, parse_list_query
from jb_one_runtime.records.serialize import (
    DISPLAY_TYPES,
    changes_payload,
    display_ref_columns,
    record_values,
    to_json,
)
from jb_one_runtime.records.tables import (
    EntityTable,
    FieldSpec,
    build_entity_table,
    history_table,
    is_editable,
)
from jb_one_runtime.records.validation import (
    FieldError,
    default_context,
    unique_groups,
    validate_create,
    validate_update,
    validation_error,
)

_ROW_ACTIONS = ("update", "delete")
_REF_PREFIX = "ref:"
_UNKNOWN_ACTOR = "（已刪除的使用者）"
_RECORD_FIELD = "_record"


# ---- 共用 ----


def _entity_not_found() -> RuntimeAppError:
    return RuntimeAppError(404, ErrorCode.NOT_FOUND, "找不到這個資料類型")


def record_not_found() -> RuntimeAppError:
    return RuntimeAppError(404, ErrorCode.NOT_FOUND, "找不到這筆資料")


def _forbidden(message: str) -> RuntimeAppError:
    return RuntimeAppError(403, ErrorCode.FORBIDDEN, message)


def _target_code(spec: FieldSpec) -> str:
    return spec.field.entity if isinstance(spec.field, m.ReferenceField) else ""


def entity_table(ctx: RequestContext, entity_code: str) -> EntityTable:
    et = build_entity_table(ctx.dsl, ctx.target, entity_code)
    if et is None:
        # 沒有應用角色的人（只可能是核准人）不透露實體是否存在
        raise _entity_not_found() if ctx.has_roles else app_access_denied()
    return et


def _maybe_uuid(record_id: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(record_id)
    except ValueError:
        return None


async def visible_record_conditions(
    conn: AsyncConnection, ctx: RequestContext, et: EntityTable, record_id: str
) -> tuple[uuid.UUID, list[ColumnElement[bool]], dict[str, frozenset[str]]]:
    """明細、異動紀錄、簽核鏈共用的可見性：讀取範圍內，**或**是這筆記錄的核准人（#84）。

    回傳（記錄 id、WHERE 條件、使用者的動作範圍）。錯誤順序和 #83 相同：沒有 read 而且不是核准人
    → 403（沒有應用角色時 `APP_ACCESS_DENIED`）→ id 不合法、不存在、已刪除、不在範圍 → 404。
    """
    scopes = ctx.action_scopes(et.code)
    read = scopes.get("read")
    rid = _maybe_uuid(record_id)
    # API 金鑰不是人，不會是核准人（否則會沿用建立者的核准身分讀到範圍外的記錄）
    approver = (
        rid is not None
        and et.approval is not None
        and not ctx.via_api_key
        and await is_approver(conn, ctx.target, et.code, rid, ctx.user_id)
    )
    if read is None and not approver:
        if not ctx.has_roles:
            raise app_access_denied()
        raise _forbidden("你沒有讀取這個資料類型的權限")
    if rid is None:
        raise record_not_found()
    where: list[ColumnElement[bool]] = [et.col("id") == rid, et.col("deleted_at").is_(None)]
    if not approver and read is not None:
        where.append(scope_condition(et.table, read, ctx))
    return rid, where, scopes


def parse_record_id(record_id: str) -> uuid.UUID:
    """不是合法的 UUID → 404（不是 422，避免透露格式資訊）。"""
    try:
        return uuid.UUID(record_id)
    except ValueError:
        raise record_not_found() from None


def require_scopes(
    ctx: RequestContext, entity_code: str, action: str, message: str
) -> tuple[dict[str, frozenset[str]], frozenset[str]]:
    scopes = ctx.action_scopes(entity_code)
    allowed = scopes.get(action)
    if allowed is None:
        raise _forbidden(message)
    return scopes, allowed


def _select_columns(et: EntityTable) -> list[ColumnElement[Any]]:
    codes = [*et.fields, "id", "state", "created_by", "created_department_id"]
    return [et.col(code) for code in [*codes, "created_at", "updated_at"]]


def _display_joins(
    ctx: RequestContext, et: EntityTable
) -> list[tuple[str, sa.FromClause, EntityTable, str]]:
    """可以 JOIN 出參照名稱的 reference 欄位：（欄位、alias、被參照實體、title 欄位）。

    被參照實體沒有 `title_field`，或使用者對它沒有 read → 不 JOIN（`display` 為 null）。
    """
    joins: list[tuple[str, sa.FromClause, EntityTable, str]] = []
    for code, spec in et.fields.items():
        if spec.type != "reference" or spec.field is None:
            continue
        target_code = _target_code(spec)
        target = build_entity_table(ctx.dsl, ctx.target, target_code) if target_code else None
        title = target.entity.title_field if target else None
        read = ctx.action_scopes(target_code).get("read") if target else None
        if target is None or title is None or read is None:
            continue
        joins.append((code, target.table.alias(f"ref_{code}"), target, title))
    return joins


async def fetch_rows(
    conn: AsyncConnection,
    ctx: RequestContext,
    et: EntityTable,
    where: Sequence[ColumnElement[bool]],
    *,
    order_by: Sequence[ColumnElement[Any]] = (),
    limit: int | None = None,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """記錄（含 reference 的顯示名稱，鍵是 `ref:<欄位>`）；名稱遵守使用者的讀取範圍（D4）。"""
    columns = _select_columns(et)
    source: sa.FromClause = et.table
    for code, alias, target, title in _display_joins(ctx, et):
        read = ctx.action_scopes(target.code)["read"]
        source = sa.join(
            source,
            alias,
            sa.and_(
                alias.c.id == et.col(code),
                alias.c.deleted_at.is_(None),
                scope_condition(alias, read, ctx),
            ),
            isouter=True,
        )
        columns.append(sa.cast(alias.c[title], sa.Text).label(_REF_PREFIX + code))
    stmt = sa.select(*columns).select_from(source).where(*where).order_by(*order_by)
    if limit is not None:
        stmt = stmt.limit(limit).offset(offset)
    return [dict(row._mapping) for row in await conn.execute(stmt)]


async def lock_row(
    conn: AsyncConnection,
    et: EntityTable,
    record_id: uuid.UUID,
    read: frozenset[str],
    ctx: RequestContext,
) -> dict[str, Any] | None:
    """`SELECT ... FOR UPDATE`：條件是 id、`deleted_at IS NULL`、讀取範圍。"""
    stmt = (
        sa.select(*_select_columns(et))
        .where(
            et.col("id") == record_id,
            et.col("deleted_at").is_(None),
            scope_condition(et.table, read, ctx),
        )
        .with_for_update()
    )
    row = (await conn.execute(stmt)).first()
    return dict(row._mapping) if row is not None else None


def _actions(
    ctx: RequestContext, et: EntityTable, row: Mapping[str, Any], scopes: dict[str, frozenset[str]]
) -> list[str]:
    if not is_editable(et, row["state"]):
        return []
    return [
        action
        for action in _ROW_ACTIONS
        if action in scopes and record_allows(row, scopes[action], ctx)
    ]


@dataclass(frozen=True)
class _Names:
    users: dict[uuid.UUID, str]
    departments: dict[uuid.UUID, str]


async def _load_names(
    ctx: RequestContext, et: EntityTable, rows: Sequence[Mapping[str, Any]]
) -> _Names:
    """應用交易結束之後，另外開平台連線批次查 user、department 的名稱。"""
    user_ids: set[uuid.UUID] = set()
    department_ids: set[uuid.UUID] = set()
    for row in rows:
        for code in display_ref_columns(et):
            spec = et.spec(code)
            value = row.get(code)
            if spec is None or value is None:
                continue
            if spec.type == "user":
                user_ids.add(value)
            elif spec.type == "department":
                department_ids.add(value)
    if not user_ids and not department_ids:
        return _Names({}, {})
    async with ctx.identity.session() as ident:
        return _Names(
            await ident.user_names(user_ids),
            await ident.department_names(department_ids),
        )


def _display(et: EntityTable, row: Mapping[str, Any], names: _Names) -> dict[str, str | None]:
    display: dict[str, str | None] = {}
    for code in display_ref_columns(et):
        spec = et.spec(code)
        value = row.get(code)
        if spec is None or value is None:
            display[code] = None
        elif spec.type == "user":
            display[code] = names.users.get(value)
        elif spec.type == "department":
            display[code] = names.departments.get(value)
        else:
            display[code] = row.get(_REF_PREFIX + code)
    return display


async def build_records(
    ctx: RequestContext,
    et: EntityTable,
    rows: Sequence[dict[str, Any]],
    scopes: dict[str, frozenset[str]],
) -> list[dict[str, Any]]:
    names = await _load_names(ctx, et, rows)
    return [
        {
            "id": str(row["id"]),
            "values": record_values(et, row),
            "display": _display(et, row, names),
            "actions": _actions(ctx, et, row, scopes),
        }
        for row in rows
    ]


# ---- 讀取 ----


async def list_records(
    ctx: RequestContext, entity_code: str, query_items: Sequence[tuple[str, str]]
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    et = entity_table(ctx, entity_code)
    scopes, read = require_scopes(ctx, entity_code, "read", "你沒有讀取這個資料類型的權限")
    lq: ListQuery = parse_list_query(query_items, ctx.dsl, et, ctx.role_codes)
    where = [
        et.col("deleted_at").is_(None),
        scope_condition(et.table, read, ctx),
        *lq.conditions,
    ]
    async with app_role_connection(ctx.engine, ctx.target) as conn:
        total = await conn.scalar(sa.select(sa.func.count()).select_from(et.table).where(*where))
        rows = await fetch_rows(
            conn, ctx, et, where, order_by=lq.order_by, limit=lq.page_size, offset=lq.offset
        )
    records = await build_records(ctx, et, rows, scopes)
    return records, {"page": lq.page, "page_size": lq.page_size, "total": int(total or 0)}


async def get_record(ctx: RequestContext, entity_code: str, record_id: str) -> dict[str, Any]:
    et = entity_table(ctx, entity_code)
    async with app_role_connection(ctx.engine, ctx.target) as conn:
        _, where, scopes = await visible_record_conditions(conn, ctx, et, record_id)
        rows = await fetch_rows(conn, ctx, et, where)
    if not rows:
        raise record_not_found()
    return (await build_records(ctx, et, rows, scopes))[0]


# ---- 驗證的資料庫階段 ----


async def platform_checks(
    ctx: RequestContext, et: EntityTable, values: Mapping[str, Any]
) -> list[FieldError]:
    """user／department 欄位：在進入應用角色之前，用平台連線檢查（只對通過型別檢查的值）。"""
    users: dict[str, uuid.UUID] = {}
    departments: dict[str, uuid.UUID] = {}
    for code, value in values.items():
        spec = et.fields.get(code)
        if value is None or spec is None:
            continue
        if spec.type == "user":
            users[code] = value
        elif spec.type == "department":
            departments[code] = value
    if not users and not departments:
        return []
    async with ctx.identity.session() as ident:
        active = await ident.active_user_ids(set(users.values()))
        existing = await ident.existing_department_ids(set(departments.values()))
    errors = [
        FieldError(code, "user_inactive", "找不到這位使用者，或已停用")
        for code, user_id in users.items()
        if user_id not in active
    ]
    errors += [
        FieldError(code, "department_not_found", "找不到這個部門")
        for code, department_id in departments.items()
        if department_id not in existing
    ]
    return errors


async def reference_errors(
    conn: AsyncConnection, ctx: RequestContext, et: EntityTable, values: Mapping[str, Any]
) -> list[FieldError]:
    """reference 的記錄必須存在、未刪除、在使用者對被參照實體的讀取範圍內（D4）。"""
    errors: list[FieldError] = []
    for code, value in values.items():
        spec = et.fields.get(code)
        if value is None or spec is None or spec.type != "reference" or spec.field is None:
            continue
        target_code = _target_code(spec)
        target = build_entity_table(ctx.dsl, ctx.target, target_code)
        read = ctx.action_scopes(target_code).get("read")
        found = False
        if target is not None and read is not None:
            stmt = (
                sa.select(sa.literal(1))
                .select_from(target.table)
                .where(
                    target.col("id") == value,
                    target.col("deleted_at").is_(None),
                    scope_condition(target.table, read, ctx),
                )
                .limit(1)
            )
            found = (await conn.scalar(stmt)) is not None
        if not found:
            errors.append(FieldError(code, "reference_not_found", "找不到這筆資料，或你無權選擇"))
    return errors


async def unique_errors(
    conn: AsyncConnection,
    et: EntityTable,
    merged: Mapping[str, Any],
    touched: set[str],
    exclude_id: uuid.UUID | None,
) -> list[FieldError]:
    """唯一性（`deleted_at IS NULL` 的資料中不可重複；組合中任一欄位是 null 就不檢查）。

    `touched` 是這次寫入有改到的欄位：群組沒有任何欄位被改到就不檢查（舊資料有重複也不擋）。
    """
    errors: list[FieldError] = []
    reported: set[str] = set()
    for group in unique_groups(et.entity):
        if not touched.intersection(group) or any(merged.get(f) is None for f in group):
            continue
        conditions = [et.col(f) == merged[f] for f in group]
        stmt = (
            sa.select(sa.literal(1))
            .select_from(et.table)
            .where(et.col("deleted_at").is_(None), *conditions)
            .limit(1)
        )
        if exclude_id is not None:
            stmt = stmt.where(et.col("id") != exclude_id)
        if (await conn.scalar(stmt)) is None:
            continue
        for field in group:
            if field not in reported:
                reported.add(field)
                errors.append(FieldError(field, "unique", "這個值已經有人使用"))
    return errors


def unique_violation(et: EntityTable, exc: IntegrityError) -> RuntimeAppError | None:
    """並行寫入時資料庫的唯一索引擋下 → 422 `unique`；欄位從索引名稱對回去，對不到用 `_record`。"""
    cause = getattr(exc.orig, "__cause__", None) or exc.orig
    if getattr(cause, "sqlstate", None) != "23505":
        return None
    names: dict[str, tuple[str, ...]] = {}
    for field in et.entity.fields:
        if field.unique:
            names[index_name(et.code, [field.code], True, prefix="ux")] = (field.code,)
    for index in et.entity.indexes:
        if index.unique:
            names[index_name(et.code, index.fields, True)] = tuple(index.fields)
    fields = names.get(str(getattr(cause, "constraint_name", "")), (_RECORD_FIELD,))
    return validation_error([FieldError(field, "unique", "這個值已經有人使用") for field in fields])


async def write_history(
    conn: AsyncConnection,
    ctx: RequestContext,
    et: EntityTable,
    record_id: uuid.UUID,
    *,
    action: str,
    from_state: str | None,
    to_state: str | None,
    changes: dict[str, Any],
    comment: str | None = None,
    transition: str | None = None,
    step_code: str | None = None,
) -> None:
    history = history_table(ctx.target)
    if comment is None and ctx.api_key is not None:
        comment = f"經由{ctx.api_key.label}"
    await conn.execute(
        sa.insert(history).values(
            entity=et.code,
            record_id=record_id,
            action=action,
            actor_id=ctx.user_id,
            from_state=from_state,
            to_state=to_state,
            changes=changes,
            comment=comment,
            transition=transition,
            step_code=step_code,
        )
    )


async def emit_record_event(
    conn: AsyncConnection,
    ctx: RequestContext,
    et: EntityTable,
    kind: str,
    row: Mapping[str, Any],
    **extra: Any,
) -> None:
    """資料異動事件（申請人＝記錄的建立者；狀態放記錄目前的 `state`）。"""
    source = ctx.event_source
    title_field = et.entity.title_field
    record = RecordRef(
        entity=et.entity,
        approval=et.approval,
        record_id=row["id"],
        title=row.get(title_field) if title_field else None,
        applicant_id=row.get("created_by"),
    )
    state = row.get("state")
    info = ApprovalRef(
        from_state=None if kind == app_events.RECORD_CREATED else state,
        to_state=None if kind == app_events.RECORD_DELETED else state,
    )
    payload = app_events.payload(source, record, info, **extra)
    await app_events.emit(conn, source, [AppEvent(kind, payload, datetime.now(UTC), ctx.user_id)])


# ---- 寫入 ----


async def create_record(ctx: RequestContext, entity_code: str, body: Any) -> dict[str, Any]:
    et = entity_table(ctx, entity_code)
    scopes, _ = require_scopes(ctx, entity_code, "create", "你沒有新增這個資料類型的權限")
    values, errors = validate_create(
        et.entity, body, default_context(ctx.user_id, ctx.department_id)
    )
    errors += await platform_checks(ctx, et, values)
    state = et.approval.initial_state if et.approval else None
    async with app_role_connection(ctx.engine, ctx.target) as conn:
        touched = {code for code, value in values.items() if value is not None}
        errors += await reference_errors(conn, ctx, et, values)
        errors += await unique_errors(conn, et, values, touched, None)
        if errors:
            raise validation_error(errors)
        row_values: dict[str, Any] = {
            code: value for code, value in values.items() if value is not None
        }
        row_values.update(
            created_by=ctx.user_id, created_department_id=ctx.department_id, state=state
        )
        try:
            new_id = await conn.scalar(
                sa.insert(et.table).values(row_values).returning(et.col("id"))
            )
        except IntegrityError as exc:
            mapped = unique_violation(et, exc)
            if mapped is None:
                raise
            raise mapped from None
        assert isinstance(new_id, uuid.UUID)  # noqa: S101 - RETURNING id 一定有值
        await write_history(
            conn,
            ctx,
            et,
            new_id,
            action="create",
            from_state=None,
            to_state=state,
            changes=changes_payload(
                et, {code: (None, value) for code, value in values.items() if value is not None}
            ),
        )
        # 建立者即使沒有 read 權限，仍回傳剛建立的記錄（所以這裡不加讀取範圍條件）
        rows = await fetch_rows(conn, ctx, et, [et.col("id") == new_id])
        await emit_record_event(conn, ctx, et, app_events.RECORD_CREATED, rows[0])
    return (await build_records(ctx, et, rows, scopes))[0]


async def load_for_write(
    conn: AsyncConnection,
    ctx: RequestContext,
    et: EntityTable,
    record_id: uuid.UUID,
    read: frozenset[str],
    scopes: dict[str, frozenset[str]],
    action: str,
) -> dict[str, Any]:
    """read 範圍內（否則 404）→ 該動作範圍內（否則 403）→ editable（否則 409）。"""
    row = await lock_row(conn, et, record_id, read, ctx)
    if row is None:
        raise record_not_found()
    action_scope = scopes.get(action)
    if action_scope is None or not record_allows(row, action_scope, ctx):
        verb = "修改" if action == "update" else "刪除"
        raise _forbidden(f"你沒有{verb}這筆資料的權限")
    if not is_editable(et, row["state"]):
        raise RuntimeAppError(
            409, ErrorCode.RECORD_NOT_EDITABLE, "這筆資料目前的狀態不能修改或刪除"
        )
    return row


async def update_record(
    ctx: RequestContext, entity_code: str, record_id: str, body: Any
) -> dict[str, Any]:
    et = entity_table(ctx, entity_code)
    scopes, read = require_scopes(ctx, entity_code, "read", "你沒有讀取這個資料類型的權限")
    rid = parse_record_id(record_id)
    values, errors = validate_update(et.entity, body)
    errors += await platform_checks(ctx, et, values)
    failed = {error.field for error in errors}
    async with app_role_connection(ctx.engine, ctx.target) as conn:
        row = await load_for_write(conn, ctx, et, rid, read, scopes, "update")
        changes = {
            code: (row[code], value)
            for code, value in values.items()
            if code not in failed and row[code] != value
        }
        merged = {
            **{code: row[code] for code in et.fields},
            **{c: v for c, (_, v) in changes.items()},
        }
        changed_values = {code: new for code, (_, new) in changes.items()}
        errors += await reference_errors(conn, ctx, et, changed_values)
        errors += await unique_errors(conn, et, merged, set(changes), rid)
        if errors:
            raise validation_error(errors)
        if changes:
            try:
                await conn.execute(
                    sa.update(et.table)
                    .where(et.col("id") == rid)
                    .values({**changed_values, "updated_at": sa.func.now()})
                )
            except IntegrityError as exc:
                mapped = unique_violation(et, exc)
                if mapped is None:
                    raise
                raise mapped from None
            await write_history(
                conn,
                ctx,
                et,
                rid,
                action="update",
                from_state=row["state"],
                to_state=row["state"],
                changes=changes_payload(et, changes),
            )
        rows = await fetch_rows(conn, ctx, et, [et.col("id") == rid])
        if changes:
            await emit_record_event(
                conn,
                ctx,
                et,
                app_events.RECORD_UPDATED,
                rows[0],
                changed_fields=[code for code in et.fields if code in changes],
            )
    return (await build_records(ctx, et, rows, scopes))[0]


async def delete_record(ctx: RequestContext, entity_code: str, record_id: str) -> dict[str, Any]:
    et = entity_table(ctx, entity_code)
    scopes, read = require_scopes(ctx, entity_code, "read", "你沒有讀取這個資料類型的權限")
    rid = parse_record_id(record_id)
    async with app_role_connection(ctx.engine, ctx.target) as conn:
        row = await load_for_write(conn, ctx, et, rid, read, scopes, "delete")
        deleted_at: Any = None
        if et.entity.soft_delete:
            deleted_at = await conn.scalar(
                sa.update(et.table)
                .where(et.col("id") == rid)
                .values(deleted_at=sa.func.now(), updated_at=sa.func.now())
                .returning(et.col("deleted_at"))
            )
        else:  # D11：硬刪除，`record_history` 照寫
            await conn.execute(sa.delete(et.table).where(et.col("id") == rid))
        await write_history(
            conn,
            ctx,
            et,
            rid,
            action="delete",
            from_state=row["state"],
            to_state=None,
            changes={},
        )
        await emit_record_event(conn, ctx, et, app_events.RECORD_DELETED, row)
    return {"id": str(rid), "deleted_at": to_json(et.system["deleted_at"], deleted_at)}


# ---- 異動紀錄 ----


async def _reference_titles(
    conn: AsyncConnection,
    ctx: RequestContext,
    et: EntityTable,
    wanted: Mapping[str, set[uuid.UUID]],
) -> dict[str, dict[uuid.UUID, str]]:
    """reference 欄位 → {被參照記錄 id: 顯示名稱}；範圍外、已刪除、沒有 read 的查不到（D4）。"""
    result: dict[str, dict[uuid.UUID, str]] = {}
    for code, ids in wanted.items():
        spec = et.fields.get(code)
        target_code = _target_code(spec) if spec else ""
        target = build_entity_table(ctx.dsl, ctx.target, target_code)
        read = ctx.action_scopes(target_code).get("read")
        title = target.entity.title_field if target else None
        if target is None or read is None or title is None or not ids:
            continue
        stmt = sa.select(
            target.col("id").label("id"), sa.cast(target.col(title), sa.Text).label("title")
        ).where(
            target.col("id").in_(ids),
            target.col("deleted_at").is_(None),
            scope_condition(target.table, read, ctx),
        )
        result[code] = {row.id: row.title for row in await conn.execute(stmt)}
    return result


def _as_uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(value) if isinstance(value, str) else None
    except ValueError:
        return None


async def record_history(
    ctx: RequestContext, entity_code: str, record_id: str
) -> list[dict[str, Any]]:
    et = entity_table(ctx, entity_code)
    history = history_table(ctx.target)
    async with app_role_connection(ctx.engine, ctx.target) as conn:
        rid, where, _ = await visible_record_conditions(conn, ctx, et, record_id)
        visible = await conn.scalar(sa.select(et.col("id")).where(*where))
        if visible is None:
            raise record_not_found()
        stmt = (
            sa.select(
                history.c.id,
                history.c.action,
                history.c.actor_id,
                history.c.from_state,
                history.c.to_state,
                history.c.changes,
                history.c.comment,
                history.c.created_at,
                history.c.transition,
                history.c.step_code,
            )
            .where(history.c.entity == et.code, history.c.record_id == rid)
            .order_by(history.c.created_at, history.c.id)
        )
        entries = [dict(row._mapping) for row in await conn.execute(stmt)]
        wanted: dict[str, set[uuid.UUID]] = {}
        for entry in entries:
            for code, change in _change_items(et, entry["changes"]):
                spec = et.fields.get(code)
                if spec is not None and spec.type == "reference":
                    for side in (change.get("from"), change.get("to")):
                        if (parsed := _as_uuid(side)) is not None:
                            wanted.setdefault(code, set()).add(parsed)
        titles = await _reference_titles(conn, ctx, et, wanted)

    user_ids = {e["actor_id"] for e in entries if e["actor_id"] is not None}
    department_ids: set[uuid.UUID] = set()
    for entry in entries:
        for code, change in _change_items(et, entry["changes"]):
            spec = et.fields.get(code)
            if spec is None or spec.type not in {"user", "department"}:
                continue
            bucket = user_ids if spec.type == "user" else department_ids
            bucket.update(p for p in map(_as_uuid, (change.get("from"), change.get("to"))) if p)
    async with ctx.identity.session() as ident:
        user_map = await ident.user_names(user_ids)
        department_map = await ident.department_names(department_ids)

    def lookup(code: str, value: Any) -> str | None:
        spec = et.fields.get(code)
        parsed = _as_uuid(value)
        if spec is None or parsed is None or spec.type not in DISPLAY_TYPES:
            return None
        if spec.type == "user":
            return user_map.get(parsed)
        if spec.type == "department":
            return department_map.get(parsed)
        return titles.get(code, {}).get(parsed)

    return [
        {
            "id": entry["id"],
            "action": entry["action"],
            "actor": {
                "id": str(entry["actor_id"]),
                "name": user_map.get(entry["actor_id"], _UNKNOWN_ACTOR),
            }
            if entry["actor_id"] is not None
            else None,
            "from_state": entry["from_state"],
            "to_state": entry["to_state"],
            "changes": [
                {
                    "field": code,
                    "from": change.get("from"),
                    "to": change.get("to"),
                    "from_display": lookup(code, change.get("from")),
                    "to_display": lookup(code, change.get("to")),
                }
                for code, change in _change_items(et, entry["changes"])
            ],
            "comment": entry["comment"],
            "transition": _transition_ref(et, entry["transition"]),
            "step": _step_ref(et, entry["transition"], entry["step_code"]),
            "created_at": to_json(et.system["created_at"], entry["created_at"]),
        }
        for entry in entries
    ]


def _transition_ref(et: EntityTable, code: str | None) -> dict[str, str] | None:
    """`{code, name}`；DSL 已經沒有這個 transition 時名稱用代碼。"""
    if code is None:
        return None
    found = next(
        (t for t in (et.approval.transitions if et.approval else []) if t.code == code), None
    )
    return {"code": code, "name": found.name if found else code}


def _step_ref(et: EntityTable, transition: str | None, code: str | None) -> dict[str, str] | None:
    if code is None:
        return None
    found = next(
        (
            step
            for t in (et.approval.transitions if et.approval else [])
            if t.code == transition
            for step in t.steps
            if step.code == code
        ),
        None,
    )
    return {"code": code, "name": found.name if found else code}


def _change_items(et: EntityTable, changes: Any) -> list[tuple[str, dict[str, Any]]]:
    """`changes` 的 `(欄位, {from, to})`：依 DSL 欄位順序，其餘（已從 DSL 移除的欄位）排在後面。"""
    if not isinstance(changes, dict):
        return []
    items = {k: v for k, v in changes.items() if isinstance(v, dict)}
    declared = [code for code in et.fields if code in items]
    others = sorted(code for code in items if code not in et.fields)
    return [(code, items[code]) for code in [*declared, *others]]
