"""平台內通知（#48 的最小版本）與通知管道介面。

- 目前只有一個管道 `InAppChannel`：寫 `notifications` 表，使用者用 `GET /api/v1/notifications`
  讀取、標記已讀。
- `NotificationChannel` 是給 Phase 6（Teams、Email）接上的介面：實作 `code` 與 `send()` 後加進
  `default_channels()` 即可，異常紀錄的呼叫端不用改。
- 異常通知（`notify_incident`）：critical／high 的異常建立時，寄給所有有 `ops.incidents.manage`
  的啟用中使用者（System Admin、IT Admin）。靜音時段由呼叫端（`incidents.report_incident`）判斷。
- 待人工處置通知（`notify_waiting_human`，#57）：Maintenance Agent 診斷未完成、需要看資料、
  白名單動作被拒絕或驗證失敗而轉「待人工處置」時，寄給同一群人（不分嚴重度）。
- 測試用 `override_channels([...])` 換掉管道。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Incident, Notification, Permission, RolePermission, User, UserRole

INCIDENT_MANAGE_PERMISSION = "ops.incidents.manage"
INCIDENT_CATEGORY = "incident"
SEVERITY_LABELS = {"critical": "嚴重", "high": "高", "medium": "中", "low": "低"}


@dataclass(frozen=True)
class NotificationMessage:
    category: str
    title: str
    body: str | None = None
    severity: str | None = None
    resource_type: str | None = None
    resource_id: str | None = None
    link: str | None = None


class NotificationChannel(Protocol):
    code: str

    async def send(
        self, session: AsyncSession, message: NotificationMessage, recipients: Sequence[uuid.UUID]
    ) -> int:
        """送出通知，回傳成功送達的人數（在呼叫端的交易裡執行）。"""
        ...


class InAppChannel:
    code = "in_app"

    async def send(
        self, session: AsyncSession, message: NotificationMessage, recipients: Sequence[uuid.UUID]
    ) -> int:
        for user_id in recipients:
            session.add(
                Notification(
                    user_id=user_id,
                    category=message.category,
                    severity=message.severity,
                    title=message.title[:200],
                    body=message.body,
                    resource_type=message.resource_type,
                    resource_id=message.resource_id,
                    link=message.link,
                )
            )
        await session.flush()
        return len(recipients)


_override: list[NotificationChannel] | None = None


def default_channels() -> list[NotificationChannel]:
    if _override is not None:
        return list(_override)
    return [InAppChannel()]


@contextmanager
def override_channels(channels: Sequence[NotificationChannel]) -> Iterator[None]:
    global _override
    previous = _override
    _override = list(channels)
    try:
        yield
    finally:
        _override = previous


@dataclass(frozen=True)
class Delivery:
    channels: tuple[str, ...]
    recipients: int


async def users_with_permission(session: AsyncSession, code: str) -> list[uuid.UUID]:
    rows = await session.scalars(
        select(User.id)
        .join(UserRole, UserRole.user_id == User.id)
        .join(RolePermission, RolePermission.role_id == UserRole.role_id)
        .join(Permission, Permission.id == RolePermission.permission_id)
        .where(Permission.code == code, User.status == "active")
        .distinct()
        .order_by(User.id)
    )
    return list(rows)


def incident_message(incident: Incident) -> NotificationMessage:
    label = SEVERITY_LABELS.get(incident.severity, incident.severity)
    return NotificationMessage(
        category=INCIDENT_CATEGORY,
        title=f"［{label}］{incident.title}",
        body=incident.summary,
        severity=incident.severity,
        resource_type="incident",
        resource_id=str(incident.id),
        link=f"/ops/incidents/{incident.id}",
    )


async def notify_incident(session: AsyncSession, incident: Incident) -> Delivery:
    recipients = await users_with_permission(session, INCIDENT_MANAGE_PERMISSION)
    message = incident_message(incident)
    delivered = 0
    channels: list[str] = []
    for channel in default_channels():
        delivered = max(delivered, await channel.send(session, message, recipients))
        channels.append(channel.code)
    return Delivery(tuple(channels), delivered)


async def notify_waiting_human(session: AsyncSession, incident: Incident, reason: str) -> Delivery:
    recipients = await users_with_permission(session, INCIDENT_MANAGE_PERMISSION)
    message = NotificationMessage(
        category=INCIDENT_CATEGORY,
        title=f"［待人工處置］{incident.title}",
        body=reason,
        severity=incident.severity,
        resource_type="incident",
        resource_id=str(incident.id),
        link=f"/ops/incidents/{incident.id}",
    )
    delivered = 0
    channels: list[str] = []
    for channel in default_channels():
        delivered = max(delivered, await channel.send(session, message, recipients))
        channels.append(channel.code)
    return Delivery(tuple(channels), delivered)
