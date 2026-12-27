"""建置的狀態機、事件與日誌路徑（P4-c #51）；api（觸發、重試）與 sandbox-worker（執行）共用。

狀態機：`queued → building → checking → passed | failed`；`queued`、`building` 也可以直接 `failed`
（取不到原始碼、Sandbox 不可用、image 建不起來）。

事件（走 Project 事件流 `GET /projects/{id}/events`，先寫 `task_events` 再 PUBLISH）：

| 型別 | 時機 | payload 重點 |
|---|---|---|
| `build.started` | worker 取得名額、開始建置 | build（摘要） |
| `build.check` | 每一項檢查有結果 | build、check（name、label、status、summary…） |
| `build.completed` | 全部通過 | build（含 image_digest、duration_ms） |
| `build.failed` | 任一項失敗或建置失敗 | build（含 error_code、error_message、failed_checks） |

手動建置沒有 AI 任務，事件的 `task_id` 是 null。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Application, CodeService, CodeServiceBuild, TaskEvent
from app.services.task_events import EventType, record_event

_TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"building", "failed"}),
    "building": frozenset({"checking", "failed"}),
    "checking": frozenset({"passed", "failed"}),
}

BUILD_CHECK_CONTEXT_DESCRIPTIONS = {
    "pending": "建置與品質檢查進行中",
    "success": "建置與品質檢查全部通過",
    "failure": "品質檢查未通過",
    "error": "Sandbox 無法完成建置",
}


class InvalidBuildTransitionError(ValueError):
    pass


def transition(build: CodeServiceBuild, to: str) -> None:
    if to not in _TRANSITIONS.get(build.status, frozenset()):
        raise InvalidBuildTransitionError(f"建置狀態不能從 {build.status} 轉成 {to}")
    build.status = to


def failed_check_names(checks: Iterable[Mapping[str, Any]]) -> list[str]:
    """未通過的檢查：`failed`，以及工具無法執行的 `error`（P5-c #74，例如弱點資料庫過期）。"""
    return [
        str(check.get("name")) for check in checks if check.get("status") in ("failed", "error")
    ]


def build_payload(build: CodeServiceBuild, service: CodeService) -> dict[str, Any]:
    return {
        "build_id": str(build.id),
        "service_id": str(service.id),
        "service_name": service.name,
        "application_id": str(service.application_id),
        "status": build.status,
        "trigger": build.trigger,
        "attempt": build.attempt,
        "git_branch": build.git_branch,
        "git_commit": build.git_commit,
        "pr_number": build.pr_number,
        "image_digest": build.image_digest,
        "duration_ms": build.duration_ms,
        "error_code": build.error_code,
        "error_message": build.error_message,
        "failed_checks": failed_check_names(build.checks),
    }


async def emit_build_event(
    session: AsyncSession,
    build: CodeServiceBuild,
    service: CodeService,
    application: Application,
    event_type: EventType,
    **extra: Any,
) -> TaskEvent:
    """在呼叫端的交易裡新增建置事件；commit 後呼叫 `publish_events`。"""
    return await record_event(
        session,
        task_id=build.task_id,
        project_id=application.project_id,
        event_type=event_type,
        payload={"build": build_payload(build, service), **extra},
    )


def log_relative_path(service_id: uuid.UUID, build_id: uuid.UUID) -> str:
    return f"{service_id}/{build_id}.log"


def resolve_log_path(root: str, relative: str) -> Path | None:
    """`log_path` 轉成實際檔案路徑；不在 root 底下（不合法）時回 None。"""
    base = Path(root).resolve()
    target = (base / relative).resolve()
    return target if base in target.parents else None
