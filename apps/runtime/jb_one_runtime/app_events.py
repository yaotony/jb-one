"""應用事件（P6-a2，#68；ADR-0021）：資料異動與簽核在**同一個應用交易**裡寫進平台的 `event_outbox`。

由平台的投遞程序（`event-dispatcher`）簽章後送到 n8n（ADR-0019）；runtime 不自己送、也不呼叫 api。

**寫入方式**：應用交易在 `SET LOCAL ROLE <應用請求角色>` 底下做完資料寫入後，`emit` 在**同一個交易**
暫時切回登入角色 `runtime`（`set_config('role', 'none', true)`），寫 `public.event_outbox`，再切回
應用角色。所以業務 rollback 時事件一起消失；commit 成功事件就一定在 outbox。`runtime` 對平台表的
寫入權限只有 `event_outbox` 的 INSERT（欄位層級），而且 Row Level Security 限制它只能寫
`record.*`／`approval.*`、屬於某個應用的 Project 的事件（migration 0028、`docs/SECURITY.md`）。

**廣播與副本**（同 `apps/api/app/services/events.emit_event`）：先寫一筆廣播事件（`target_flow_id`
NULL），再為同 Project、同觸發型別、active 的自動化流程各寫一筆副本（payload 多 `flow_id`、
`source_event_id`）。

同一個交易裡的多筆事件，`occurred_at` 依序各加 1 微秒（投遞程序依它排序，n8n 收到的順序與發生
順序一致，例如 `approval.approved` 在 `approval.completed` 之前）。

**環境**：測試與正式環境寫平台 outbox；**QA 環境**（P5-b1，每次執行前重建的 `app_<code>_qa`）只寫
該 schema 自己的 `outbox` 表、**不會送出**（QA 用合成身分，事件不能寄到真人）。測試與正式 schema 的
`outbox` 表自 #68 起不再寫入（ADR-0020 不 DROP，保留為空表）。

事件型別：

| `event_type` | 什麼時候 |
|---|---|
| `record.created`／`record.updated`／`record.deleted` | 資料 CRUD（`updated` 只在欄位真的有變時） |
| `record.transitioned` | 執行沒有簽核步驟的 transition（指派、開始處理、更新進度…） |
| `record.closed` | 記錄進入 `final: true` 的狀態 |
| `approval.submitted` | 執行有簽核步驟的 transition（送簽） |
| `approval.approved` | 某位核准人核准（`step_completed`：這一關是否因此完成） |
| `approval.rejected` | 某位核准人退回（`step_rejected`：這一關是否因此退回） |
| `approval.returned` | 這張單被退回，記錄回到 `reject_to` 等申請人補件 |
| `approval.completed` | 所有步驟完成，記錄進入 transition 的 `to` |
| `approval.overdue` | 目前這一關等待超過 `APPROVAL_OVERDUE_HOURS`（`approvals/overdue.py`） |

payload（送到 n8n 的 `data`）：應用（id、code、name）、環境、實體（code、name）、`record_id`、
`title`（實體 `title_field` 的值）、`detail_page`、`applicant_id`（申請人：簽核事件是送簽的人，
資料事件是記錄的建立者）、`current_approver_ids`（事件發生後目前這一關還在等的核准人）、
transition／狀態／步驟的代碼與名稱、`instance_id`。**不放任何其他欄位值**（DSL 1.0 沒有欄位分級，
所以一律只放 `title`；`record.updated` 只列改了哪些欄位代碼 `changed_fields`，不放值），也不放姓名、
email 等個資（使用者一律以 id 表示，要寄信時由平台的收件人解析查）。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncConnection

from jb_one_dsl import ApplicationDsl
from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.approvals.inbox import detail_page
from jb_one_runtime.approvals.tables import outbox_table
from jb_one_runtime.db import AppTarget, set_local_role

RECORD_CREATED = "record.created"
RECORD_UPDATED = "record.updated"
RECORD_DELETED = "record.deleted"
RECORD_TRANSITIONED = "record.transitioned"
RECORD_CLOSED = "record.closed"
APPROVAL_SUBMITTED = "approval.submitted"
APPROVAL_APPROVED = "approval.approved"
APPROVAL_REJECTED = "approval.rejected"
APPROVAL_RETURNED = "approval.returned"
APPROVAL_COMPLETED = "approval.completed"
APPROVAL_OVERDUE = "approval.overdue"
EVENT_TYPES: tuple[str, ...] = (
    RECORD_CREATED,
    RECORD_UPDATED,
    RECORD_DELETED,
    RECORD_TRANSITIONED,
    RECORD_CLOSED,
    APPROVAL_SUBMITTED,
    APPROVAL_APPROVED,
    APPROVAL_REJECTED,
    APPROVAL_RETURNED,
    APPROVAL_COMPLETED,
    APPROVAL_OVERDUE,
)

UUID_TYPE = postgresql.UUID(as_uuid=True)
_EVENT_OUTBOX = sa.table(
    "event_outbox",
    sa.column("id", UUID_TYPE),
    sa.column("event_type", sa.String),
    sa.column("occurred_at", sa.DateTime(timezone=True)),
    sa.column("project_id", UUID_TYPE),
    sa.column("actor_user_id", UUID_TYPE),
    sa.column("payload", postgresql.JSONB),
    sa.column("target_flow_id", UUID_TYPE),
    schema="public",
)
_PROJECT_SQL = sa.text("SELECT project_id FROM public.applications WHERE id = :id")
_FLOWS_SQL = sa.text(
    """
    SELECT id FROM public.automation_flows
    WHERE project_id = :project_id AND trigger_event_type = :event_type AND status = 'active'
    ORDER BY created_at
    """
)


@dataclass(frozen=True)
class AppSource:
    """事件來自哪個應用的哪個環境。"""

    application_id: uuid.UUID
    code: str
    name: str
    target: AppTarget
    dsl: ApplicationDsl


@dataclass(frozen=True)
class AppEvent:
    event_type: str
    payload: dict[str, Any]
    occurred_at: datetime
    actor_user_id: uuid.UUID | None


@dataclass(frozen=True)
class RecordRef:
    """一筆記錄在事件裡的識別資訊。"""

    entity: m.Entity
    approval: m.Approval | None
    record_id: uuid.UUID
    title: Any
    applicant_id: uuid.UUID | None


@dataclass(frozen=True)
class ApprovalRef:
    """簽核事件額外的資訊（transition、步驟、狀態、這張單）。"""

    transition: str | None = None
    from_state: str | None = None
    to_state: str | None = None
    instance_id: uuid.UUID | None = None
    step: str | None = None
    current_approver_ids: Iterable[uuid.UUID] = field(default_factory=tuple)


def _ids(values: Iterable[uuid.UUID]) -> list[str]:
    return sorted({str(value) for value in values})


def _scalar(value: Any) -> Any:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def _named(code: str | None, names: Mapping[str, str]) -> dict[str, str] | None:
    return None if code is None else {"code": code, "name": names.get(code, code)}


def _step_names(approval: m.Approval | None, transition: str | None) -> dict[str, str]:
    if approval is None:
        return {}
    found = next((t for t in approval.transitions if t.code == transition), None)
    return {s.code: s.name for s in found.steps} if found else {}


def payload(
    source: AppSource, record: RecordRef, info: ApprovalRef | None = None, **extra: Any
) -> dict[str, Any]:
    """組 payload（只用識別資訊、DSL 的名稱與 `title`；見模組說明）。"""
    info = info or ApprovalRef()
    approval = record.approval
    states = {s.code: s.name for s in approval.states} if approval else {}
    transitions = {t.code: t.name for t in approval.transitions} if approval else {}
    data: dict[str, Any] = {
        "application": {
            "id": str(source.application_id),
            "code": source.code,
            "name": source.name,
        },
        "environment": source.target.environment,
        "entity": {"code": record.entity.code, "name": record.entity.name},
        "record_id": str(record.record_id),
        "title": _scalar(record.title),
        "detail_page": detail_page(source.dsl, record.entity.code),
        "applicant_id": None if record.applicant_id is None else str(record.applicant_id),
        "current_approver_ids": _ids(info.current_approver_ids),
        "transition": _named(info.transition, transitions),
        "from_state": _named(info.from_state, states),
        "to_state": _named(info.to_state, states),
        "instance_id": None if info.instance_id is None else str(info.instance_id),
        "step": _named(info.step, _step_names(approval, info.transition)),
    }
    for key, value in extra.items():
        data[key] = _scalar(value) if not isinstance(value, list | dict) else value
    return data


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


async def emit(conn: AsyncConnection, source: AppSource, events: Sequence[AppEvent]) -> None:
    """在呼叫端的應用交易裡寫事件（見模組說明）；呼叫前後連線都在應用請求角色底下。"""
    if not events:
        return
    target = source.target
    if target.is_qa:
        await conn.execute(
            sa.insert(outbox_table(target)),
            [{"event_type": e.event_type, "payload": _jsonable(e.payload)} for e in events],
        )
        return
    # 同一個交易暫時回到登入角色 runtime（只有 event_outbox 的 INSERT 與少數平台表的 SELECT）
    # 同一個交易暫時回到登入角色 runtime（只有 event_outbox 的 INSERT 與少數平台表的 SELECT）。
    # 中途失敗時例外往外丟、整個交易 rollback，角色設定跟著失效，不需要在這裡還原。
    await conn.execute(sa.text("SELECT set_config('role', 'none', true)"))
    project_id = await conn.scalar(_PROJECT_SQL, {"id": source.application_id})
    flows: dict[str, list[uuid.UUID]] = {}
    if project_id is not None:
        for kind in dict.fromkeys(e.event_type for e in events):
            flows[kind] = list(
                await conn.scalars(_FLOWS_SQL, {"project_id": project_id, "event_type": kind})
            )
    rows: list[dict[str, Any]] = []
    for position, event in enumerate(events):
        event_id = uuid.uuid4()
        data = _jsonable(event.payload)
        base = {
            "event_type": event.event_type,
            # 同一個交易的多筆事件依序各加 1 微秒（投遞依 occurred_at 排序，順序＝發生順序）
            "occurred_at": event.occurred_at + timedelta(microseconds=position),
            "project_id": project_id,
            "actor_user_id": event.actor_user_id,
        }
        rows.append({**base, "id": event_id, "payload": data, "target_flow_id": None})
        for flow_id in flows.get(event.event_type, []):
            copy = {**data, "flow_id": str(flow_id), "source_event_id": str(event_id)}
            rows.append({**base, "id": uuid.uuid4(), "payload": copy, "target_flow_id": flow_id})
    await conn.execute(sa.insert(_EVENT_OUTBOX), rows)
    await set_local_role(conn, target.request_role, target.schema)
