"""平台業務事件：寫進 outbox（`event_outbox`），由投遞程序送到 n8n（P6-a，#69；ADR-0011）。

**一律在觸發它的業務交易裡呼叫 `emit_event`**（同一個 session、由呼叫端 commit）：
業務寫入 rollback 時事件一起消失；commit 成功事件就一定在 outbox，n8n 停機也不影響業務。

事件型別（第一批）：

| 型別 | 觸發點 | 觸發者（actor_user_id） |
|---|---|---|
| `specification.confirmed` | `POST /specifications/{id}/confirm` 把文件標成已確認 | 確認的人 |
| `agent_task.completed` | 父任務（整次生成）轉 succeeded | 發起任務的人 |
| `agent_task.failed` | 父任務轉 failed（Agent 失敗、佇列無法使用、部署被取代） | 發起任務的人 |

payload（送到 n8n 的 `data`）只放摘要：ID、名稱、狀態、Project（id、name）。**不放**文件內容、
對話與需求原文、模型輸出、錯誤訊息全文（可能夾帶使用者輸入）——n8n 需要細節時要經平台 API
取得並受權限控管（ADR-0004 的精神：正式資料與遮罩前原文不出平台）。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AgentTask, EventOutbox, Project, Specification
from jb_one_agents.agents import DOCUMENT_FILENAMES

SPECIFICATION_CONFIRMED = "specification.confirmed"
AGENT_TASK_COMPLETED = "agent_task.completed"
AGENT_TASK_FAILED = "agent_task.failed"
EVENT_TYPES: tuple[str, ...] = (SPECIFICATION_CONFIRMED, AGENT_TASK_COMPLETED, AGENT_TASK_FAILED)

_TASK_OUTCOMES = {"succeeded": AGENT_TASK_COMPLETED, "failed": AGENT_TASK_FAILED}
# 失敗原因只帶代碼（人話訊息可能含供應商回應或使用者輸入，不送出平台）
_ERROR_FIELDS = ("code", "stage", "detail_code")


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


async def emit_event(
    session: AsyncSession,
    event_type: str,
    *,
    project_id: uuid.UUID | None,
    actor_user_id: uuid.UUID | None,
    data: dict[str, Any],
    occurred_at: datetime | None = None,
) -> EventOutbox:
    """在呼叫端的交易裡新增一筆待投遞事件（flush，不 commit）。"""
    if event_type not in EVENT_TYPES:
        raise ValueError(f"未定義的事件型別：{event_type}（請先加到 app/services/events.py）")
    moment = occurred_at or datetime.now(UTC)
    event = EventOutbox(
        id=uuid.uuid4(),
        event_type=event_type,
        occurred_at=moment,
        project_id=project_id,
        actor_user_id=actor_user_id,
        payload=_jsonable(data),
        status="pending",
        attempts=0,
        next_attempt_at=moment,
    )
    session.add(event)
    await session.flush()
    return event


def _project(project: Project | None) -> dict[str, Any] | None:
    return None if project is None else {"id": project.id, "name": project.name}


async def emit_specification_confirmed(
    session: AsyncSession,
    spec: Specification,
    *,
    actor_user_id: uuid.UUID,
    superseded_ids: list[uuid.UUID],
) -> EventOutbox:
    project = await session.get(Project, spec.project_id)
    return await emit_event(
        session,
        SPECIFICATION_CONFIRMED,
        project_id=spec.project_id,
        actor_user_id=actor_user_id,
        occurred_at=spec.confirmed_at,
        data={
            "specification": {
                "id": spec.id,
                "document_type": spec.document_type,
                "filename": DOCUMENT_FILENAMES.get(spec.document_type, spec.document_type),
                "version": spec.version,
                "status": spec.status,
                "conversation_id": spec.conversation_id,
                "superseded_ids": superseded_ids,
            },
            "project": _project(project),
        },
    )


async def emit_task_outcome(session: AsyncSession, task: AgentTask) -> EventOutbox | None:
    """父任務轉 succeeded／failed 時發事件；子任務（階段）或其他狀態不發，回 None。

    呼叫端要在同一個交易裡、`transition()` 之後呼叫。
    """
    event_type = _TASK_OUTCOMES.get(task.status)
    if task.parent_task_id is not None or event_type is None:
        return None
    project = await session.get(Project, task.project_id)
    stages = (
        await session.execute(
            select(AgentTask.stage, AgentTask.status)
            .where(AgentTask.parent_task_id == task.id, AgentTask.implemented.is_(True))
            .order_by(AgentTask.order_index)
        )
    ).all()
    error = (
        {key: task.error.get(key) for key in _ERROR_FIELDS}
        if task.status == "failed" and task.error
        else None
    )
    return await emit_event(
        session,
        event_type,
        project_id=task.project_id,
        actor_user_id=task.created_by,
        occurred_at=task.completed_at,
        data={
            "task": {
                "id": task.id,
                "name": task.name,
                "task_type": task.task_type,
                "agent_code": task.agent_code,
                "status": task.status,
                "conversation_id": task.conversation_id,
                "retry_count": task.retry_count,
                "started_at": _iso(task.started_at),
                "completed_at": _iso(task.completed_at),
                "stages": [{"stage": stage, "status": status} for stage, status in stages],
            },
            "error": error,
            "project": _project(project),
        },
    )
