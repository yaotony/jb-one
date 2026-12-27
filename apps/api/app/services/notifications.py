"""平台內通知（#48）與異常的通知路由（P7-h #60）。

- 平台內管道 `InAppChannel`：寫 `notifications` 表，使用者用 `GET /api/v1/notifications`
  讀取、標記已讀。發布、回復等其他通知也用它（`default_channels()`）。
- 異常通知（`notify_incident`）：異常建立時，依嚴重度的通知路由（`notification_routing`：預設
  critical／high＝平台內＋Teams＋Email、medium／low＝只有平台內）寄給所有有
  `ops.incidents.manage` 的啟用中使用者（System Admin、IT Admin）。靜音時段由呼叫端
  （`incidents.report_incident`）判斷。Teams／Email 不在這個交易裡寄：寫一筆
  `incident_notifications`（pending），ops-worker 掃描時寄出（`incident_delivery`）。
- 待人工處置通知（`notify_waiting_human`，#57）：Maintenance Agent 診斷未完成、需要看資料、
  白名單動作被拒絕或驗證失敗而轉「待人工處置」時，同樣依該異常的嚴重度路由寄給同一群人。
- 測試用 `override_channels([...])` 換掉平台內管道。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models import (
    ExternalConnection,
    Incident,
    IncidentNotification,
    Notification,
    Permission,
    RolePermission,
    User,
    UserRole,
)
from app.services.notification_routing import (
    EXTERNAL_CHANNELS,
    IN_APP,
    NotificationRouting,
    load_routing,
)

logger = get_logger(__name__)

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


async def _route(
    session: AsyncSession,
    incident: Incident,
    message: NotificationMessage,
    kind: str,
    routing: NotificationRouting | None,
) -> Delivery:
    """依嚴重度送平台內通知、排入 Teams／Email；回傳實際送出（或排入）的管道與人數。"""
    routing = routing or await load_routing(session)
    wanted = routing.channels_for(incident.severity)
    recipients = await users_with_permission(session, INCIDENT_MANAGE_PERMISSION)
    delivered = 0
    channels: list[str] = []
    if IN_APP in wanted:
        for channel in default_channels():
            delivered = max(delivered, await channel.send(session, message, recipients))
            channels.append(channel.code)
    for code in EXTERNAL_CHANNELS:
        connection_id = routing.connection_for(code)
        if code not in wanted or connection_id is None or not recipients:
            continue
        if await session.get(ExternalConnection, connection_id) is None:
            # 路由指定的連線之後被刪除：這個管道不送，不能讓異常建立失敗
            logger.warning(
                "incident_route_connection_missing", channel=code, connection_id=str(connection_id)
            )
            continue
        session.add(
            IncidentNotification(
                incident_id=incident.id,
                kind=kind,
                channel=code,
                connection_id=connection_id,
                severity=incident.severity,
                title=message.title[:200],
                body=message.body,
            )
        )
        channels.append(code)
        delivered = max(delivered, len(recipients))
    await session.flush()
    return Delivery(tuple(channels), delivered)


async def notify_incident(
    session: AsyncSession, incident: Incident, routing: NotificationRouting | None = None
) -> Delivery:
    return await _route(session, incident, incident_message(incident), "created", routing)


async def notify_waiting_human(session: AsyncSession, incident: Incident, reason: str) -> Delivery:
    message = NotificationMessage(
        category=INCIDENT_CATEGORY,
        title=f"［待人工處置］{incident.title}",
        body=reason,
        severity=incident.severity,
        resource_type="incident",
        resource_id=str(incident.id),
        link=f"/ops/incidents/{incident.id}",
    )
    return await _route(session, incident, message, "waiting_human", None)
