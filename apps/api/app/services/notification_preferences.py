"""通知偏好（P6-c，#63）：使用者 × Project × 事件型別 × 管道。

規則：
- 沒有任何一列＝全部開啟（預設全開）。
- 判斷某個 (Project, 事件, 管道)：越具體的列越優先
  (Project, 事件) > (Project, 全部事件) > (全部專案, 事件) > (全部專案, 全部事件) > 預設開。
- `PUT /me/notification-preferences` 整份取代這個使用者的所有列，每次變更寫稽核
  `notification.preferences_updated`（只記筆數與變更的鍵，不記其他使用者資料）。

收件人解析（`services/recipients.py`）與寄送（`services/notification_delivery.py`）都用
`effective_channels` 過濾，關閉的管道不送。
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models import NotificationPreference, Project
from app.schemas.common import ErrorCode
from app.schemas.notifications import (
    CHANNEL_LABELS,
    CHANNELS,
    Option,
    PreferenceItem,
    PreferencesData,
    PreferencesUpdate,
)
from app.services.audit import AuditRecorder
from app.services.events import EVENT_LABELS, EVENT_TYPES, TARGETED_ONLY_EVENT_TYPES

PREFERENCES_UPDATED = "notification.preferences_updated"
RESOURCE = "notification_preferences"

# 可以設定偏好的事件（排程 tick 不會通知人，不列入）
NOTIFIABLE_EVENT_TYPES: tuple[str, ...] = tuple(
    code for code in EVENT_TYPES if code not in TARGETED_ONLY_EVENT_TYPES
)

PreferenceKey = tuple[uuid.UUID | None, str | None, str]


def _key(row: NotificationPreference | PreferenceItem) -> PreferenceKey:
    return (row.project_id, row.event_type, row.channel)


def is_enabled(
    rows: Iterable[NotificationPreference],
    *,
    project_id: uuid.UUID | None,
    event_type: str | None,
    channel: str,
) -> bool:
    table = {_key(row): row.enabled for row in rows}
    candidates: list[PreferenceKey] = []
    if project_id is not None:
        if event_type is not None:
            candidates.append((project_id, event_type, channel))
        candidates.append((project_id, None, channel))
    if event_type is not None:
        candidates.append((None, event_type, channel))
    candidates.append((None, None, channel))
    for candidate in candidates:
        if candidate in table:
            return table[candidate]
    return True


def effective_channels(
    rows: Iterable[NotificationPreference],
    *,
    project_id: uuid.UUID | None,
    event_type: str | None,
    channels: Sequence[str],
) -> list[str]:
    materialized = list(rows)
    return [
        channel
        for channel in channels
        if is_enabled(materialized, project_id=project_id, event_type=event_type, channel=channel)
    ]


async def load_preferences(
    session: AsyncSession, user_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, list[NotificationPreference]]:
    ids = list(dict.fromkeys(user_ids))
    result: dict[uuid.UUID, list[NotificationPreference]] = defaultdict(list)
    if not ids:
        return result
    rows = await session.scalars(
        select(NotificationPreference).where(NotificationPreference.user_id.in_(ids))
    )
    for row in rows.all():
        result[row.user_id].append(row)
    return result


def _item(row: NotificationPreference) -> PreferenceItem:
    return PreferenceItem(
        project_id=row.project_id,
        event_type=row.event_type,
        channel=row.channel,
        enabled=row.enabled,
    )


def _data(rows: Iterable[NotificationPreference]) -> PreferencesData:
    ordered = sorted(
        rows,
        key=lambda row: (
            row.project_id is not None,
            str(row.project_id or ""),
            row.event_type is not None,
            row.event_type or "",
            row.channel,
        ),
    )
    return PreferencesData(
        channels=[Option(code=code, label=CHANNEL_LABELS[code]) for code in CHANNELS],
        event_types=[
            Option(code=code, label=EVENT_LABELS.get(code, code)) for code in NOTIFIABLE_EVENT_TYPES
        ],
        preferences=[_item(row) for row in ordered],
    )


def _invalid(loc: list[str | int], msg: str) -> AppError:
    return AppError(
        422,
        ErrorCode.VALIDATION_ERROR,
        "請求資料驗證失敗",
        details=[{"loc": ["body", *loc], "msg": msg, "type": "value_error"}],
    )


class NotificationPreferenceService:
    def __init__(self, session: AsyncSession, audit: AuditRecorder) -> None:
        self._session = session
        self._audit = audit

    async def _rows(self, user_id: uuid.UUID) -> list[NotificationPreference]:
        rows = await self._session.scalars(
            select(NotificationPreference).where(NotificationPreference.user_id == user_id)
        )
        return list(rows.all())

    async def get(self, user_id: uuid.UUID) -> PreferencesData:
        return _data(await self._rows(user_id))

    async def _validate(self, payload: PreferencesUpdate) -> None:
        project_ids = {item.project_id for item in payload.preferences if item.project_id}
        for index, item in enumerate(payload.preferences):
            if item.event_type is not None and item.event_type not in NOTIFIABLE_EVENT_TYPES:
                raise _invalid(
                    ["preferences", index, "event_type"],
                    f"事件型別必須是 {', '.join(NOTIFIABLE_EVENT_TYPES)} 之一（或 null＝全部）",
                )
        if project_ids:
            existing = set(
                await self._session.scalars(select(Project.id).where(Project.id.in_(project_ids)))
            )
            for index, item in enumerate(payload.preferences):
                if item.project_id is not None and item.project_id not in existing:
                    raise _invalid(["preferences", index, "project_id"], "找不到這個專案")

    async def replace(self, user_id: uuid.UUID, payload: PreferencesUpdate) -> PreferencesData:
        await self._validate(payload)
        before = {_key(row): row.enabled for row in await self._rows(user_id)}
        after = {_key(item): item.enabled for item in payload.preferences}
        await self._session.execute(
            delete(NotificationPreference).where(NotificationPreference.user_id == user_id)
        )
        for item in payload.preferences:
            self._session.add(
                NotificationPreference(
                    user_id=user_id,
                    project_id=item.project_id,
                    event_type=item.event_type,
                    channel=item.channel,
                    enabled=item.enabled,
                )
            )
        await self._session.commit()
        changed = sorted(
            {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)},
            key=lambda key: (str(key[0] or ""), key[1] or "", key[2]),
        )
        if changed:
            await self._audit.record(
                PREFERENCES_UPDATED,
                RESOURCE,
                user_id,
                {
                    "count": len(after),
                    "changed": [
                        {
                            "project_id": None if key[0] is None else str(key[0]),
                            "event_type": key[1],
                            "channel": key[2],
                            "enabled": after.get(key),
                        }
                        for key in changed
                    ],
                },
            )
        return _data(await self._rows(user_id))
