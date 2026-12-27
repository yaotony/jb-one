"""寄出異常的 Teams／Email 待寄清單（P7-h #60）。

`notifications.notify_incident`／`notify_waiting_human` 依通知路由在異常的交易裡寫
`incident_notifications`（pending）；ops-worker 每次掃描（`OPS_MONITOR_INTERVAL_SECONDS`）呼叫
`deliver_pending` 寄出：

1. 一次最多 `BATCH_SIZE` 筆、依建立時間；認領時 `attempts + 1` 並 commit（`FOR UPDATE SKIP LOCKED`，
   ops-worker 只有一個實例，這只是保險）。寄到一半程序中斷時那一筆還是 pending，下次再寄
   （至少一次；Teams 可能多一則）。
2. 收件人：有 `ops.incidents.manage` 的啟用中使用者；版型用 P6-c 的 `notification_render`
   （Teams Adaptive Card、Email HTML＋純文字），連結是
   `<WEB_BASE_URL 或 FRONTEND_URL>/ops/incidents/<id>`。
3. 用 `NotificationSender.send(..., enforce_project=False)` 寄（系統告警：不看通知偏好、不受連線的
   允許 Project 清單限制；測試環境改寄照樣套用）；每一封照常寫 `notification_deliveries`，失敗寫稽核
   `notification.delivery_failed`。
4. 結果：有任何一封寄出 → `sent`；全部 skipped（例如沒有 email、不在白名單）→ `skipped`；
   失敗（連線停用、解密失敗、SMTP／Webhook 錯誤）→ 還沒到 `MAX_ATTEMPTS` 次就留在 pending 下次重試，
   到了就 `failed`（`last_error` 記原因，不含憑證）。連線已刪除 → `skipped`。
   沒有設定 `INTEGRATIONS_ENCRYPTION_KEY`（解不開任何連線）→ 直接 `failed`。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import NotificationSettings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import Incident, IncidentNotification, User
from app.schemas.notifications import RecipientRef, RenderedContent
from app.services.integration_crypto import CredentialCipher
from app.services.integration_probe import ConnectionProber
from app.services.notification_delivery import NotificationSender, SendInput
from app.services.notification_render import Highlight, NotificationContent, render
from app.services.notifications import (
    INCIDENT_MANAGE_PERMISSION,
    SEVERITY_LABELS,
    users_with_permission,
)

logger = get_logger(__name__)

BATCH_SIZE = 20
MAX_ATTEMPTS = 3
_ERROR_MAX = 500
KIND_LABELS = {"created": "異常通知", "waiting_human": "異常待人工處置"}


@dataclass(frozen=True)
class DeliveryReport:
    sent: int = 0
    failed: int = 0
    skipped: int = 0
    retrying: int = 0


async def _claim(factory: async_sessionmaker[AsyncSession]) -> list[uuid.UUID]:
    async with factory() as session:
        rows = list(
            (
                await session.scalars(
                    select(IncidentNotification)
                    .where(IncidentNotification.status == "pending")
                    .order_by(IncidentNotification.created_at, IncidentNotification.id)
                    .limit(BATCH_SIZE)
                    .with_for_update(skip_locked=True)
                )
            ).all()
        )
        for row in rows:
            row.attempts += 1
        ids = [row.id for row in rows]
        await session.commit()
    return ids


def _content(
    row: IncidentNotification, incident: Incident | None, link_base: str
) -> NotificationContent:
    severity = SEVERITY_LABELS.get(row.severity, row.severity)
    highlights = [Highlight("嚴重度", severity)]
    if incident is not None:
        highlights.append(Highlight("規則", incident.rule_code))
        if incident.target:
            highlights.append(Highlight("目標", incident.target))
        if incident.service:
            highlights.append(Highlight("服務", incident.service))
        highlights.append(Highlight("狀態", incident.status))
    if row.body:
        highlights.append(Highlight("說明", row.body))
    return NotificationContent(
        event_label=KIND_LABELS.get(row.kind, "異常通知"),
        headline=row.title,
        project_name="jb-one 平台告警",
        highlights=highlights,
        link=f"{link_base}/ops/incidents/{row.incident_id}",
    )


def _finish(row: IncidentNotification, status: str, error: str | None, now: datetime) -> str:
    if status == "retry":
        row.last_error = None if error is None else error[:_ERROR_MAX]
        if row.attempts >= MAX_ATTEMPTS:
            row.status = "failed"
            return "failed"
        return "retrying"
    row.status = status
    row.last_error = None if error is None else error[:_ERROR_MAX]
    if status == "sent":
        row.sent_at = now
    return status


async def _deliver_one(
    factory: async_sessionmaker[AsyncSession],
    row_id: uuid.UUID,
    settings: NotificationSettings,
    cipher: CredentialCipher | None,
    prober: ConnectionProber,
    link_base: str,
) -> str:
    async with factory() as session:
        row = await session.get(IncidentNotification, row_id)
        if row is None or row.status != "pending":
            return "skipped"
        now = datetime.now(UTC)
        if cipher is None:
            outcome = _finish(
                row, "failed", "沒有設定 INTEGRATIONS_ENCRYPTION_KEY，無法使用外部連線", now
            )
            await session.commit()
            return outcome
        if row.connection_id is None:
            outcome = _finish(row, "skipped", "外部連線已刪除", now)
            await session.commit()
            return outcome
        incident = await session.get(Incident, row.incident_id)
        user_ids = await users_with_permission(session, INCIDENT_MANAGE_PERMISSION)
        users = (
            list((await session.scalars(select(User).where(User.id.in_(user_ids)))).all())
            if user_ids
            else []
        )
        if not users:
            outcome = _finish(row, "skipped", "沒有可通知的對象（ops.incidents.manage）", now)
            await session.commit()
            return outcome
        content = _content(row, incident, link_base)
        if row.channel == "teams":
            content.greeting = "、".join(user.username for user in users)
        rendered = render(row.channel, content)
        channel, connection_id = row.channel, row.connection_id
        try:
            # send 會 commit 這個 session（寫 notification_deliveries）；之後重新讀 row
            result = await NotificationSender(session, cipher, prober, settings).send(
                SendInput(
                    channel=channel,
                    connection_id=connection_id,
                    recipients=[
                        RecipientRef(user_id=user.id, display_name=user.username, email=user.email)
                        for user in users
                    ],
                    rendered=RenderedContent(
                        subject=rendered.subject,
                        html=rendered.html,
                        text=rendered.text,
                        card=rendered.card,
                    ),
                ),
                enforce_project=False,
            )
        except AppError as exc:
            await session.rollback()
            row = await session.get(IncidentNotification, row_id)
            assert row is not None  # noqa: S101 - 剛讀過
            outcome = _finish(row, "retry", exc.message, now)
            await session.commit()
            return outcome
        row = await session.get(IncidentNotification, row_id, populate_existing=True)
        assert row is not None  # noqa: S101 - 剛讀過
        if result.sent:
            outcome = _finish(row, "sent", None, now)
        elif result.failed:
            errors = [item.error for item in result.deliveries if item.error]
            outcome = _finish(row, "retry", errors[0] if errors else "寄送失敗", now)
        else:
            outcome = _finish(row, "skipped", "收件人全部略過（沒有 email 或不在白名單）", now)
        await session.commit()
        return outcome


async def _mark_error(
    factory: async_sessionmaker[AsyncSession], row_id: uuid.UUID, error: str
) -> str:
    try:
        async with factory() as session:
            row = await session.get(IncidentNotification, row_id, with_for_update=True)
            if row is None or row.status != "pending":
                return "skipped"
            outcome = _finish(row, "retry", error, datetime.now(UTC))
            await session.commit()
            return outcome
    except Exception:
        logger.exception("incident_notification_mark_failed", notification_id=str(row_id))
        return "retrying"


async def deliver_pending(
    factory: async_sessionmaker[AsyncSession],
    settings: NotificationSettings,
    cipher: CredentialCipher | None,
    prober: ConnectionProber,
    *,
    link_base: str,
) -> DeliveryReport:
    """寄出一批待寄的異常通知；任何一筆出錯只記日誌、不影響其他筆。"""
    counts = {"sent": 0, "failed": 0, "skipped": 0, "retrying": 0}
    for row_id in await _claim(factory):
        try:
            outcome = await _deliver_one(factory, row_id, settings, cipher, prober, link_base)
        except Exception as exc:
            logger.exception("incident_notification_failed", notification_id=str(row_id))
            outcome = await _mark_error(factory, row_id, f"寄送時發生錯誤（{type(exc).__name__}）")
        counts[outcome] = counts.get(outcome, 0) + 1
    report = DeliveryReport(**counts)
    if any(counts.values()):
        logger.info("incident_notifications_delivered", **counts)
    return report
