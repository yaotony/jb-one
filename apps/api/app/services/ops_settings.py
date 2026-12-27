"""維運設定（`ops_settings`，#57）：自動修復總開關、每小時上限預設、各白名單動作的啟用與上限。

- key-value 表；沒有那一列時用程式碼的預設值（`OpsConfig`：`OPS_AUTO_REMEDIATION_ENABLED`、
  `OPS_REMEDIATION_HOURLY_LIMIT`），所以新環境不用 seed。
- `actions` 只存白名單裡有的動作：`{code: {"enabled": bool, "hourly_limit": int | null}}`；
  白名單本身固定在程式碼（`app.services.remediation.registry`），這裡**不能新增動作**——
  `update_settings` 遇到不認得的代碼丟 `UnknownActionError`（API 400）。
- `hourly_limit` 為 null 表示沿用 `hourly_limit_default`（動作模組也可以宣告自己的預設）。
- `observation`（P7-h #60）：正式發布後的觀察期 `{minutes, failure_threshold}`；沒有那一列時用
  `PROD_OBSERVATION_MINUTES`（預設 10，0＝不觀察）、`PROD_OBSERVATION_FAILURE_THRESHOLD`（預設 3）。
- `notification_routing`（P7-h #60）：異常嚴重度對應的通知管道與 Teams／Email 用的外部連線，
  格式與預設見 `app.services.notification_routing`。指定的連線必須存在且類型正確（否則
  `InvalidSettingError`，API 422）。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ops_config import OpsConfig
from app.models import ExternalConnection, OpsSetting
from app.services.notification_routing import (
    CONNECTION_TYPES,
    ROUTING_KEY,
    NotificationRouting,
    merge_routing,
    parse_routing,
)
from app.services.remediation.registry import ACTIONS

AUTO_REMEDIATION_KEY = "auto_remediation_enabled"
HOURLY_LIMIT_KEY = "hourly_limit_default"
ACTIONS_KEY = "actions"
OBSERVATION_KEY = "observation"
HOURLY_LIMIT_MIN = 1
HOURLY_LIMIT_MAX = 20
OBSERVATION_MINUTES_MAX = 1440
OBSERVATION_THRESHOLD_MIN = 1
OBSERVATION_THRESHOLD_MAX = 20


class UnknownActionError(Exception):
    def __init__(self, codes: list[str]) -> None:
        super().__init__(f"不在白名單裡的動作：{', '.join(codes)}")
        self.codes = codes


class InvalidSettingError(Exception):
    """設定值不合法（例如通知路由指定的連線不存在或類型不對）；API 回 422。"""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


@dataclass(frozen=True)
class ObservationSettings:
    """正式發布後的觀察期（P7-h #60）。`minutes` 為 0 表示不觀察。"""

    minutes: int
    failure_threshold: int


@dataclass(frozen=True)
class ActionSetting:
    enabled: bool = True
    hourly_limit: int | None = None


@dataclass(frozen=True)
class RemediationSettings:
    auto_remediation_enabled: bool
    hourly_limit_default: int
    actions: dict[str, ActionSetting] = field(default_factory=dict)
    updated_at: datetime | None = None
    updated_by: uuid.UUID | None = None
    observation: ObservationSettings = field(
        default_factory=lambda: ObservationSettings(minutes=10, failure_threshold=3)
    )
    notification_routing: NotificationRouting = field(default_factory=NotificationRouting)

    def action(self, code: str) -> ActionSetting:
        return self.actions.get(code, ActionSetting())

    def enabled(self, code: str) -> bool:
        return self.action(code).enabled

    def limit_for(self, code: str) -> int:
        """生效的每小時上限：設定值 → 動作模組宣告的預設 → 全域預設。"""
        setting = self.action(code).hourly_limit
        if setting is not None:
            return setting
        action = ACTIONS.get(code)
        if action is not None and action.default_hourly_limit is not None:
            return action.default_hourly_limit
        return self.hourly_limit_default


