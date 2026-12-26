"""簽核鏈與「我目前可做的動作」（明細頁用）。

- `available_transitions`：使用者現在能執行的 transition（純函式）：角色在 `roles` 裡、記錄在這些
  角色的讀取範圍內、目前狀態在 `from` 裡、沒有進行中的簽核、`condition` 成立。
- `load_approvals`（在應用交易內）＋ `render_approvals`（交易結束後查名稱）組出
  簽核檢視（`ApprovalView`）回應。
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from jb_one_dsl.v1_0 import models as m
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
from jb_one_runtime.records import directory
from jb_one_runtime.records.access import action_scopes, record_allows
from jb_one_runtime.records.conditions import evaluate
from jb_one_runtime.records.context import RequestContext
from jb_one_runtime.records.serialize import to_json
from jb_one_runtime.records.tables import EntityTable

_DATETIME = "created_at"


def current_state(et: EntityTable, row: Mapping[str, Any]) -> str | None:
    """記錄目前的狀態；`state` 是 NULL（實體後來才加簽核流程的舊記錄）視為 `initial_state`。"""
    if et.approval is None:
        return None
    state = row.get("state")
    return str(state) if state is not None else et.approval.initial_state


def transition_scopes(
    dsl: Any, et: EntityTable, transition: m.Transition, role_codes: Collection[str]
) -> frozenset[str] | None:
    """使用者能發動這個 transition 的角色，在這個實體的讀取範圍聯集；沒有這種角色回 None。"""
    roles = [role for role in transition.roles if role in role_codes]
    if not roles:
        return None
    return action_scopes(dsl, et.code, roles).get("read", frozenset())


def available_transitions(
    ctx: RequestContext,
    et: EntityTable,
    row: Mapping[str, Any],
    *,
    has_active_instance: bool,
    now: datetime,
) -> list[m.Transition]:
    if et.approval is None or has_active_instance:
        return []
    state = current_state(et, row)
    result: list[m.Transition] = []
    for transition in et.approval.transitions:
        scopes = transition_scopes(ctx.dsl, et, transition, ctx.role_codes)
        if scopes is None or not record_allows(row, scopes, ctx):
            continue
        if state not in transition.from_:
            continue
        if not evaluate(et, transition.condition, row, now):
            continue
        result.append(transition)
    return result


@dataclass
class ApprovalData:
    record_id: uuid.UUID
    state: str | None
    transitions: list[m.Transition]
    instances: list[dict[str, Any]]
    steps: list[dict[str, Any]]
    my_pending: bool = False
    active_instance: uuid.UUID | None = None
    user_ids: set[uuid.UUID] = field(default_factory=set)


async def load_approvals(
    conn: AsyncConnection,
    ctx: RequestContext,
    et: EntityTable,
    row: Mapping[str, Any],
    now: datetime,
) -> ApprovalData:
    instances_t = instances_table(ctx.app_code)
    steps_t = steps_table(ctx.app_code)
    record_id: uuid.UUID = row["id"]
    instances = [
        dict(r._mapping)
        for r in await conn.execute(
            sa.select(instances_t)
            .where(instances_t.c.entity == et.code, instances_t.c.record_id == record_id)
            .order_by(instances_t.c.created_at.desc(), instances_t.c.id)
        )
    ]
    ids = [instance["id"] for instance in instances]
    steps = (
        [
            dict(r._mapping)
            for r in await conn.execute(
                sa.select(steps_t)
                .where(steps_t.c.instance_id.in_(ids))
                .order_by(steps_t.c.seq, steps_t.c.approver_group, steps_t.c.created_at)
            )
        ]
        if ids
        else []
    )
    active = next((i for i in instances if i["status"] == IN_PROGRESS), None)
    my_pending = active is not None and any(
        s["instance_id"] == active["id"]
        and s["seq"] == active["current_step"]
        and s["approver_user_id"] == ctx.user_id
        and s["status"] == PENDING
        for s in steps
    )
    user_ids = {i["requested_by"] for i in instances} | {s["approver_user_id"] for s in steps}
    return ApprovalData(
        record_id=record_id,
        state=current_state(et, row),
        transitions=available_transitions(
            ctx, et, row, has_active_instance=active is not None, now=now
        ),
        instances=instances,
        steps=steps,
        my_pending=my_pending,
        active_instance=active["id"] if active else None,
        user_ids=user_ids,
    )


def _state_ref(et: EntityTable, code: str | None) -> dict[str, Any] | None:
    if code is None:
        return None
    found = next((s for s in (et.approval.states if et.approval else []) if s.code == code), None)
    return {
        "code": code,
        "name": found.name if found else code,
        "editable": bool(found and found.editable),
        "final": bool(found and found.final),
    }


def _ts(et: EntityTable, value: Any) -> Any:
    return to_json(et.system[_DATETIME], value)


def _group_status(rows: Sequence[Mapping[str, Any]]) -> str:
    statuses = {row["status"] for row in rows}
    for status in (APPROVED, REJECTED, PENDING, WAITING):
        if status in statuses:
            return status
    return CANCELLED if CANCELLED in statuses else SKIPPED


def step_status(mode: str, groups: Mapping[int, Sequence[Mapping[str, Any]]]) -> str:
    """一關的狀態：由各群的狀態與 all／any 推得。"""
    group_statuses = [_group_status(rows) for rows in groups.values()]
    approved = [s == APPROVED for s in group_statuses]
    rejected = [s == REJECTED for s in group_statuses]
    if group_statuses and (all(approved) if mode == "all" else any(approved)):
        return APPROVED
    if group_statuses and (any(rejected) if mode == "all" else all(rejected)):
        return REJECTED
    if PENDING in group_statuses:
        return PENDING
    if WAITING in group_statuses:
        return WAITING
    return CANCELLED


def _user(users: Mapping[uuid.UUID, directory.UserBrief], user_id: uuid.UUID) -> dict[str, Any]:
    brief = users.get(user_id)
    return {
        "id": str(user_id),
        "name": brief.name if brief else "（已刪除的使用者）",
        "active": bool(brief and brief.active),
    }


def _render_instance(
    et: EntityTable,
    instance: Mapping[str, Any],
    steps: Sequence[Mapping[str, Any]],
    users: Mapping[uuid.UUID, directory.UserBrief],
) -> dict[str, Any]:
    transition = next(
        (
            t
            for t in (et.approval.transitions if et.approval else [])
            if t.code == instance["transition"]
        ),
        None,
    )
    by_seq: dict[int, list[Mapping[str, Any]]] = {}
    for step in steps:
        by_seq.setdefault(step["seq"], []).append(step)
    rendered: list[dict[str, Any]] = []
    declared = list(transition.steps) if transition else []
    seqs = sorted(set(by_seq) | set(range(len(declared))))
    for seq in seqs:
        rows = by_seq.get(seq)
        if not rows:
            dsl_step = declared[seq]
            rendered.append(
                {
                    "code": dsl_step.code,
                    "name": dsl_step.name,
                    "state": dsl_step.state,
                    "seq": seq,
                    "mode": dsl_step.mode,
                    "status": SKIPPED,
                    "skipped_reason": "condition",
                    "activated_at": None,
                    "groups": [],
                }
            )
            continue
        first = rows[0]
        groups: dict[int, list[Mapping[str, Any]]] = {}
        for row in rows:
            groups.setdefault(row["approver_group"], []).append(row)
        rendered.append(
            {
                "code": first["step_code"],
                "name": first["step_name"] or first["step_code"],
                "state": first["step_state"],
                "seq": seq,
                "mode": first["mode"],
                "status": step_status(first["mode"], groups),
                "skipped_reason": None,
                "activated_at": _ts(et, first["activated_at"]),
                "groups": [
                    {
                        "index": index,
                        "type": members[0]["approver_type"],
                        "status": _group_status(members),
                        "approvers": [
                            {
                                "user": _user(users, member["approver_user_id"]),
                                "status": member["status"],
                                "comment": member["comment"],
                                "acted_at": _ts(et, member["acted_at"]),
                            }
                            for member in members
                        ],
                    }
                    for index, members in sorted(groups.items())
                ],
            }
        )
    current = next(
        (
            s["code"]
            for s in rendered
            if instance["status"] == IN_PROGRESS and s["seq"] == instance["current_step"]
        ),
        None,
    )
    return {
        "id": str(instance["id"]),
        "transition": {
            "code": instance["transition"],
            "name": transition.name if transition else instance["transition"],
        },
        "status": instance["status"],
        "from_state": _state_ref(et, instance["from_state"]),
        "target_state": _state_ref(et, instance["target_state"]),
        "reject_to": _state_ref(et, instance["reject_to"]),
        "requested_by": _user(users, instance["requested_by"]),
        "created_at": _ts(et, instance["created_at"]),
        "completed_at": _ts(et, instance["completed_at"]),
        "current_step": current,
        "steps": rendered,
    }


def _transition_view(et: EntityTable, transition: m.Transition) -> dict[str, Any]:
    names = {f.code: f.name for f in et.entity.fields}
    return {
        "code": transition.code,
        "name": transition.name,
        "to": _state_ref(et, transition.to),
        "require_comment": transition.require_comment,
        "has_approval": bool(transition.steps),
        "fields": [
            {"field": f.field, "name": names.get(f.field, f.field), "required": f.required}
            for f in transition.fields
        ],
    }


async def render_approvals(
    ctx: RequestContext, et: EntityTable, data: ApprovalData
) -> dict[str, Any]:
    async with ctx.engine.connect() as conn:
        users = await directory.user_briefs(conn, data.user_ids)
    steps_by_instance: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for step in data.steps:
        steps_by_instance.setdefault(step["instance_id"], []).append(step)
    return {
        "record_id": str(data.record_id),
        "entity": et.code,
        "state": _state_ref(et, data.state),
        "transitions": [_transition_view(et, t) for t in data.transitions],
        "approval_actions": ["approve", "reject"] if data.my_pending else [],
        "current_instance_id": str(data.active_instance) if data.active_instance else None,
        "instances": [
            _render_instance(et, instance, steps_by_instance.get(instance["id"], []), users)
            for instance in data.instances
        ],
    }
