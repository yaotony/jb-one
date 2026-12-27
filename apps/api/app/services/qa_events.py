"""QA 執行結束的副作用：稽核、站內通知、平台事件（P5-b1 #152）。

worker 收尾（`jb_one_worker.qa_runs`）與 api（佇列無法使用）共用；在呼叫端的交易裡新增資料
（不 commit），和執行狀態同一個交易。

- 只處理 `passed`／`failed`／`error`；`cancelled` 是使用者自己停掉的，什麼都不做。
- 稽核 `qa.run_completed`。
- 站內通知（category `qa`）：`failed`／`error` 通知觸發者與 Project owner，`passed` 不通知。
- 平台事件 `qa.completed`。通知與事件只放摘要，不放案例標題、訊息與錯誤全文
  （同 `events.py`）。

SSE 的同名事件 `qa.completed`（`task_events`）由 worker 另外寫，和這裡的 outbox 事件無關。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Application, AppVersion, AuditLog, Project, QaRun
from app.services.audit import sanitize_details
from app.services.events import QA_COMPLETED, emit_event
from app.services.notifications import NotificationMessage
from app.services.release_events import notify, project_owner_ids

QA_CATEGORY = "qa"
QA_RESOURCE = "qa_run"
_FINISHED = ("passed", "failed", "error")
_PROBLEM_TITLES = {"failed": "QA 未通過", "error": "QA 執行錯誤"}


def qa_run_link(run: QaRun) -> str:
    return f"/applications/{run.application_id}?tab=tests&run={run.id}"


def _type_counts(summary: dict[str, Any]) -> dict[str, dict[str, int]]:
    return {
        case_type: {key: int(counts.get(key, 0)) for key in ("total", "passed", "failed")}
        for case_type, counts in (summary.get("by_type") or {}).items()
    }


def _body(run: QaRun) -> str:
    summary = run.summary or {}
    parts = [
        f"共 {summary.get('total', 0)} 個案例：通過 {summary.get('passed', 0)}、"
        f"失敗 {summary.get('failed', 0)}、錯誤 {summary.get('error', 0)}"
    ]
    if run.error_code:
        parts.append(f"錯誤代碼 {run.error_code}")
    return "；".join(parts)


async def record_qa_completion(
    session: AsyncSession, run: QaRun, application: Application, version: AppVersion
) -> None:
    """`run` 的狀態與 summary 已經改好之後呼叫。"""
    if run.status not in _FINISHED:
        return
    session.add(
        AuditLog(
            user_id=run.requested_by,
            action="qa.run_completed",
            resource_type=QA_RESOURCE,
            resource_id=str(run.id),
            details=sanitize_details(
                {
                    "application_id": application.id,
                    "application_code": application.code,
                    "app_version_id": version.id,
                    "version": version.version,
                    "status": run.status,
                    "error_code": run.error_code,
                }
            ),
        )
    )
    project = await session.get(Project, application.project_id)
    assert project is not None  # noqa: S101 - FK
    if run.status in _PROBLEM_TITLES:
        owners = await project_owner_ids(session, project.id)
        recipients = [run.requested_by, *owners]
        await notify(
            session,
            NotificationMessage(
                category=QA_CATEGORY,
                title=f"［QA］{application.name} v{version.version}：{_PROBLEM_TITLES[run.status]}",
                body=_body(run),
                resource_type=QA_RESOURCE,
                resource_id=str(run.id),
                link=qa_run_link(run),
            ),
            list(dict.fromkeys(user_id for user_id in recipients if user_id is not None)),
        )
    await emit_event(
        session,
        QA_COMPLETED,
        project_id=project.id,
        actor_user_id=run.requested_by,
        data={
            "application": {
                "id": application.id,
                "code": application.code,
                "name": application.name,
            },
            "version": {"id": version.id, "version": version.version},
            "qa_run": {"id": run.id, "status": run.status},
            "by_type": _type_counts(run.summary or {}),
            "project": {"id": project.id, "name": project.name},
        },
    )
