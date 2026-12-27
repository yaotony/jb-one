"""通知偏好 API（#63）：任何登入者讀改自己的、預設全開、整份取代、驗證、稽核；判斷優先順序。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest

from app.models import NotificationPreference
from app.services.notification_preferences import is_enabled
from tests.conftest import ClientFactory
from tests.notification_helpers import PREFERENCES, NotifyWorld, notify_world

pytestmark = pytest.mark.integration


@pytest.fixture
async def world(
    migrated_database: str, make_auth_client: ClientFactory
) -> AsyncIterator[NotifyWorld]:
    async with notify_world(migrated_database, make_auth_client) as built:
        yield built


def _pref(
    channel: str, enabled: bool, event_type: str | None = None, project_id: Any = None
) -> NotificationPreference:
    return NotificationPreference(
        user_id=uuid.uuid4(),
        project_id=project_id,
        event_type=event_type,
        channel=channel,
        enabled=enabled,
    )


def test_most_specific_preference_wins() -> None:
    project = uuid.uuid4()
    spec = "specification.confirmed"
    assert is_enabled([], project_id=project, event_type=spec, channel="email")
    rows = [_pref("email", False)]
    assert not is_enabled(rows, project_id=project, event_type=spec, channel="email")
    assert is_enabled(rows, project_id=project, event_type=spec, channel="teams")
    rows.append(_pref("email", True, event_type=spec))
    assert is_enabled(rows, project_id=project, event_type=spec, channel="email")
    assert not is_enabled(rows, project_id=project, event_type="agent_task.failed", channel="email")
    rows.append(_pref("email", False, project_id=project))
    assert not is_enabled(rows, project_id=project, event_type=spec, channel="email")
    assert is_enabled(rows, project_id=uuid.uuid4(), event_type=spec, channel="email")
    rows.append(_pref("email", True, event_type=spec, project_id=project))
    assert is_enabled(rows, project_id=project, event_type=spec, channel="email")


async def test_default_is_all_enabled(world: NotifyWorld) -> None:
    response = await world.outsider.get(PREFERENCES)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["preferences"] == []
    assert [item["code"] for item in data["channels"]] == ["email", "teams"]
    codes = [item["code"] for item in data["event_types"]]
    # 通知偏好頁自動出現發布事件（P5-e2 #77）；schedule.tick 只給指定流程，不列
    assert codes == [
        "specification.confirmed",
        "agent_task.completed",
        "agent_task.failed",
        "release.requested",
        "release.approved",
        "release.rejected",
        "release.deployed",
        "release.failed",
        "deployment.rolled_back",
        "qa.completed",
        # 應用的資料與簽核事件（runtime 寫進 outbox，#68）
        "record.created",
        "record.updated",
        "record.deleted",
        "record.transitioned",
        "record.closed",
        "approval.submitted",
        "approval.approved",
        "approval.rejected",
        "approval.returned",
        "approval.completed",
        "approval.overdue",
    ]
    assert data["event_types"][0]["label"] == "規格文件確認"


async def test_replace_preferences_and_audit(world: NotifyWorld) -> None:
    body = {
        "preferences": [
            {"project_id": None, "event_type": None, "channel": "teams", "enabled": False},
            {
                "project_id": world.project_id,
                "event_type": "agent_task.failed",
                "channel": "email",
                "enabled": False,
            },
        ]
    }
    response = await world.client.put(PREFERENCES, headers=world.member.headers, json=body)
    assert response.status_code == 200, response.text
    saved = response.json()["data"]["preferences"]
    assert saved == body["preferences"]
    assert (await world.member.get(PREFERENCES)).json()["data"]["preferences"] == saved
    # 別人看不到也改不到
    assert (await world.owner.get(PREFERENCES)).json()["data"]["preferences"] == []

    [audit] = await world.audits("notification.preferences_updated", str(world.member.id))
    assert audit.user_id == world.member.id
    assert audit.details["count"] == 2
    assert len(audit.details["changed"]) == 2

    # 整份取代：只留一列
    again = await world.client.put(
        PREFERENCES,
        headers=world.member.headers,
        json={"preferences": [{"channel": "teams", "enabled": False}]},
    )
    assert again.status_code == 200
    assert len(again.json()["data"]["preferences"]) == 1
    audits = await world.audits("notification.preferences_updated", str(world.member.id))
    assert len(audits) == 2
    assert audits[-1].details["changed"] == [
        {
            "project_id": world.project_id,
            "event_type": "agent_task.failed",
            "channel": "email",
            "enabled": None,
        }
    ]

    # 沒有變更不寫稽核
    await world.client.put(
        PREFERENCES,
        headers=world.member.headers,
        json={"preferences": [{"channel": "teams", "enabled": False}]},
    )
    assert len(await world.audits("notification.preferences_updated", str(world.member.id))) == 2


@pytest.mark.parametrize(
    "item",
    [
        {"event_type": "schedule.tick", "channel": "email", "enabled": False},
        {"event_type": "nope.happened", "channel": "email", "enabled": False},
        {"channel": "sms", "enabled": False},
        {"project_id": str(uuid.uuid4()), "channel": "email", "enabled": False},
    ],
)
async def test_invalid_preferences_are_422(world: NotifyWorld, item: dict[str, Any]) -> None:
    response = await world.client.put(
        PREFERENCES, headers=world.owner.headers, json={"preferences": [item]}
    )
    assert response.status_code == 422, response.text


async def test_duplicate_rows_are_422(world: NotifyWorld) -> None:
    row = {"event_type": None, "channel": "email", "enabled": False}
    response = await world.client.put(
        PREFERENCES,
        headers=world.owner.headers,
        json={"preferences": [row, {**row, "enabled": True}]},
    )
    assert response.status_code == 422


async def test_requires_login(world: NotifyWorld) -> None:
    assert (await world.client.get(PREFERENCES)).status_code == 401
    assert (await world.client.put(PREFERENCES, json={"preferences": []})).status_code == 401
