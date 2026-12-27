"""任務事件：先寫 PostgreSQL（`task_events`），commit 後再 PUBLISH 到 Redis（SSE 推播）。

事件型別（SSE 的 `event:`）：

| 型別 | payload 重點 |
|---|---|
| `task.status` | task_id、parent_task_id、status、error（失敗時） |
| `stage.started`／`.completed`／`.failed` | task_id（子任務）、stage、name；failed 帶 error |
| `message.created` | message（與 `GET /conversations/{id}/messages` 同格式） |
| `document.created` | specification（id、document_type、filename、version、status） |
| `usage.updated` | step、本次與累計 Token、成本、預算 |
| `build.*`（started／check／completed／failed） | 程式碼服務建置（#51）；手動建置 task_id 是 null；
  Agent 觸發的是程式碼階段子任務（#53） |
| `pr.opened` | Agent 在應用 repo 開了 PR（#53）：service、pr_number、pr_url、branch、stage |
| `pr.merged` | 平台的合併閘門把 PR 合併到 main（P4-f #54）：service、pr_number、merge_commit |
| `deploy.completed` | 部署到測試環境成功（P4-f #54）：deployment_id、app_version_id、version、
  services |
| `deploy.rolled_back` | 新版本健康檢查失敗、自動退回上一版（P4-f #54）：failed_deployment_id、
  deployment_id（回復那一筆）、from_version、to_version、reason |
| `release.*`（requested／approved／rejected／deploying／deployed／failed） | 發布申請
  （P5-e2 #77）：release_request_id、application_id、app_version_id、version、change_class、
  status |
| `qa.started`／`qa.case.completed`／`qa.completed` | QA 執行（P5-b1 #75）：qa_run_id、
  application_id、app_version_id、version；case.completed 是批次（completed、total、results）；
  completed 帶 status、summary、error_code。任務樹的 testing 階段 task_id 是子任務，手動執行是
  null |
| `rollback.started`／`.completed` | 正式環境回復（P5-e2 #77）：deployment_id、application_id、
  triggered_by、from_version、to_version；completed 多 result |
| `heartbeat` | 只在 SSE 串流裡送，不寫資料庫 |

Redis channel：`project:{project_id}`；訊息內容是 `serialize_event()` 的 JSON。
SSE 斷線重連以 `task_events.id` 補發（`Last-Event-ID`），
所以 Redis 只是「即時通知」，漏掉也不會遺失。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from typing import Any, Literal

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models import TaskEvent

logger = get_logger(__name__)

EventType = Literal[
    "task.status",
    "stage.started",
    "stage.completed",
    "stage.failed",
    "message.created",
    "document.created",
    "usage.updated",
    "build.started",
    "build.check",
    "build.completed",
    "build.failed",
    "pr.opened",
    "pr.merged",
    "deploy.completed",
    "deploy.rolled_back",
    "release.requested",
    "release.approved",
    "release.rejected",
    "release.deploying",
    "release.deployed",
    "release.failed",
    "rollback.started",
    "rollback.completed",
    "qa.started",
    "qa.case.completed",
    "qa.completed",
    "artifact.created",
    "heartbeat",
]
EVENT_TYPES: tuple[str, ...] = (
    "task.status",
    "stage.started",
    "stage.completed",
    "stage.failed",
    "message.created",
    "document.created",
    "usage.updated",
    "build.started",
    "build.check",
    "build.completed",
    "build.failed",
    "pr.opened",
    "pr.merged",
    "deploy.completed",
    "deploy.rolled_back",
    "release.requested",
    "release.approved",
    "release.rejected",
    "release.deploying",
    "release.deployed",
    "release.failed",
    "rollback.started",
    "rollback.completed",
    "qa.started",
    "qa.case.completed",
    "qa.completed",
    "artifact.created",
    "heartbeat",
)


def channel(project_id: uuid.UUID | str) -> str:
    return f"project:{project_id}"


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


async def record_event(
    session: AsyncSession,
    *,
    task_id: uuid.UUID | None,
    project_id: uuid.UUID | None,
    event_type: EventType,
    payload: dict[str, Any],
) -> TaskEvent:
    """在呼叫端的交易裡新增事件（flush 取得 id）；commit 後再呼叫 `publish_events`。

    `project_id` 不能是 None：沒有專案的任務（A12 診斷，#57）不寫 `task_events`，進度在異常
    紀錄的時間軸（型別放寬只是因為 `agent_tasks.project_id` 可為 NULL）。
    """
    if project_id is None:
        raise ValueError("沒有專案的任務（異常診斷）不寫 task_events")
    event = TaskEvent(
        task_id=task_id, project_id=project_id, event_type=event_type, payload=_jsonable(payload)
    )
    session.add(event)
    await session.flush()
    await session.refresh(event)
    return event


def serialize_event(event: TaskEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "task_id": str(event.task_id) if event.task_id is not None else None,
        "project_id": str(event.project_id),
        "event_type": event.event_type,
        "payload": event.payload,
        "created_at": event.created_at.isoformat(),
    }


async def publish_events(redis: Redis, events: Sequence[TaskEvent]) -> None:
    """已 commit 的事件推到 Redis；推播失敗只記日誌（前端重連時會從資料庫補發）。"""
    for event in events:
        try:
            await redis.publish(
                channel(event.project_id), json.dumps(serialize_event(event), ensure_ascii=False)
            )
        except Exception:
            logger.warning("task_event_publish_failed", event_id=event.id, exc_info=True)
