"""異常通知的嚴重度路由（P7-h #60）：哪個嚴重度送哪些管道。

存在 `ops_settings` 的 `notification_routing` 這一列（IT Admin 在「維運中心 › 維運設定」改，
`PUT /ops/settings`）；沒有那一列時用程式碼的預設值：

| 嚴重度 | 預設管道 |
|---|---|
| critical、high | 平台內通知＋Teams＋Email |
| medium、low | 只有平台內通知 |

- 管道：`in_app`（`notifications` 表，鈴鐺）、`teams`、`email`（P6-c 的 `NotificationSender`）。
- Teams／Email 要另外指定外部連線（`teams_connection_id` 是 `teams_webhook`、`email_connection_id`
  是 `smtp`）；沒指定時那個管道不送（時間軸的 `notified` 事件不會列出它）。異常是平台告警，
  **不看使用者的通知偏好、不受連線的允許 Project 清單限制**（與 P6-c 的投遞告警相同）。
- 收件人一律是有 `ops.incidents.manage` 的啟用中使用者（System Admin、IT Admin）。
- Teams／Email 不在異常的交易裡寄：先寫 `incident_notifications`（pending），ops-worker 掃描時寄出
  （`app.services.incident_delivery`）。

這個模組只 import model，`notifications`、`ops_settings` 都依賴它（避免循環 import）。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import OpsSetting

ROUTING_KEY = "notification_routing"
IN_APP = "in_app"
TEAMS = "teams"
EMAIL = "email"
CHANNELS: tuple[str, ...] = (IN_APP, TEAMS, EMAIL)
EXTERNAL_CHANNELS: tuple[str, ...] = (TEAMS, EMAIL)
SEVERITIES: tuple[str, ...] = ("critical", "high", "medium", "low")
# 外部連線的類型（與 notification_delivery.CONNECTION_TYPES 相同）
CONNECTION_TYPES = {TEAMS: "teams_webhook", EMAIL: "smtp"}
DEFAULT_SEVERITY_CHANNELS: dict[str, tuple[str, ...]] = {
    "critical": (IN_APP, TEAMS, EMAIL),
    "high": (IN_APP, TEAMS, EMAIL),
    "medium": (IN_APP,),
    "low": (IN_APP,),
}


def _channels(value: Any, default: tuple[str, ...]) -> tuple[str, ...]:
    if not isinstance(value, list | tuple):
        return default
    picked = {item for item in value if isinstance(item, str) and item in CHANNELS}
    return tuple(channel for channel in CHANNELS if channel in picked)


def _uuid(value: Any) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return uuid.UUID(value)
        except ValueError:
            return None
    return None


@dataclass(frozen=True)
class NotificationRouting:
    severities: dict[str, tuple[str, ...]] = field(
        default_factory=lambda: dict(DEFAULT_SEVERITY_CHANNELS)
    )
    teams_connection_id: uuid.UUID | None = None
    email_connection_id: uuid.UUID | None = None

    def channels_for(self, severity: str) -> tuple[str, ...]:
        return self.severities.get(severity, DEFAULT_SEVERITY_CHANNELS.get(severity, (IN_APP,)))

    def connection_for(self, channel: str) -> uuid.UUID | None:
        if channel == TEAMS:
            return self.teams_connection_id
        if channel == EMAIL:
            return self.email_connection_id
        return None

    def as_value(self) -> dict[str, Any]:
        """存進 `ops_settings.value` 的 JSON。"""
        return {
            "severities": {severity: list(self.channels_for(severity)) for severity in SEVERITIES},
            "teams_connection_id": None
            if self.teams_connection_id is None
            else str(self.teams_connection_id),
            "email_connection_id": None
            if self.email_connection_id is None
            else str(self.email_connection_id),
        }


def parse_routing(value: Any) -> NotificationRouting:
    """讀 `ops_settings.value`；格式不對的部分用預設值（不丟例外）。"""
    data: Mapping[str, Any] = value if isinstance(value, Mapping) else {}
    raw = data.get("severities")
    stored: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    return NotificationRouting(
        severities={
            severity: _channels(stored.get(severity), DEFAULT_SEVERITY_CHANNELS[severity])
            for severity in SEVERITIES
        },
        teams_connection_id=_uuid(data.get("teams_connection_id")),
        email_connection_id=_uuid(data.get("email_connection_id")),
    )


async def load_routing(session: AsyncSession) -> NotificationRouting:
    row = await session.get(OpsSetting, ROUTING_KEY)
    return parse_routing(None if row is None else row.value)


def merge_routing(current: NotificationRouting, patch: Mapping[str, Any]) -> NotificationRouting:
    """套用 `PUT /ops/settings` 的 `notification_routing`（只改有給的鍵；驗證由呼叫端做）。"""
    severities = dict(current.severities)
    raw = patch.get("severities")
    if isinstance(raw, Mapping):
        for severity, channels in raw.items():
            if severity in SEVERITIES and channels is not None:
                severities[severity] = _channels(list(channels), current.channels_for(severity))
    teams = current.teams_connection_id
    email = current.email_connection_id
    if "teams_connection_id" in patch:
        teams = _uuid(patch["teams_connection_id"])
    if "email_connection_id" in patch:
        email = _uuid(patch["email_connection_id"])
    return NotificationRouting(severities, teams, email)
