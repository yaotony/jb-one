"""發布申請與正式環境回復的副作用：稽核、站內通知、平台事件、SSE（P5-e2 #77）。

api（建立、核准、退回、取消）與 worker（部署、回復）共用。每個函式都在呼叫端的交易裡新增資料
（`session.add`／flush，不 commit）：狀態轉換、稽核、通知、outbox 事件同一個交易 commit；
SSE 事件（`task_events`）也一樣，commit 之後由呼叫端 `publish_events` 推到 Redis。

- 建立申請：稽核 `release.requested`（自動通過再加 `release.owner_auto_approved`）；通知
  Project owner（不含申請者本人）；平台事件與 SSE `release.requested`（自動通過再加
  `release.approved`）。
- 進入 IT Admin 階段：通知有 `releases.approve.admin` 的人（不含申請者與 owner 核准者）。
- 核准／退回：稽核、平台事件、SSE `release.approved`／`release.rejected`（含階段）；通知申請者與
  Project owner（不含操作者本人）。
- 取消：稽核 `release.cancelled`。
- 開始部署：稽核與 SSE `release.deploying`。
- 部署成功／失敗：稽核、平台事件、SSE `release.deployed`／`release.failed`；通知申請者與
  Project owner。
- 回復完成：被回復的申請稽核 `release.rolled_back`；通知 Project owner 與 IT Admin；平台事件
  `deployment.rolled_back`；SSE `rollback.completed`。

通知、事件只放摘要（應用、版本、變更類型、狀態、錯誤碼）；申請說明與核准意見只進稽核與明細 API，
不進 outbox（ADR-0004 的精神，同 `events.py`）。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Application,
    AppVersion,
    AuditLog,
    Project,
    ProjectMember,
    ReleaseRequest,
    TaskEvent,
    User,
)
from app.services.audit import sanitize_details
from app.services.events import emit_event
from app.services.notifications import (
    NotificationMessage,
    default_channels,
    users_with_permission,
)
from app.services.project_scope import OWNER
from app.services.task_events import EventType, record_event

RELEASE_CATEGORY = "release"
RELEASE_RESOURCE = "release_request"
APPROVE_ADMIN_PERMISSION = "releases.approve.admin"
CHANGE_CLASS_LABELS = {"dsl_only": "只改 DSL", "code": "程式碼服務", "destructive": "破壞性變更"}
STAGE_LABELS = {"owner": "Project owner", "it_admin": "IT Admin"}


def release_link(release_id: uuid.UUID) -> str:
    return f"/applications/releases/{release_id}"


def application_releases_link(application_id: uuid.UUID) -> str:
    return f"/applications/{application_id}?tab=releases"


# ---- 收件人 ----


async def project_owner_ids(session: AsyncSession, project_id: uuid.UUID) -> list[uuid.UUID]:
    """這個 Project 的 owner 成員（啟用中）。"""
    rows = await session.scalars(
        select(ProjectMember.user_id)
        .join(User, User.id == ProjectMember.user_id)
        .where(
            ProjectMember.project_id == project_id,
            ProjectMember.role == OWNER,
            User.status == "active",
        )
        .order_by(ProjectMember.user_id)
    )
    return list(rows)


async def it_admin_ids(session: AsyncSession) -> list[uuid.UUID]:
    """有 `releases.approve.admin` 的啟用中使用者（System Admin、IT Admin）。"""
    return await users_with_permission(session, APPROVE_ADMIN_PERMISSION)


def _unique(
    ids: Iterable[uuid.UUID | None], exclude: Iterable[uuid.UUID | None] = ()
) -> list[uuid.UUID]:
    skip = {item for item in exclude if item is not None}
    seen: list[uuid.UUID] = []
    for item in ids:
        if item is not None and item not in skip and item not in seen:
            seen.append(item)
    return seen


async def notify(
    session: AsyncSession, message: NotificationMessage, recipients: Sequence[uuid.UUID]
) -> int:
    if not recipients:
        return 0
    delivered = 0
    for channel in default_channels():
        delivered = max(delivered, await channel.send(session, message, recipients))
    return delivered


# ---- 內容 ----


def _title(application: Application, version: AppVersion, text: str) -> str:
    return f"［發布］{application.name} v{version.version}：{text}"


def release_message(
    release: ReleaseRequest,
    application: Application,
    version: AppVersion,
    text: str,
    body: str | None = None,
) -> NotificationMessage:
    return NotificationMessage(
        category=RELEASE_CATEGORY,
        title=_title(application, version, text),
        body=body,
        resource_type=RELEASE_RESOURCE,
        resource_id=str(release.id),
        link=release_link(release.id),
    )


def release_summary(
    release: ReleaseRequest,
    application: Application,
    project: Project | None,
    version: AppVersion,
    base: AppVersion | None,
) -> dict[str, Any]:
    """平台事件的 payload（摘要，不含申請說明與意見）。"""
    return {
        "release": {
            "id": release.id,
            "status": release.status,
            "change_class": release.change_class,
            "requested_by": release.requested_by,
            "error_code": release.error_code,
        },
        "application": {"id": application.id, "code": application.code, "name": application.name},
        "version": {"id": version.id, "version": version.version},
        "base_version": None if base is None else {"id": base.id, "version": base.version},
        "project": None if project is None else {"id": project.id, "name": project.name},
    }


def sse_payload(
    release: ReleaseRequest, application: Application, version: AppVersion, **extra: Any
) -> dict[str, Any]:
    return {
        "release_request_id": release.id,
        "application_id": application.id,
        "app_version_id": version.id,
        "version": version.version,
        "change_class": release.change_class,
        "status": release.status,
        **extra,
    }


def audit_entry(
    action: str,
    release: ReleaseRequest,
    application: Application,
    version: AppVersion,
    actor_id: uuid.UUID | None,
    details: dict[str, Any] | None = None,
    *,
    ip: str | None = None,
    request_id: str | None = None,
) -> AuditLog:
    """發布申請的稽核（`resource_type=release_request`）：誰、何時、應用、版本、變更類型、意見。"""
    return AuditLog(
        user_id=actor_id,
        action=action,
        resource_type=RELEASE_RESOURCE,
        resource_id=str(release.id),
        ip=ip,
        request_id=request_id,
        details=sanitize_details(
            {
                "application_id": application.id,
                "application_code": application.code,
                "app_version_id": version.id,
                "version": version.version,
                "base_version_id": release.base_version_id,
                "change_class": release.change_class,
                "status": release.status,
                **(details or {}),
            }
        ),
    )


# ---- 一次做完一個動作的副作用 ----


class ReleaseEffects:
    """同一個交易裡累積一個動作的副作用；`sse_events` 由呼叫端 commit 後推播。"""

    def __init__(
        self,
        session: AsyncSession,
        release: ReleaseRequest,
        application: Application,
        project: Project,
        version: AppVersion,
        base: AppVersion | None,
        *,
        ip: str | None = None,
        request_id: str | None = None,
    ) -> None:
        self.session = session
        self.release = release
        self.application = application
        self.project = project
        self.version = version
        self.base = base
        self.ip = ip
        self.request_id = request_id
        self.sse_events: list[TaskEvent] = []

    def audit(
        self, action: str, actor_id: uuid.UUID | None, details: dict[str, Any] | None = None
    ) -> None:
        self.session.add(
            audit_entry(
                action,
                self.release,
                self.application,
                self.version,
                actor_id,
                details,
                ip=self.ip,
                request_id=self.request_id,
            )
        )

    async def event(self, event_type: str, actor_id: uuid.UUID | None, **extra: Any) -> None:
        data = release_summary(
            self.release, self.application, self.project, self.version, self.base
        )
        data.update(extra)
        await emit_event(
            self.session,
            event_type,
            project_id=self.project.id,
            actor_user_id=actor_id,
            data=data,
        )

    async def sse(self, event_type: EventType, **extra: Any) -> None:
        self.sse_events.append(
            await record_event(
                self.session,
                task_id=None,
                project_id=self.project.id,
                event_type=event_type,
                payload=sse_payload(self.release, self.application, self.version, **extra),
            )
        )

    async def notify(
        self,
        text: str,
        recipients: Iterable[uuid.UUID | None],
        *,
        exclude: Iterable[uuid.UUID | None] = (),
        body: str | None = None,
    ) -> int:
        targets = _unique(recipients, exclude)
        return await notify(
            self.session,
            release_message(self.release, self.application, self.version, text, body),
            targets,
        )

    async def owners(self) -> list[uuid.UUID]:
        return await project_owner_ids(self.session, self.project.id)

    async def it_admins(self) -> list[uuid.UUID]:
        return await it_admin_ids(self.session)


async def load_effects(
    session: AsyncSession,
    release: ReleaseRequest,
    *,
    ip: str | None = None,
    request_id: str | None = None,
) -> ReleaseEffects:
    application = await session.get(Application, release.application_id)
    version = await session.get(AppVersion, release.app_version_id)
    assert application is not None and version is not None  # noqa: S101 - FK 保證
    project = await session.get(Project, application.project_id)
    assert project is not None  # noqa: S101 - FK 保證
    base = (
        await session.get(AppVersion, release.base_version_id)
        if release.base_version_id is not None
        else None
    )
    return ReleaseEffects(
        session, release, application, project, version, base, ip=ip, request_id=request_id
    )


# ---- 正式環境回復完成（worker 呼叫） ----


def rollback_message(
    application: Application,
    from_version: int | None,
    to_version: int,
    *,
    succeeded: bool,
    triggered_by: str,
) -> NotificationMessage:
    how = {
        "auto_rollback": "部署當下自動回復",
        "maintenance": "觀察期自動回復",
        "user": "手動回復",
    }.get(triggered_by, "回復")
    origin = f"v{from_version} → " if from_version is not None else ""
    result = "完成" if succeeded else "失敗"
    return NotificationMessage(
        category=RELEASE_CATEGORY,
        title=f"［正式環境{how}{result}］{application.name} {origin}v{to_version}"[:200],
        body=None if succeeded else "回復沒有成功，正式環境維持原本的版本；請查看部署紀錄",
        severity=None if succeeded else "high",
        resource_type="application",
        resource_id=str(application.id),
        link=application_releases_link(application.id),
    )
