"""自動化流程權限矩陣（#62）：7 個內建角色＋Project owner 成員＋一般成員。

- System Admin、IT Admin（automation.manage）：全部 2xx；
- owner 成員：讀寫 2xx，一鍵停用 403（只有 automation.manage）；
- Auditor、一般成員：讀 200、寫 403；
- 別部門的 Department Admin、非成員（Project Owner／Developer／General User 角色）：404；
- 一鍵停用：沒有 automation.manage 一律 403。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
import pytest

from app.core.permissions import (
    AUDITOR,
    DEPARTMENT_ADMIN,
    DEVELOPER,
    GENERAL_USER,
    IT_ADMIN,
    PROJECT_OWNER,
    SYSTEM_ADMIN,
)
from tests.automation_helpers import (
    FLOWS,
    FlowWorld,
    definition,
    flow_world,
    project_flows,
    rerun_url,
)
from tests.conftest import ClientFactory
from tests.project_helpers import Actor, create_department, create_user_in, sign_in

pytestmark = pytest.mark.integration

Call = Callable[[Actor, dict[str, Any]], Awaitable[httpx.Response]]


@pytest.fixture
async def world(
    migrated_database: str, make_auth_client: ClientFactory
) -> AsyncIterator[FlowWorld]:
    async with flow_world(migrated_database, make_auth_client) as value:
        yield value


async def _fixtures(world: FlowWorld) -> dict[str, Any]:
    """每個身分各一組新的流程，互不干擾。"""
    draft = await world.create_flow()
    active = await world.active_flow()
    disabled = await world.active_flow()
    response = await world.admin.post(f"{FLOWS}/{disabled['id']}/deactivate", {})
    assert response.status_code == 200
    rerun_flow = await world.active_flow()
    failed = await world.failed_run(rerun_flow["id"])
    return {"draft": draft, "active": active, "disabled": disabled, "failed": failed}


def _calls(world: FlowWorld) -> list[tuple[str, bool, Call]]:
    """(名稱, 是否為寫入, 呼叫)。"""
    return [
        ("GET flow", False, lambda a, f: a.get(f"{FLOWS}/{f['draft']['id']}")),
        ("GET versions", False, lambda a, f: a.get(f"{FLOWS}/{f['draft']['id']}/versions")),
        ("GET runs", False, lambda a, f: a.get(f"{FLOWS}/{f['draft']['id']}/runs")),
        ("GET project flows", False, lambda a, f: a.get(project_flows(world.project_id))),
        (
            "POST create",
            True,
            lambda a, f: a.post(
                project_flows(world.project_id),
                {
                    "name": f"by {a.account.username}",
                    "trigger_event_type": "agent_task.failed",
                    "definition": definition(),
                },
            ),
        ),
        ("PATCH", True, lambda a, f: a.patch(f"{FLOWS}/{f['draft']['id']}", {"description": "x"})),
        (
            "POST version",
            True,
            lambda a, f: a.post(
                f"{FLOWS}/{f['draft']['id']}/versions", {"definition": definition()}
            ),
        ),
        ("activate", True, lambda a, f: a.post(f"{FLOWS}/{f['draft']['id']}/activate", {})),
        ("deactivate", True, lambda a, f: a.post(f"{FLOWS}/{f['active']['id']}/deactivate", {})),
        ("DELETE", True, lambda a, f: a.delete(f"{FLOWS}/{f['disabled']['id']}")),
        ("rerun", True, lambda a, f: a.post(rerun_url(f["failed"]["run_id"]), {})),
    ]


async def test_permission_matrix(world: FlowWorld) -> None:
    other_department = await create_department(world.database_url)

    async def actor(role: str, department: Any = None) -> Actor:
        account = await create_user_in(world.database_url, department or world.department_id, role)
        return await sign_in(world.client, account)

    actors: dict[str, tuple[Actor, str]] = {
        SYSTEM_ADMIN: (await actor(SYSTEM_ADMIN), "manage"),
        IT_ADMIN: (await actor(IT_ADMIN), "manage"),
        AUDITOR: (await actor(AUDITOR), "read"),
        DEPARTMENT_ADMIN: (await actor(DEPARTMENT_ADMIN, other_department), "hidden"),
        PROJECT_OWNER: (await actor(PROJECT_OWNER), "hidden"),
        DEVELOPER: (await actor(DEVELOPER), "hidden"),
        GENERAL_USER: (await actor(GENERAL_USER), "hidden"),
        "owner 成員": (world.owner, "owner"),
        "一般成員": (world.member, "read"),
    }
    disable_all = f"{project_flows(world.project_id)}/disable-all"
    failures: list[str] = []
    for name, (who, level) in actors.items():
        fixtures = await _fixtures(world)
        for call_name, is_write, call in _calls(world):
            response = await call(who, fixtures)
            status = response.status_code
            if level in ("manage", "owner"):
                ok = 200 <= status < 300
            elif level == "read":
                ok = status == (403 if is_write else 200)
            else:
                ok = status == 404
            if not ok:
                failures.append(f"{name} {call_name}：實際 {status} {response.text[:120]}")
        # 一鍵停用放最後（會停掉這個 Project 的全部流程）
        response = await who.post(disable_all, {})
        expected = 200 if level == "manage" else 403
        if response.status_code != expected:
            failures.append(f"{name} disable-all：預期 {expected}，實際 {response.status_code}")
    assert not failures, "\n".join(failures)


async def test_can_manage_flag_follows_scope(world: FlowWorld) -> None:
    flow = await world.create_flow()
    for who, expected in ((world.admin, True), (world.owner, True), (world.member, False)):
        response = await who.get(f"{FLOWS}/{flow['id']}")
        assert response.json()["data"]["can_manage"] is expected
