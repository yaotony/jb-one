"""事件投遞連續失敗告警（P6-a 的稽核 → P6-c 的 Email／Teams，#63）。

投遞程序（`event_delivery.OutboxDispatcher`）寫完稽核 `automation.delivery_failed`、交易 commit 之後
呼叫 `AutomationAlerter`：

- 收件人：所有 active、具 `automation.manage` 權限的使用者（內建是 System Admin、IT Admin）。
- 管道：`AUTOMATION_ALERT_CONNECTION_ID` 指定的外部連線
  （`smtp` → 每人一封、`teams_webhook` → 頻道一則）；
  沒設定就只有稽核（投遞程序不會建立這個物件）。
- 這是系統告警：**不看通知偏好、不受連線的允許 Project 清單限制**
  （連線由 IT Admin 以環境變數指定）；
  測試環境改寄規則一樣套用。寄送結果寫 `notification_deliveries`，失敗寫稽核。
- 任何錯誤只記日誌，不影響投遞程序。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import NotificationSettings
from app.core.logging import get_logger
from app.models import ExternalConnection, Permission, RolePermission, User, UserRole
from app.schemas.notifications import RecipientRef, RenderedContent
from app.services.integration_crypto import CredentialCipher
from app.services.integration_probe import ConnectionProber
from app.services.notification_delivery import CONNECTION_TYPES, NotificationSender, SendInput
from app.services.notification_render import Highlight, NotificationContent, render

logger = get_logger(__name__)

MANAGE_PERMISSION = "automation.manage"
ALERT_EVENT_TYPE = "automation.delivery_failed"


def alert_content(details: dict[str, Any], *, link_base: str) -> NotificationContent:
    highlights = [
        Highlight("通道", str(details.get("channel", "n8n"))),
        Highlight("連續失敗次數", str(details.get("consecutive_failures", ""))),
        Highlight("開始失敗時間", str(details.get("failing_since", ""))),
        Highlight("待投遞事件", str(details.get("pending_events", ""))),
        Highlight("最後錯誤", str(details.get("last_error", ""))[:200]),
    ]
    return NotificationContent(
        event_label="事件投遞連續失敗",
        headline="自動化事件投遞到 n8n 連續失敗，請檢查 n8n 服務",
        project_name="jb-one 平台告警",
        highlights=highlights,
        link=f"{link_base}/automation/flows",
    )


async def automation_managers(session: AsyncSession) -> list[User]:
    rows = await session.scalars(
        select(User)
        .join(UserRole, UserRole.user_id == User.id)
        .join(RolePermission, RolePermission.role_id == UserRole.role_id)
        .join(Permission, Permission.id == RolePermission.permission_id)
        .where(Permission.code == MANAGE_PERMISSION, User.status == "active")
        .distinct()
        .order_by(User.employee_no)
    )
    return list(rows.all())


class AutomationAlerter:
    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        settings: NotificationSettings,
        cipher: CredentialCipher,
        prober: ConnectionProber,
        *,
        link_base: str,
    ) -> None:
        assert settings.automation_alert_connection_id is not None  # noqa: S101 - 呼叫端先檢查
        self._factory = factory
        self._settings = settings
        self._cipher = cipher
        self._prober = prober
        self._connection_id: uuid.UUID = settings.automation_alert_connection_id
        self._link_base = link_base.rstrip("/")

    async def __call__(self, details: dict[str, Any]) -> None:
        try:
            await self._send(details)
        except Exception:
            logger.exception("automation_alert_send_failed")

    async def _send(self, details: dict[str, Any]) -> None:
        async with self._factory() as session:
            connection = await session.get(ExternalConnection, self._connection_id)
            if connection is None:
                logger.warning("automation_alert_connection_missing")
                return
            channel = next(
                (name for name, kind in CONNECTION_TYPES.items() if kind == connection.type), None
            )
            if channel is None:
                logger.warning("automation_alert_connection_type_invalid", type=connection.type)
                return
            managers = await automation_managers(session)
            if not managers:
                logger.warning("automation_alert_no_recipients")
                return
            content = alert_content(details, link_base=self._link_base)
            if channel == "teams":
                content.greeting = "、".join(user.username for user in managers)
            rendered = render(channel, content)
            result = await NotificationSender(
                session, self._cipher, self._prober, self._settings
            ).send(
                SendInput(
                    channel=channel,
                    connection_id=connection.id,
                    recipients=[
                        RecipientRef(user_id=user.id, display_name=user.username, email=user.email)
                        for user in managers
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
            logger.info(
                "automation_alert_sent",
                channel=channel,
                sent=result.sent,
                failed=result.failed,
                skipped=result.skipped,
            )
