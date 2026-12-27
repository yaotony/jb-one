"""簽核引擎（ADR-0011）：執行 transition、核准、退回。每個請求在**一個應用交易**內完成。

**執行 transition**（`run_transition`）的順序：

1. 404 實體不存在、實體沒有簽核流程或沒有這個 transition（「找不到這個動作」）。
2. 403 沒有 read；404 記錄不存在、已刪除、不在讀取範圍（同 #83）。
3. 403 使用者沒有 transition 的 `roles` 裡的角色，或記錄不在這些角色的讀取範圍內。
4. 409 `INVALID_TRANSITION`：已有進行中的簽核、目前狀態不在 `from`、`condition` 不成立。
5. 422 `VALIDATION_ERROR`：body 格式、`values` 只能是 transition 的 `fields`（其他自訂欄位
   `not_allowed`）、欄位驗證、`fields[].required`（執行後必須有值）、`require_comment`。
6. 422 `APPROVER_UNRESOLVED`：有簽核步驟時，送出當下解析核准人；任何一群解析不到人。
7. 寫入：欄位與 `set_fields`、`state`、`approval_instances`／`approval_steps`、`record_history`、
   `outbox`。所有步驟的條件都不成立時，簽核直接完成，記錄進入 `to`。

**核准／退回**（`decide`）：記錄必須有進行中的簽核（否則 409），使用者在目前這一關有自己的列
（否則 403），而且還是 `pending`（否則 409）。退回必填意見。同一位核准人若同時在這一關的多個群，
一次決定套用到他所有的群。`all` 模式下，其他還沒簽的群若所有核准人都已停用，核准回 409
`APPROVER_INACTIVE`（這一關不可能全部同意，請退回讓申請人重新送出，送出時會重新解析核准人）。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.approvals import outbox, resolver
from jb_one_runtime.approvals.access import is_approver
from jb_one_runtime.approvals.tables import (
    APPROVED,
    CANCELLED,
    IN_PROGRESS,
    PENDING,
    REJECTED,
    SKIPPED,
    WAITING,
    instances_table,
    steps_table,
)
from jb_one_runtime.approvals.view import (
    current_state,
    load_approvals,
    render_approvals,
    step_status,
    transition_scopes,
)
from jb_one_runtime.db import app_role_connection
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.records import directory
from jb_one_runtime.records.access import action_scopes, record_allows
from jb_one_runtime.records.conditions import evaluate
from jb_one_runtime.records.context import RequestContext, app_access_denied
from jb_one_runtime.records.serialize import changes_payload
from jb_one_runtime.records.service import (
    build_records,
    entity_table,
    fetch_rows,
    lock_row,
    platform_checks,
    record_not_found,
    reference_errors,
    unique_errors,
    unique_violation,
    visible_record_conditions,
    write_history,
)
from jb_one_runtime.records.tables import PROTECTED_FIELDS, EntityTable
from jb_one_runtime.records.validation import (
    FieldError,
    default_context,
    source_value,
    validate_update,
    validation_error,
)

MAX_COMMENT_LENGTH = 2000
_ECHO = 100
_SYSTEM_FIELD_NAMES = {"created_by": "建立者", "created_department_id": "申請部門"}
Decision = Literal["approve", "reject"]


# ---- 共用 ----


def _not_found_action() -> RuntimeAppError:
    return RuntimeAppError(404, ErrorCode.NOT_FOUND, "找不到這個動作")


def _invalid(message: str, details: list[Any] | None = None) -> RuntimeAppError:
    return RuntimeAppError(409, ErrorCode.INVALID_TRANSITION, message, details)


def _forbidden(message: str) -> RuntimeAppError:
    return RuntimeAppError(403, ErrorCode.FORBIDDEN, message)


def _state_name(et: EntityTable, code: str | None) -> str:
    if code is None or et.approval is None:
        return "（無）"
    return next((s.name for s in et.approval.states if s.code == code), code)


def _is_final(et: EntityTable, code: str | None) -> bool:
    return et.approval is not None and any(s.code == code and s.final for s in et.approval.states)


def _title(et: EntityTable, row: Mapping[str, Any]) -> Any:
    title_field = et.entity.title_field
    return row.get(title_field) if title_field else None


@dataclass(frozen=True)
class _Body:
    comment: str | None
    values: dict[str, Any]
    errors: list[FieldError]


def _parse_body(body: Any, *, allow_values: bool) -> _Body:
    if not isinstance(body, dict):
        return _Body(None, {}, [FieldError("_record", "invalid_type", "請求內容必須是 JSON 物件")])
    errors: list[FieldError] = []
    for key in body:
        if key == "comment" or (key == "values" and allow_values):
            continue
        if key == "values":
            errors.append(FieldError("values", "not_allowed", "簽核時不能修改欄位"))
        else:
            errors.append(FieldError(key[:_ECHO], "unknown_field", "沒有這個欄位"))
    comment: str | None = None
    raw_comment = body.get("comment")
    if raw_comment is not None:
        if not isinstance(raw_comment, str):
            errors.append(FieldError("comment", "invalid_type", "必須是文字"))
        elif "\x00" in raw_comment:
            errors.append(FieldError("comment", "invalid_type", "不可包含 NUL 字元"))
        elif len(raw_comment) > MAX_COMMENT_LENGTH:
            errors.append(
                FieldError("comment", "too_long", f"長度不可超過 {MAX_COMMENT_LENGTH} 個字")
            )
        elif raw_comment.strip():
            comment = raw_comment
    values: dict[str, Any] = {}
    raw_values = body.get("values") if allow_values else None
    if raw_values is not None:
        if isinstance(raw_values, dict):
            values = raw_values
        else:
            errors.append(FieldError("values", "invalid_type", "必須是 JSON 物件"))
    return _Body(comment, values, errors)


def _transition_values(
    et: EntityTable, transition: m.Transition, raw: Mapping[str, Any]
) -> tuple[dict[str, Any], list[FieldError]]:
    """body 的 `values` 只能是 transition 的 `fields`；回傳（轉好型別的值，錯誤）。"""
    allowed = {f.field for f in transition.fields}
    errors: list[FieldError] = []
    subset: dict[str, Any] = {}
    for key, value in raw.items():
        if key in allowed:
            subset[key] = value
        elif key in PROTECTED_FIELDS:
            errors.append(FieldError(key[:_ECHO], "not_allowed", "這個欄位由系統管理，不可以修改"))
        elif key in et.fields:
            errors.append(FieldError(key, "not_allowed", "這個動作不能修改這個欄位"))
        else:
            errors.append(FieldError(key[:_ECHO], "unknown_field", "沒有這個欄位"))
    values, more = validate_update(et.entity, subset)
    return values, errors + more


def _set_values(
    ctx: RequestContext, et: EntityTable, transition: m.Transition
) -> tuple[dict[str, Any], list[FieldError]]:
    dctx = default_context(ctx.user_id, ctx.department_id)
    raw = {setter.field: source_value(setter.source, dctx) for setter in transition.set_fields}
    return validate_update(et.entity, raw)


async def _active_instance(
    conn: AsyncConnection, ctx: RequestContext, et: EntityTable, record_id: uuid.UUID
) -> dict[str, Any] | None:
    instances = instances_table(ctx.target)
    row = (
        await conn.execute(
            sa.select(instances)
            .where(
                instances.c.entity == et.code,
                instances.c.record_id == record_id,
                instances.c.status == IN_PROGRESS,
            )
            .with_for_update()
        )
    ).first()
    return dict(row._mapping) if row is not None else None


async def _result(
    conn: AsyncConnection, ctx: RequestContext, et: EntityTable, record_id: uuid.UUID, now: datetime
) -> tuple[dict[str, Any], Any]:
    """寫入後的記錄（不加讀取範圍：核准人或發動者不一定看得到）與簽核鏈資料。"""
    rows = await fetch_rows(conn, ctx, et, [et.col("id") == record_id])
    data = await load_approvals(conn, ctx, et, rows[0], now)
    return rows[0], data


async def _respond(
    ctx: RequestContext, et: EntityTable, row: dict[str, Any], data: Any
) -> dict[str, Any]:
    scopes = action_scopes(ctx.dsl, et.code, ctx.role_codes)
    record = (await build_records(ctx, et, [row], scopes))[0]
    return {"record": record, "approvals": await render_approvals(ctx, et, data)}


# ---- 執行 transition ----


@dataclass(frozen=True)
class _ResolvedStep:
    seq: int
    step: m.ApprovalStep
    groups: list[tuple[str, list[uuid.UUID]]]  # (approver type, 使用者)


async def _resolve_steps(
    ctx: RequestContext,
    et: EntityTable,
    transition: m.Transition,
    merged: Mapping[str, Any],
    now: datetime,
) -> list[_ResolvedStep]:
    """條件成立的步驟，各群解析成使用者；任何一群解析不到 → 422 `APPROVER_UNRESOLVED`。"""
    field_names = {f.code: f.name for f in et.entity.fields} | _SYSTEM_FIELD_NAMES
    resolved: list[_ResolvedStep] = []
    problems: list[resolver.ApproverProblem] = []
    async with ctx.engine.connect() as platform:
        for seq, step in enumerate(transition.steps):
            if not evaluate(et, step.condition, merged, now):
                continue
            groups: list[tuple[str, list[uuid.UUID]]] = []
            for index, approver in enumerate(step.approvers):
                users, problem = await resolver.resolve_group(
                    platform,
                    dsl=ctx.dsl,
                    application_id=ctx.entry.application_id,
                    approver=approver,
                    record=merged,
                    requester=ctx.user_id,
                    field_names=field_names,
                )
                if problem is not None:
                    problems.append(
                        resolver.ApproverProblem(step.code, index, approver.type, problem)
                    )
                groups.append((approver.type, list(dict.fromkeys(users))))
            resolved.append(_ResolvedStep(seq, step, groups))
    if problems:
        message = "；".join(f"「{_step_name(transition, p.step)}」{p.message}" for p in problems)
        raise RuntimeAppError(
            422,
            ErrorCode.APPROVER_UNRESOLVED,
            f"找不到核准人：{message}",
            [problem.as_detail() for problem in problems],
        )
    return resolved


def _step_name(transition: m.Transition, code: str) -> str:
    return next((s.name for s in transition.steps if s.code == code), code)


async def run_transition(
    ctx: RequestContext, entity_code: str, record_id: str, transition_code: str, body: Any
) -> dict[str, Any]:
    et = entity_table(ctx, entity_code)
    transition = next(
        (t for t in (et.approval.transitions if et.approval else []) if t.code == transition_code),
        None,
    )
    if transition is None or et.approval is None:
        raise _not_found_action()
    scopes = action_scopes(ctx.dsl, et.code, ctx.role_codes)
    read = scopes.get("read")
    if read is None:
        raise _forbidden("你沒有讀取這個資料類型的權限")
    try:
        rid = uuid.UUID(record_id)
    except ValueError:
        raise record_not_found() from None

    parsed = _parse_body(body, allow_values=True)
    values, value_errors = _transition_values(et, transition, parsed.values)
    errors = parsed.errors + value_errors
    errors += await platform_checks(ctx, et, values)
    failed = {error.field for error in errors}
    now = datetime.now(UTC)

    async with app_role_connection(ctx.engine, ctx.target) as conn:
        row = await lock_row(conn, et, rid, read, ctx)
        if row is None:
            raise record_not_found()
        role_scopes = transition_scopes(ctx.dsl, et, transition, ctx.role_codes)
        if role_scopes is None or not record_allows(row, role_scopes, ctx):
            raise _forbidden(f"你沒有執行「{transition.name}」的權限")
        if await _active_instance(conn, ctx, et, rid) is not None:
            raise _invalid("這筆資料正在簽核中，不能執行這個動作")
        state = current_state(et, row)
        if state not in transition.from_:
            raise _invalid(f"目前的狀態「{_state_name(et, state)}」不能執行「{transition.name}」")
        if not evaluate(et, transition.condition, row, now):
            raise _invalid(f"這筆資料不符合執行「{transition.name}」的條件")

        set_values, set_errors = _set_values(ctx, et, transition)
        errors += set_errors
        changes = {
            code: (row[code], value)
            for code, value in values.items()
            if code not in failed and row[code] != value
        }
        merged: dict[str, Any] = {**row, **{c: new for c, (_, new) in changes.items()}}
        for tfield in transition.fields:
            if tfield.required and merged.get(tfield.field) is None and tfield.field not in failed:
                errors.append(FieldError(tfield.field, "required", "這個欄位必填"))
        if transition.require_comment and parsed.comment is None and "comment" not in failed:
            errors.append(FieldError("comment", "required", "請填寫意見"))
        for code, value in set_values.items():
            if row[code] != value:
                changes[code] = (row[code], value)
            else:
                changes.pop(code, None)
            merged[code] = value
        changed_values = {code: new for code, (_, new) in changes.items()}
        errors += await reference_errors(
            conn, ctx, et, {c: v for c, v in changed_values.items() if c in values}
        )
        errors += await unique_errors(
            conn, et, {c: merged[c] for c in et.fields}, set(changes), rid
        )
        if errors:
            raise validation_error(errors)

        resolved = (
            await _resolve_steps(ctx, et, transition, merged, now) if transition.steps else []
        )
        first = resolved[0] if resolved else None
        new_state = first.step.state if first is not None else transition.to

        try:
            await conn.execute(
                sa.update(et.table)
                .where(et.col("id") == rid)
                .values({**changed_values, "state": new_state, "updated_at": sa.func.now()})
            )
        except IntegrityError as exc:
            mapped = unique_violation(et, exc)
            if mapped is None:
                raise
            raise mapped from None

        instance_id: uuid.UUID | None = None
        if transition.steps:
            instance_id = await _create_instance(
                conn, ctx, et, rid, transition, resolved, from_state=state, now=now
            )
        await write_history(
            conn,
            ctx,
            et,
            rid,
            action="submit" if transition.steps else "transition",
            from_state=state,
            to_state=new_state,
            changes=changes_payload(et, changes),
            comment=parsed.comment,
            transition=transition.code,
        )
        base = {
            "app_code": ctx.app_code,
            "environment": ctx.target.environment,
            "entity": et.code,
            "record_id": rid,
            "title": _title(et, merged),
            "transition": transition.code,
            "from_state": state,
            "to_state": new_state,
            "actor_id": ctx.user_id,
            "occurred_at": now,
            "instance_id": instance_id,
        }
        events: list[tuple[str, dict[str, Any]]] = []
        if transition.steps:
            approvers = (
                {u for _, users in first.groups for u in users} if first is not None else set()
            )
            events.append(
                (
                    "record.submitted",
                    outbox.event_payload(
                        **base,
                        step=first.step.code if first else None,
                        next_approver_ids=approvers,
                    ),
                )
            )
            if first is None:
                events.append(("approval.completed", outbox.event_payload(**base)))
        else:
            events.append(("record.transitioned", outbox.event_payload(**base)))
        if new_state != state and _is_final(et, new_state):
            events.append(("record.closed", outbox.event_payload(**base)))
        await outbox.emit(conn, ctx.target, events)
        result_row, data = await _result(conn, ctx, et, rid, now)
    return await _respond(ctx, et, result_row, data)


async def _create_instance(
    conn: AsyncConnection,
    ctx: RequestContext,
    et: EntityTable,
    record_id: uuid.UUID,
    transition: m.Transition,
    resolved: Sequence[_ResolvedStep],
    *,
    from_state: str | None,
    now: datetime,
) -> uuid.UUID:
    instances = instances_table(ctx.target)
    done = not resolved
    instance_id = await conn.scalar(
        sa.insert(instances)
        .values(
            entity=et.code,
            record_id=record_id,
            transition=transition.code,
            status=APPROVED if done else IN_PROGRESS,
            current_step=resolved[0].seq if resolved else 0,
            requested_by=ctx.user_id,
            requested_department_id=ctx.department_id,
            completed_at=now if done else None,
            from_state=from_state,
            target_state=transition.to,
            reject_to=transition.reject_to,
        )
        .returning(instances.c.id)
    )
    assert isinstance(instance_id, uuid.UUID)  # noqa: S101 - RETURNING id 一定有值
    rows: list[dict[str, Any]] = []
    for position, item in enumerate(resolved):
        active = position == 0
        for group, (approver_type, users) in enumerate(item.groups):
            rows += [
                {
                    "instance_id": instance_id,
                    "step_code": item.step.code,
                    "seq": item.seq,
                    "mode": item.step.mode,
                    "approver_user_id": user,
                    "status": PENDING if active else WAITING,
                    "step_name": item.step.name,
                    "step_state": item.step.state,
                    "approver_group": group,
                    "approver_type": approver_type,
                    "activated_at": now if active else None,
                }
                for user in users
            ]
    if rows:
        await conn.execute(sa.insert(steps_table(ctx.target)), rows)
    return instance_id


# ---- 核准、退回 ----


async def decide(
    ctx: RequestContext, entity_code: str, record_id: str, decision: Decision, body: Any
) -> dict[str, Any]:
    et = entity_table(ctx, entity_code)
    if et.approval is None:
        raise RuntimeAppError(404, ErrorCode.NOT_FOUND, "這個資料類型沒有簽核流程")
    try:
        rid = uuid.UUID(record_id)
    except ValueError:
        raise (record_not_found() if ctx.has_roles else app_access_denied()) from None
    parsed = _parse_body(body, allow_values=False)
    now = datetime.now(UTC)
    read = action_scopes(ctx.dsl, et.code, ctx.role_codes).get("read")

    async with app_role_connection(ctx.engine, ctx.target) as conn:
        approver = await is_approver(conn, ctx.target, et.code, rid, ctx.user_id)
        if not approver and not ctx.has_roles:
            raise app_access_denied()
        if read is None and not approver:
            raise _forbidden("你沒有讀取這個資料類型的權限")
        row = await lock_row(conn, et, rid, frozenset({"all"}), ctx)
        if row is None or (not approver and not record_allows(row, read or frozenset(), ctx)):
            raise record_not_found()
        instance = await _active_instance(conn, ctx, et, rid)
        if instance is None:
            raise _invalid("這筆資料目前沒有進行中的簽核")
        steps_t = steps_table(ctx.target)
        step_rows = [
            dict(r._mapping)
            for r in await conn.execute(
                sa.select(steps_t)
                .where(steps_t.c.instance_id == instance["id"])
                .order_by(steps_t.c.seq, steps_t.c.approver_group)
                .with_for_update()
            )
        ]
        current = [s for s in step_rows if s["seq"] == instance["current_step"]]
        mine = [s for s in current if s["approver_user_id"] == ctx.user_id]
        if not mine:
            raise _forbidden("你不是這一關的核准人")
        if not any(s["status"] == PENDING for s in mine):
            raise _invalid("這一關你已經簽核過，或已經不需要你簽核")
        errors = list(parsed.errors)
        if (
            decision == "reject"
            and parsed.comment is None
            and "comment" not in {e.field for e in errors}
        ):
            errors.append(FieldError("comment", "required", "退回必須填寫意見"))
        if errors:
            raise validation_error(errors)

        outcome = _apply_decision(current, ctx.user_id, decision)
        if decision == "approve" and not outcome.step_done and current[0]["mode"] == "all":
            await _ensure_groups_reachable(ctx, current, outcome)

        step_state = current[0]["step_state"]
        state = current_state(et, row)
        new_state = state
        next_approvers: set[uuid.UUID] = set()
        instance_status = IN_PROGRESS
        next_seq: int | None = None
        updates: dict[uuid.UUID, str] = dict(outcome.updates)
        if outcome.step_done and decision == "approve":
            later = sorted({s["seq"] for s in step_rows if s["seq"] > instance["current_step"]})
            if later:
                next_seq = later[0]
                upcoming = [s for s in step_rows if s["seq"] == next_seq]
                next_approvers = {s["approver_user_id"] for s in upcoming}
                new_state = upcoming[0]["step_state"]
            else:
                instance_status = APPROVED
                new_state = instance["target_state"] or state
        elif outcome.step_done:  # 退回
            instance_status = REJECTED
            new_state = instance["reject_to"] or (
                et.approval.initial_state if et.approval else state
            )
            for s in step_rows:
                if s["status"] in (PENDING, WAITING) and s["id"] not in updates:
                    updates[s["id"]] = CANCELLED

        await _write_step_updates(conn, ctx, updates, ctx.user_id, parsed.comment, now)
        if next_seq is not None:
            await conn.execute(
                sa.update(steps_t)
                .where(steps_t.c.instance_id == instance["id"], steps_t.c.seq == next_seq)
                .values(status=PENDING, activated_at=now)
            )
        instances_t = instances_table(ctx.target)
        await conn.execute(
            sa.update(instances_t)
            .where(instances_t.c.id == instance["id"])
            .values(
                status=instance_status,
                current_step=next_seq if next_seq is not None else instance["current_step"],
                completed_at=now if instance_status != IN_PROGRESS else None,
            )
        )
        if new_state != state:
            await conn.execute(
                sa.update(et.table)
                .where(et.col("id") == rid)
                .values(state=new_state, updated_at=sa.func.now())
            )
        await write_history(
            conn,
            ctx,
            et,
            rid,
            action=decision,
            from_state=state or step_state,
            to_state=new_state,
            changes={},
            comment=parsed.comment,
            transition=instance["transition"],
            step_code=current[0]["step_code"],
        )
        base = {
            "app_code": ctx.app_code,
            "environment": ctx.target.environment,
            "entity": et.code,
            "record_id": rid,
            "title": _title(et, row),
            "transition": instance["transition"],
            "from_state": state,
            "to_state": new_state,
            "actor_id": ctx.user_id,
            "occurred_at": now,
            "instance_id": instance["id"],
            "step": current[0]["step_code"],
        }
        events: list[tuple[str, dict[str, Any]]] = []
        if decision == "approve":
            events.append(
                (
                    "approval.approved",
                    outbox.event_payload(
                        **base, step_completed=outcome.step_done, next_approver_ids=next_approvers
                    ),
                )
            )
            if instance_status == APPROVED:
                events.append(("approval.completed", outbox.event_payload(**base)))
        else:
            events.append(
                (
                    "approval.rejected",
                    outbox.event_payload(
                        **base,
                        step_rejected=outcome.step_done,
                        requested_by=instance["requested_by"],
                    ),
                )
            )
        if new_state != state and _is_final(et, new_state):
            events.append(("record.closed", outbox.event_payload(**base)))
        await outbox.emit(conn, ctx.target, _stringify(events))
        result_row, data = await _result(conn, ctx, et, rid, now)
    return await _respond(ctx, et, result_row, data)


def _stringify(events: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    """payload 裡單一的 uuid（例如 `requested_by`）轉成字串，JSONB 才存得進去。"""
    return [
        (kind, {k: str(v) if isinstance(v, uuid.UUID) else v for k, v in payload.items()})
        for kind, payload in events
    ]


@dataclass(frozen=True)
class _Outcome:
    updates: dict[uuid.UUID, str]  # 步驟列 id → 新狀態（不含我的列以外沒變的）
    step_done: bool  # 這一關有結果了（核准時＝通過，退回時＝退回）
    groups: dict[int, str]  # 決定之後各群的狀態


def _apply_decision(
    current: Sequence[Mapping[str, Any]], user_id: uuid.UUID, decision: Decision
) -> _Outcome:
    """在記憶體裡套用決定。

    我的 pending 列 → approved／rejected；我所在群的其他 pending 列 → skipped；這一關有結果時，
    其他群還沒簽的列 → skipped。
    """
    verdict = APPROVED if decision == "approve" else REJECTED
    updates: dict[uuid.UUID, str] = {}
    my_groups = {
        s["approver_group"]
        for s in current
        if s["approver_user_id"] == user_id and s["status"] == PENDING
    }
    for s in current:
        if s["status"] != PENDING or s["approver_group"] not in my_groups:
            continue
        updates[s["id"]] = verdict if s["approver_user_id"] == user_id else SKIPPED
    after = [{**s, "status": updates.get(s["id"], s["status"])} for s in current]
    groups: dict[int, list[Mapping[str, Any]]] = {}
    for s in after:
        groups.setdefault(s["approver_group"], []).append(s)
    status = step_status(current[0]["mode"], groups)
    step_done = status in (APPROVED, REJECTED)
    if step_done:
        for s in after:
            if s["status"] == PENDING:
                updates[s["id"]] = SKIPPED
    group_status = {
        index: (
            APPROVED
            if any(r["status"] == APPROVED for r in rows)
            else REJECTED
            if any(r["status"] == REJECTED for r in rows)
            else PENDING
        )
        for index, rows in groups.items()
    }
    return _Outcome(updates, step_done, group_status)


async def _ensure_groups_reachable(
    ctx: RequestContext, current: Sequence[Mapping[str, Any]], outcome: _Outcome
) -> None:
    """`all`：還沒簽的群若所有核准人都已停用，這一關不可能全部同意 → 409 `APPROVER_INACTIVE`。"""
    waiting = {index for index, status in outcome.groups.items() if status == PENDING}
    members = {
        index: [s["approver_user_id"] for s in current if s["approver_group"] == index]
        for index in waiting
    }
    everyone = {user for users in members.values() for user in users}
    async with ctx.engine.connect() as conn:
        briefs = await directory.user_briefs(conn, everyone)
    blocked = [
        index
        for index, users in members.items()
        if not any(briefs.get(u) is not None and briefs[u].active for u in users)
    ]
    if blocked:
        names = "、".join(
            briefs[u].name for index in blocked for u in members[index] if u in briefs
        )
        raise RuntimeAppError(
            409,
            ErrorCode.APPROVER_INACTIVE,
            f"這一關需要全部核准群同意，但核准人（{names or '已刪除的使用者'}）已停用，"
            "無法完成；請退回讓申請人重新送出，送出時會重新決定核准人",
            [
                {
                    "step": current[0]["step_code"],
                    "group": index,
                    "approver_ids": [str(u) for u in members[index]],
                }
                for index in blocked
            ],
        )


async def _write_step_updates(
    conn: AsyncConnection,
    ctx: RequestContext,
    updates: Mapping[uuid.UUID, str],
    actor: uuid.UUID,
    comment: str | None,
    now: datetime,
) -> None:
    steps_t = steps_table(ctx.target)
    for step_id, status in updates.items():
        values: dict[str, Any] = {"status": status}
        if status in (APPROVED, REJECTED):
            values.update(comment=comment, acted_at=now)
        await conn.execute(sa.update(steps_t).where(steps_t.c.id == step_id).values(values))


# ---- 簽核鏈 ----


async def approval_view(ctx: RequestContext, entity_code: str, record_id: str) -> dict[str, Any]:
    et = entity_table(ctx, entity_code)
    now = datetime.now(UTC)
    async with app_role_connection(ctx.engine, ctx.target) as conn:
        _, where, _ = await visible_record_conditions(conn, ctx, et, record_id)
        rows = await fetch_rows(conn, ctx, et, where)
        if not rows:
            raise record_not_found()
        data = await load_approvals(conn, ctx, et, rows[0], now)
    return await render_approvals(ctx, et, data)