def _bool(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _limit(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return min(max(value, HOURLY_LIMIT_MIN), HOURLY_LIMIT_MAX)
    return None


def _int_in(value: Any, low: int, high: int) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return min(max(value, low), high)
    return None


def _observation(value: Any, config: OpsConfig) -> ObservationSettings:
    data = value if isinstance(value, dict) else {}
    minutes = _int_in(data.get("minutes"), 0, OBSERVATION_MINUTES_MAX)
    threshold = _int_in(
        data.get("failure_threshold"), OBSERVATION_THRESHOLD_MIN, OBSERVATION_THRESHOLD_MAX
    )
    return ObservationSettings(
        minutes=config.prod_observation_minutes if minutes is None else minutes,
        failure_threshold=config.prod_observation_failure_threshold
        if threshold is None
        else threshold,
    )


async def load_observation(session: AsyncSession, config: OpsConfig) -> ObservationSettings:
    row = await session.get(OpsSetting, OBSERVATION_KEY)
    return _observation(None if row is None else row.value, config)


async def load_settings(session: AsyncSession, config: OpsConfig) -> RemediationSettings:
    rows = {row.key: row for row in await session.scalars(select(OpsSetting))}
    auto = rows.get(AUTO_REMEDIATION_KEY)
    limit = rows.get(HOURLY_LIMIT_KEY)
    raw_actions = rows.get(ACTIONS_KEY)
    actions: dict[str, ActionSetting] = {}
    stored = raw_actions.value if raw_actions is not None else {}
    for code in ACTIONS:
        item = stored.get(code) if isinstance(stored, dict) else None
        item = item if isinstance(item, dict) else {}
        actions[code] = ActionSetting(
            enabled=_bool(item.get("enabled"), True), hourly_limit=_limit(item.get("hourly_limit"))
        )
    latest = max(rows.values(), key=lambda r: r.updated_at, default=None)
    return RemediationSettings(
        auto_remediation_enabled=_bool(
            auto.value if auto else None, config.ops_auto_remediation_enabled
        ),
        hourly_limit_default=_limit(limit.value if limit else None)
        or config.ops_remediation_hourly_limit,
        actions=actions,
        updated_at=None if latest is None else latest.updated_at,
        updated_by=None if latest is None else latest.updated_by,
        observation=_observation(
            rows[OBSERVATION_KEY].value if OBSERVATION_KEY in rows else None, config
        ),
        notification_routing=parse_routing(
            rows[ROUTING_KEY].value if ROUTING_KEY in rows else None
        ),
    )


@dataclass(frozen=True)
class SettingsPatch:
    auto_remediation_enabled: bool | None = None
    hourly_limit_default: int | None = None
    actions: Mapping[str, Mapping[str, Any]] | None = None
    observation: Mapping[str, int] | None = None
    notification_routing: Mapping[str, Any] | None = None


async def _check_connection(
    session: AsyncSession, channel: str, connection_id: uuid.UUID | None
) -> None:
    if connection_id is None:
        return
    row = await session.get(ExternalConnection, connection_id)
    field_name = f"notification_routing.{channel}_connection_id"
    if row is None:
        raise InvalidSettingError(field_name, "找不到這條外部連線")
    expected = CONNECTION_TYPES[channel]
    if row.type != expected:
        raise InvalidSettingError(
            field_name, f"{channel} 通知需要 {expected} 類型的連線（這條是 {row.type}）"
        )


async def _upsert(session: AsyncSession, key: str, value: Any, user_id: uuid.UUID | None) -> None:
    stmt = insert(OpsSetting).values(key=key, value=value, updated_by=user_id)
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=[OpsSetting.key],
            set_={
                "value": stmt.excluded.value,
                "updated_by": user_id,
                "updated_at": stmt.excluded.updated_at,
            },
        )
    )


async def update_settings(
    session: AsyncSession,
    config: OpsConfig,
    patch: SettingsPatch,
    *,
    user_id: uuid.UUID | None,
) -> tuple[RemediationSettings, list[dict[str, Any]]]:
    """套用變更（在呼叫端的交易裡）；回傳新設定與 `[{field, from, to}]`（給稽核）。"""
    if patch.actions:
        unknown = sorted(set(patch.actions) - set(ACTIONS))
        if unknown:
            raise UnknownActionError(unknown)
    current = await load_settings(session, config)
    changes: list[dict[str, Any]] = []
    if (
        patch.auto_remediation_enabled is not None
        and patch.auto_remediation_enabled != current.auto_remediation_enabled
    ):
        await _upsert(session, AUTO_REMEDIATION_KEY, patch.auto_remediation_enabled, user_id)
        changes.append(
            {
                "field": AUTO_REMEDIATION_KEY,
                "from": current.auto_remediation_enabled,
                "to": patch.auto_remediation_enabled,
            }
        )
    if (
        patch.hourly_limit_default is not None
        and patch.hourly_limit_default != current.hourly_limit_default
    ):
        await _upsert(session, HOURLY_LIMIT_KEY, patch.hourly_limit_default, user_id)
        changes.append(
            {
                "field": HOURLY_LIMIT_KEY,
                "from": current.hourly_limit_default,
                "to": patch.hourly_limit_default,
            }
        )
    if patch.actions:
        merged = {
            code: {"enabled": s.enabled, "hourly_limit": s.hourly_limit}
            for code, s in current.actions.items()
        }
        for code, values in patch.actions.items():
            for key in ("enabled", "hourly_limit"):
                if key not in values:
                    continue
                before = merged[code][key]
                after = values[key]
                if before != after:
                    merged[code][key] = after
                    changes.append({"field": f"actions.{code}.{key}", "from": before, "to": after})
        if any(c["field"].startswith(f"{ACTIONS_KEY}.") for c in changes):
            await _upsert(session, ACTIONS_KEY, merged, user_id)
    if patch.observation:
        before_obs = {
            "minutes": current.observation.minutes,
            "failure_threshold": current.observation.failure_threshold,
        }
        after_obs = {**before_obs, **dict(patch.observation)}
        for key in ("minutes", "failure_threshold"):
            if before_obs[key] != after_obs[key]:
                changes.append(
                    {
                        "field": f"{OBSERVATION_KEY}.{key}",
                        "from": before_obs[key],
                        "to": after_obs[key],
                    }
                )
        if after_obs != before_obs:
            await _upsert(session, OBSERVATION_KEY, after_obs, user_id)
    if patch.notification_routing:
        routing = merge_routing(current.notification_routing, patch.notification_routing)
        await _check_connection(session, "teams", routing.teams_connection_id)
        await _check_connection(session, "email", routing.email_connection_id)
        before_value = current.notification_routing.as_value()
        after_value = routing.as_value()
        for severity, channels in after_value["severities"].items():
            if before_value["severities"][severity] != channels:
                changes.append(
                    {
                        "field": f"{ROUTING_KEY}.severities.{severity}",
                        "from": before_value["severities"][severity],
                        "to": channels,
                    }
                )
        for key in ("teams_connection_id", "email_connection_id"):
            if before_value[key] != after_value[key]:
                changes.append(
                    {
                        "field": f"{ROUTING_KEY}.{key}",
                        "from": before_value[key],
                        "to": after_value[key],
                    }
                )
        if after_value != before_value:
            await _upsert(session, ROUTING_KEY, after_value, user_id)
    await session.flush()
    session.expire_all()
    return await load_settings(session, config), changes
