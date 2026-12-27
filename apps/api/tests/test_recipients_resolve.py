"""收件人解析（#63）：四種規則、目前簽核人只能用在應用事件、偏好過濾管道、payload 依可見性過濾、
內部簽章。目前簽核人經 runtime 的完整流程見 `test_app_events_e2e.py`（#68）。"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import update

from app.core.permissions import DEPARTMENT_ADMIN, IT_ADMIN
from app.models import Department, User
from app.services.event_delivery import sign as webhook_sign
from app.services.internal_auth import sign_request
from tests.conftest import ClientFactory
from tests.notification_helpers import (
    PREFERENCES,
    RESOLVE,
    NotifyWorld,
    internal_headers,
    notify_world,
    post_internal,
)
from tests.project_helpers import add_member, create_user_in, sign_in

pytestmark = pytest.mark.integration


@pytest.fixture
async def world(
    migrated_database: str, make_auth_client: ClientFactory
) -> AsyncIterator[NotifyWorld]:
    async with notify_world(migrated_database, make_auth_client) as built:
        yield built


async def _resolve(world: NotifyWorld, rules: list[dict[str, Any]], **extra: Any) -> Any:
    body = {"project_id": world.project_id, "event": world.envelope(), "rules": rules, **extra}
    response = await post_internal(world.client, RESOLVE, body)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _ids(data: Any) -> list[str]:
    return [item["user_id"] for item in data["recipients"]]


# ---- 簽章 ----


def test_internal_signature_matches_node_vector() -> None:
    """與 integrations/n8n/nodes 的 Jest 固定向量相同（兩邊各自實作）。"""
    signature = sign_request(
        "k" * 32, "1700000000", "POST", "/api/v1/notifications/render", b'{"a":1}'
    )
    assert signature == "46e5198d839ab75720cd98b49dbb7338a48996d0444fd3925d9239864751c890"
    webhook = webhook_sign(
        "k" * 32, "1700000000", b'{"event_id":"00000000-0000-0000-0000-000000000001"}'
    )
    assert webhook == "sha256=b779f524886f300587117042475be5b5a6c735af2327234f24480f197f54f059"


async def test_internal_endpoint_rejects_bad_signatures(world: NotifyWorld) -> None:
    body = {
        "project_id": world.project_id,
        "event": world.envelope(),
        "rules": [{"type": "applicant"}],
    }
    raw = json.dumps(body).encode()

    # 只有 Bearer、沒有簽章 → 401（內部端點不吃使用者登入）
    only_bearer = await world.client.post(RESOLVE, content=raw, headers=world.admin.headers)
    assert only_bearer.status_code == 401
    assert only_bearer.json()["error"]["code"] == "INTERNAL_SIGNATURE_INVALID"

    # 簽的 body 和送的 body 不同
    tampered = internal_headers("POST", RESOLVE, raw)
    other = raw.replace(b"applicant", b"users")
    assert (await world.client.post(RESOLVE, content=other, headers=tampered)).status_code == 401

    # 簽的 path 不同（拿別的端點的簽章來用）
    wrong_path = internal_headers("POST", "/api/v1/notifications/render", raw)
    assert (await world.client.post(RESOLVE, content=raw, headers=wrong_path)).status_code == 401

    # 錯的 secret、超過時間差
    wrong_secret = internal_headers("POST", RESOLVE, raw, secret="x" * 40)
    assert (await world.client.post(RESOLVE, content=raw, headers=wrong_secret)).status_code == 401
    stale = internal_headers("POST", RESOLVE, raw, timestamp=str(int(time.time()) - 3600))
    assert (await world.client.post(RESOLVE, content=raw, headers=stale)).status_code == 401

    # 正確的簽章只能用一次（重放 401）
    good = internal_headers("POST", RESOLVE, raw)
    assert (await world.client.post(RESOLVE, content=raw, headers=good)).status_code == 200
    assert (await world.client.post(RESOLVE, content=raw, headers=good)).status_code == 401


async def test_internal_endpoint_without_secret_is_503(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    async with notify_world(
        migrated_database, make_auth_client, internal_service_secret=None
    ) as world:
        response = await post_internal(
            world.client,
            RESOLVE,
            {
                "project_id": world.project_id,
                "event": world.envelope(),
                "rules": [{"type": "applicant"}],
            },
        )
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "INTERNAL_SERVICE_NOT_CONFIGURED"


# ---- 規則 ----


async def test_applicant_is_event_actor(world: NotifyWorld) -> None:
    data = await _resolve(world, [{"type": "applicant"}])
    assert _ids(data) == [str(world.owner.id)]
    [recipient] = data["recipients"]
    assert recipient["email"] == world.owner.account.email
    assert recipient["display_name"] == world.owner.account.username
    assert recipient["channels"] == ["email", "teams"]


async def _set_manager(world: NotifyWorld, department_id: uuid.UUID, user_id: uuid.UUID) -> None:
    async with world.factory() as session:
        await session.execute(
            update(Department).where(Department.id == department_id).values(manager_user_id=user_id)
        )
        await session.commit()


async def test_department_manager_uses_manager_user_id(world: NotifyWorld) -> None:
    manager = await create_user_in(world.database_url, world.child_department)
    await _set_manager(world, world.child_department, manager.id)
    data = await _resolve(world, [{"type": "department_manager"}])
    assert _ids(data) == [str(manager.id)]
    assert data["fallbacks"] == []


@pytest.mark.parametrize("child_manager", ["none", "disabled", "applicant"])
async def test_department_manager_walks_up_the_tree(world: NotifyWorld, child_manager: str) -> None:
    parent_manager = await create_user_in(world.database_url, world.parent_department)
    await _set_manager(world, world.parent_department, parent_manager.id)
    if child_manager == "applicant":
        await _set_manager(world, world.child_department, world.owner.id)
    elif child_manager == "disabled":
        disabled = await create_user_in(world.database_url, world.child_department)
        await _set_manager(world, world.child_department, disabled.id)
        async with world.factory() as session:
            await session.execute(
                update(User).where(User.id == disabled.id).values(status="disabled")
            )
            await session.commit()

    data = await _resolve(world, [{"type": "department_manager"}])
    assert _ids(data) == [str(parent_manager.id)]
    assert data["fallbacks"] == []


async def test_department_manager_falls_back_to_department_admin(world: NotifyWorld) -> None:
    # 整條部門鏈都沒有主管：C 沒有 Department Admin → 上層 P 的
    rules = [{"type": "applicant"}, {"type": "department_manager"}]
    data = await _resolve(world, rules)
    assert _ids(data) == [str(world.owner.id), str(world.dept_admin.id)]
    assert data["fallbacks"] == [{"rule_index": 1, "reason": "no_department_manager"}]

    # C 有了自己的 Department Admin 就用 C 的
    child_admin = await create_user_in(world.database_url, world.child_department, DEPARTMENT_ADMIN)
    data = await _resolve(world, [{"type": "department_manager"}])
    assert _ids(data) == [str(child_admin.id)]


async def test_role_rules(world: NotifyWorld) -> None:
    owners = await _resolve(world, [{"type": "role", "role_code": "project:owner"}])
    assert _ids(owners) == [str(world.owner.id)]
    members = await _resolve(world, [{"type": "role", "role_code": "project:member"}])
    assert _ids(members) == [str(world.member.id)]

    # 平台角色：專案裡沒有 IT Admin → 退回全平台的 IT Admin
    platform = await _resolve(world, [{"type": "role", "role_code": IT_ADMIN}])
    assert str(world.admin.id) in _ids(platform)

    # 專案裡有 IT Admin 成員 → 只取專案裡的
    project_admin = await create_user_in(world.database_url, world.parent_department, IT_ADMIN)
    response = await add_member(world.owner, world.project_id, project_admin)
    assert response.status_code == 201, response.text
    scoped = await _resolve(world, [{"type": "role", "role_code": IT_ADMIN}])
    assert _ids(scoped) == [str(project_admin.id)]

    unknown = await post_internal(
        world.client,
        RESOLVE,
        {
            "project_id": world.project_id,
            "event": world.envelope(),
            "rules": [{"type": "role", "role_code": "no_such_role"}],
        },
    )
    assert unknown.status_code == 422


async def test_users_rule_dedupes_and_skips_missing(world: NotifyWorld) -> None:
    missing = str(uuid.uuid4())
    data = await _resolve(
        world,
        [
            {"type": "users", "user_ids": [str(world.outsider.id), missing, str(world.member.id)]},
            {"type": "applicant"},
            {"type": "users", "user_ids": [str(world.member.id)]},
        ],
    )
    assert _ids(data) == [str(world.outsider.id), str(world.member.id), str(world.owner.id)]
    assert data["skipped"] == [{"user_id": missing, "reason": "inactive_or_missing"}]


async def test_current_approver_needs_app_event(world: NotifyWorld) -> None:
    """不是應用事件（文件確認）、或應用事件缺必要欄位 → 422，不呼叫 runtime。"""
    response = await post_internal(
        world.client,
        RESOLVE,
        {
            "project_id": world.project_id,
            "event": world.envelope(),
            "rules": [{"type": "applicant"}, {"type": "current_approver"}],
        },
    )
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert "record.*" in error["details"][0]["msg"]

    event = world.envelope(event_type="approval.submitted")
    event["data"] = {
        "application": {"code": "nosuchapp"},
        "environment": "test",
        "entity": {"code": "../../users"},
        "record_id": str(uuid.uuid4()),
    }
    bad_entity = await post_internal(
        world.client,
        RESOLVE,
        {"project_id": world.project_id, "event": event, "rules": [{"type": "current_approver"}]},
    )
    assert bad_entity.status_code == 422  # 實體代碼格式不對（不會組進 runtime 的路徑）

    event["data"]["entity"] = {"code": "work_request"}
    other_app = await post_internal(
        world.client,
        RESOLVE,
        {"project_id": world.project_id, "event": event, "rules": [{"type": "current_approver"}]},
    )
    assert other_app.status_code == 422  # 應用不屬於這個 Project
    [detail] = other_app.json()["error"]["details"]
    assert detail["loc"] == ["body", "event", "data", "application"]


async def test_event_project_must_match(world: NotifyWorld) -> None:
    response = await post_internal(
        world.client,
        RESOLVE,
        {
            "project_id": world.project_id,
            "event": world.envelope(project_id=str(uuid.uuid4())),
            "rules": [{"type": "applicant"}],
        },
    )
    assert response.status_code == 422


# ---- 偏好與可見性 ----


async def test_disabled_channel_is_filtered(world: NotifyWorld) -> None:
    response = await world.client.put(
        PREFERENCES,
        headers=world.member.headers,
        json={
            "preferences": [
                {
                    "project_id": None,
                    "event_type": "specification.confirmed",
                    "channel": "email",
                    "enabled": False,
                }
            ]
        },
    )
    assert response.status_code == 200, response.text
    rules = [{"type": "users", "user_ids": [str(world.member.id), str(world.owner.id)]}]

    both = await _resolve(world, rules)
    channels = {item["user_id"]: item["channels"] for item in both["recipients"]}
    assert channels == {str(world.member.id): ["teams"], str(world.owner.id): ["email", "teams"]}

    email_only = await _resolve(world, rules, channels=["email"])
    assert _ids(email_only) == [str(world.owner.id)]
    assert {"user_id": str(world.member.id), "reason": "channels_disabled"} in email_only["skipped"]


async def test_payload_is_filtered_by_project_visibility(world: NotifyWorld) -> None:
    data = await _resolve(
        world,
        [
            {
                "type": "users",
                "user_ids": [
                    str(world.owner.id),
                    str(world.outsider.id),
                    str(world.dept_admin.id),
                    str(world.admin.id),
                ],
            }
        ],
    )
    by_user = {item["user_id"]: item for item in data["recipients"]}
    owner = by_user[str(world.owner.id)]
    outsider = by_user[str(world.outsider.id)]

    assert owner["visibility"] == "full"
    assert owner["payload"]["data"]["specification"]["filename"] == "機密需求規格.md"
    assert owner["payload"]["actor_user_id"] == str(world.owner.id)

    # 看不到 Project：只剩事件型別與 Project 名稱
    assert outsider["visibility"] == "limited"
    assert outsider["payload"]["event_type"] == "specification.confirmed"
    assert outsider["payload"]["data"] == {"project": {"name": world.project["name"]}}
    assert outsider["payload"]["actor_user_id"] is None
    assert "機密需求規格" not in json.dumps(outsider["payload"], ensure_ascii=False)

    # 上層部門的 Department Admin 看得到下層部門的專案；IT Admin 看全部
    assert by_user[str(world.dept_admin.id)]["visibility"] == "full"
    assert by_user[str(world.admin.id)]["visibility"] == "full"


async def test_inactive_user_is_skipped(world: NotifyWorld) -> None:
    extra = await sign_in(
        world.client, await create_user_in(world.database_url, world.child_department)
    )
    async with world.factory() as session:
        await session.execute(update(User).where(User.id == extra.id).values(status="disabled"))
        await session.commit()
    data = await _resolve(world, [{"type": "users", "user_ids": [str(extra.id)]}])
    assert data["recipients"] == []
    assert data["skipped"] == [{"user_id": str(extra.id), "reason": "inactive_or_missing"}]
