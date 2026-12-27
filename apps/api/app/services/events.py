"""平台業務事件：寫進 outbox（`event_outbox`），由投遞程序送到 n8n（P6-a，#69；ADR-0011）。

**一律在觸發它的業務交易裡呼叫 `emit_event`**（同一個 session、由呼叫端 commit）：
業務寫入 rollback 時事件一起消失；commit 成功事件就一定在 outbox，n8n 停機也不影響業務。

事件型別（第一批）：

| 型別 | 觸發點 | 觸發者（actor_user_id） |
|---|---|---|
| `specification.confirmed` | `POST /specifications/{id}/confirm` 把文件標成已確認 | 確認的人 |
| `agent_task.completed` | 父任務（整次生成）轉 succeeded | 發起任務的人 |
| `agent_task.failed` | 父任務轉 failed（Agent 失敗、佇列無法使用、部署被取代） | 發起任務的人 |
| `schedule.tick` | 平台排程到期（`run_due_schedules`，#62）；只有副本 | 無（NULL） |

`agent_task.failed` 也包含 Maintenance Agent 的 `rerun_task` 停掉卡住的任務（#134）。

發布（P5-e2 #77；`app/services/release_events.py` 組 payload）：

- `release.requested`：建立發布申請（actor＝申請者）。
- `release.approved`：每一段核准，含申請者是 Project owner 時的自動通過（`auto=true`；
  actor＝核准者）。
- `release.rejected`：退回申請（actor＝退回者）。
- `release.deployed`／`release.failed`：發布的正式部署成功／失敗（部署失敗、正式版本已改變、
  佇列無法使用；actor＝申請者）。
- `deployment.rolled_back`：正式環境回復完成（部署當下的自動回復、觀察期回復、手動回復；
  actor＝手動回復的人，自動為 NULL）。

QA（#152；`app/services/qa_events.py` 組 payload）：

- `qa.completed`：QA 執行結束且結果是 passed／failed／error（取消不發；actor＝觸發者）。

應用（Metadata Runtime，P6-a2 #68；ADR-0021）：**由 runtime 在應用交易裡直接寫** `event_outbox`
（`apps/runtime/jb_one_runtime/app_events.py`，同樣廣播＋副本），api 不呼叫 `emit_event` 發
這些型別；這裡只登記型別與名稱（自動化中心的觸發型別、通知偏好、版型）。

- `record.created`／`record.updated`／`record.deleted`／`record.transitioned`／`record.closed`
- `approval.submitted`／`approval.approved`／`approval.rejected`／`approval.returned`／
  `approval.completed`／`approval.overdue`（逾期提醒，runtime 背景任務；actor 為 NULL）

payload：`application`（id、code、name）、`environment`、`entity`（code、name）、`record_id`、
`title`、`detail_page`、`applicant_id`、`current_approver_ids`、`transition`／`from_state`／
`to_state`／`step`（代碼與名稱）、`instance_id`，與各型別的補充欄位；不含其他欄位值與個資。

**廣播與副本**（P6-b，#62）：`emit_event` 先寫一筆廣播事件（`target_flow_id` NULL，送
`jb-one-events`），再在同一個交易查同 Project、同觸發型別、active 的自動化流程，每條各寫一筆副本
（`target_flow_id`＝流程 ID，payload 多 `flow_id`、`source_event_id`，
送 `jb-one-flows/{flow_id}`）。
`schedule.tick` 與重跑直接帶 `target_flow_id`，只寫那一筆副本（不廣播、不再分送）。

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

from app.models import AgentTask, AutomationFlow, EventOutbox, Project, Specification
from jb_one_agents.agents import DOCUMENT_FILENAMES

SPECIFICATION_CONFIRMED = "specification.confirmed"
AGENT_TASK_COMPLETED = "agent_task.completed"
AGENT_TASK_FAILED = "agent_task.failed"
SCHEDULE_TICK = "schedule.tick"
RELEASE_REQUESTED = "release.requested"
RELEASE_APPROVED = "release.approved"
RELEASE_REJECTED = "release.rejected"
RELEASE_DEPLOYED = "release.deployed"
RELEASE_FAILED = "release.failed"
DEPLOYMENT_ROLLED_BACK = "deployment.rolled_back"
QA_COMPLETED = "qa.completed"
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
# Metadata Runtime 寫的應用事件（#68）：與 runtime 的 `app_events.EVENT_TYPES` 一致
APP_EVENT_TYPES: tuple[str, ...] = (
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
RELEASE_EVENT_TYPES: tuple[str, ...] = (
    RELEASE_REQUESTED,
    RELEASE_APPROVED,
    RELEASE_REJECTED,
    RELEASE_DEPLOYED,
    RELEASE_FAILED,
    DEPLOYMENT_ROLLED_BACK,
)
EVENT_TYPES: tuple[str, ...] = (
    SPECIFICATION_CONFIRMED,
    AGENT_TASK_COMPLETED,
    AGENT_TASK_FAILED,
    SCHEDULE_TICK,
    *RELEASE_EVENT_TYPES,
    QA_COMPLETED,
    *APP_EVENT_TYPES,
)
# 畫面與通知用的中文名稱（自動化中心的觸發型別、通知偏好、通知版型共用）
EVENT_LABELS: dict[str, str] = {
    SPECIFICATION_CONFIRMED: "規格文件確認",
    AGENT_TASK_COMPLETED: "AI 任務完成",
    AGENT_TASK_FAILED: "AI 任務失敗",
    SCHEDULE_TICK: "排程",
    RELEASE_REQUESTED: "發布申請",
    RELEASE_APPROVED: "發布核准",
    RELEASE_REJECTED: "發布退回",
    RELEASE_DEPLOYED: "發布完成",
    RELEASE_FAILED: "發布失敗",
    DEPLOYMENT_ROLLED_BACK: "正式環境回復",
    QA_COMPLETED: "QA 執行完成",
    RECORD_CREATED: "資料新增",
    RECORD_UPDATED: "資料修改",
    RECORD_DELETED: "資料刪除",
    RECORD_TRANSITIONED: "資料狀態變更",
    RECORD_CLOSED: "資料結案",
    APPROVAL_SUBMITTED: "送出簽核",
    APPROVAL_APPROVED: "簽核核准",
    APPROVAL_REJECTED: "簽核退回",
    APPROVAL_RETURNED: "退回補件",
    APPROVAL_COMPLETED: "簽核完成",
    APPROVAL_OVERDUE: "簽核逾期提醒",
}
# 只能送給指定流程的型別（呼叫端一定要帶 target_flow_id）
TARGETED_ONLY_EVENT_TYPES: tuple[str, ...] = (SCHEDULE_TICK,)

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
    target_flow_id: uuid.UUID | None = None,
) -> EventOutbox:
    """在呼叫端的交易裡新增一筆待投遞事件（flush，不 commit）；回傳原本那筆（不是副本）。

    沒帶 `target_flow_id` 且有 Project 時，順便為訂閱的 active 流程各寫一筆副本。
    """
    if event_type not in EVENT_TYPES:
        raise ValueError(f"未定義的事件型別：{event_type}（請先加到 app/services/events.py）")
    if event_type in TARGETED_ONLY_EVENT_TYPES and target_flow_id is None:
        raise ValueError(f"{event_type} 只能送給指定的流程（需要 target_flow_id）")
    moment = occurred_at or datetime.now(UTC)

    def build(payload: dict[str, Any], target: uuid.UUID | None) -> EventOutbox:
        return EventOutbox(
            id=uuid.uuid4(),
            event_type=event_type,
            occurred_at=moment,
            project_id=project_id,
            actor_user_id=actor_user_id,
            payload=_jsonable(payload),
            status="pending",
            attempts=0,
            next_attempt_at=moment,
            target_flow_id=target,
        )

    event = build(data, target_flow_id)
    session.add(event)
    if target_flow_id is None and project_id is not None:
        flow_ids = await session.scalars(
            select(AutomationFlow.id)
            .where(
                AutomationFlow.project_id == project_id,
                AutomationFlow.trigger_event_type == event_type,
                AutomationFlow.status == "active",
            )
            .order_by(AutomationFlow.created_at)
        )
        for flow_id in flow_ids.all():
            session.add(build({**data, "flow_id": flow_id, "source_event_id": event.id}, flow_id))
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
