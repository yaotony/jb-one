"""應用程式中心（#81）：列表與篩選、可見性（含應用角色）、修改應用、應用角色指派。

建立版本直接呼叫 `create_app_version`（見 `tests/application_helpers.py`），不經過被測 API。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest

from app.core.permissions import AUDITOR, DEVELOPER, GENERAL_USER, IT_ADMIN
from tests.application_helpers import (
    add_deployment,
    application_of,
    assign_role,
    disable_user,
    dsl_for,
    make_version,
)
from tests.auth_helpers import audit_rows
from tests.conftest import ClientFactory
from tests.project_helpers import (
    Actor,
    add_member,
    create_department,
    create_user_in,
    make_project,
    sign_in,
)

pytestmark = pytest.mark.integration

APPLICATIONS = "/api/v1/applications"
APP_VERSIONS = "/api/v1/app-versions"


@dataclass
class World:
    database_url: str
    tag: str
    project: dict[str, Any]
    application: dict[str, Any]
    version_id: uuid.UUID
    parent_department: uuid.UUID
    child_department: uuid.UUID
    other_department: uuid.UUID
    owner: Actor
    member: Actor
    outsider: Actor
    it_admin: Actor
    auditor: Actor
    user_assigned: Actor
    dept_with_descendants: Actor
    dept_without_descendants: Actor
    platform_role_user: Actor
    same_department_user: Actor


@pytest.fixture
async def world(migrated_database: str, make_auth_client: ClientFactory) -> AsyncIterator[World]:
    db = migrated_database
    tag = uuid.uuid4().hex[:10]
    parent = await create_department(db)
    child = await create_department(db, parent_id=parent)
    other = await create_department(db)
    async with make_auth_client() as client:
        owner = await sign_in(client, await create_user_in(db, other, GENERAL_USER))
        member = await sign_in(client, await create_user_in(db, other, GENERAL_USER))
        outsider = await sign_in(client, await create_user_in(db, other, GENERAL_USER))
        it_admin = await sign_in(client, await create_user_in(db, other, IT_ADMIN))
        auditor = await sign_in(client, await create_user_in(db, other, AUDITOR))
        user_assigned = await sign_in(client, await create_user_in(db, other, GENERAL_USER))
        # 部門指派：parent 含下層（使用者在 child）、parent 不含下層（使用者在 child）
        dept_with = await sign_in(client, await create_user_in(db, child, GENERAL_USER))
        dept_without = await sign_in(client, await create_user_in(db, child, GENERAL_USER))
        platform_user = await sign_in(client, await create_user_in(db, other, DEVELOPER))
        same_department = await sign_in(client, await create_user_in(db, parent, GENERAL_USER))
        project = await make_project(owner, f"中心測試 {tag}")
        added = await add_member(owner, project["id"], member.account)
        assert added.status_code == 201, added.text
        application = await application_of(owner, project)
        version_id = await make_version(db, application, created_by=owner.id)
        yield World(
            db,
            tag,
            project,
            application,
            version_id,
            parent,
            child,
            other,
            owner,
            member,
            outsider,
            it_admin,
            auditor,
            user_assigned,
            dept_with,
            dept_without,
            platform_user,
            same_department,
        )


def _ids(response: Any) -> set[str]:
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()["data"]}


async def _check_visibility(actor: Actor, world: World) -> tuple[bool, int, int]:
    """(列表有沒有、GET /applications/{id} 狀態碼、GET /app-versions/{id} 狀態碼)。"""
    listed = _ids(await actor.get(APPLICATIONS, page_size=100, q=world.tag))
    detail = await actor.get(f"{APPLICATIONS}/{world.application['id']}")
    version = await actor.get(f"{APP_VERSIONS}/{world.version_id}")
    return world.application["id"] in listed, detail.status_code, version.status_code


# ---- 可見性 ----


async def test_visibility_matrix(world: World) -> None:
    db, app = world.database_url, world.application
    await assign_role(db, app, "applicant", user_id=world.user_assigned.id)
    await assign_role(
        db, app, "applicant", department_id=world.parent_department, include_descendants=True
    )
    # 另一組：只有「不含下層」的部門指派時，下層部門的人看不到；同部門的人看得到
    await assign_role(db, app, "manager", platform_role_code=DEVELOPER)

    visible = (True, 200, 200)
    hidden = (False, 404, 404)
    expected = {
        "owner": (world.owner, visible),
        "member": (world.member, visible),
        "user_assigned": (world.user_assigned, visible),
        "dept_with_descendants": (world.dept_with_descendants, visible),
        "same_department_user": (world.same_department_user, visible),
        "platform_role_user": (world.platform_role_user, visible),
        "it_admin": (world.it_admin, visible),
        "auditor": (world.auditor, visible),
        "outsider": (world.outsider, hidden),
    }
    failures = []
    for label, (actor, want) in expected.items():
        got = await _check_visibility(actor, world)
        if got != want:
            failures.append(f"{label}：預期 {want}，實際 {got}")
    assert not failures, "\n".join(failures)


async def test_department_assignment_without_descendants_hides_from_lower_department(
    world: World,
) -> None:
    db, app = world.database_url, world.application
    await assign_role(
        db, app, "applicant", department_id=world.parent_department, include_descendants=False
    )
    assert await _check_visibility(world.dept_without_descendants, world) == (False, 404, 404)
    assert await _check_visibility(world.same_department_user, world) == (True, 200, 200)
    assert await _check_visibility(world.outsider, world) == (False, 404, 404)


async def test_default_dsl_role_does_not_grant_visibility(world: World) -> None:
    # DSL 的 applicant 是 default 角色，但沒有指派紀錄就不算
    assert await _check_visibility(world.outsider, world) == (False, 404, 404)


async def test_user_without_read_permissions_gets_403(
    world: World, make_auth_client: ClientFactory
) -> None:
    async with make_auth_client() as client:
        nobody = await sign_in(
            client, await create_user_in(world.database_url, world.child_department)
        )
        listed = await nobody.get(APPLICATIONS)
        version = await nobody.get(f"{APP_VERSIONS}/{world.version_id}")
        missing = await nobody.get(f"{APP_VERSIONS}/{uuid.uuid4()}")
    assert (listed.status_code, version.status_code, missing.status_code) == (403, 403, 403)


async def test_unknown_version_is_404(world: World) -> None:
    response = await world.it_admin.get(f"{APP_VERSIONS}/{uuid.uuid4()}")
    assert response.status_code == 404
    assert response.json()["error"]["message"] == "找不到這個版本"


async def test_version_detail_contains_dsl(world: World) -> None:
    response = await world.owner.get(f"{APP_VERSIONS}/{world.version_id}")
    data = response.json()["data"]
    assert data["application_id"] == world.application["id"]
    assert data["version"] == 1
    assert data["dsl"]["app"]["code"] == world.application["code"]
    assert data["created_by"]["id"] == str(world.owner.id)


# ---- 列表 ----


async def test_list_filters_pagination_and_summary_fields(world: World) -> None:
    db, app = world.database_url, world.application
    # 第二個有版本、有測試部署的應用（同一個負責人，名稱含同一個 tag）
    second = await make_project(world.owner, f"中心測試 {world.tag} 第二個")
    second_app = await application_of(world.owner, second)
    first_version = await make_version(db, second_app, as_test_version=True)
    await make_version(db, second_app)
    await add_deployment(db, second_app, first_version, "succeeded")
    await add_deployment(db, second_app, first_version, "running")

    everything = await world.it_admin.get(APPLICATIONS, q=world.tag, page_size=100)
    assert everything.status_code == 200
    assert everything.json()["meta"] == {"page": 1, "page_size": 100, "total": 2}
    by_id = {item["id"]: item for item in everything.json()["data"]}
    plain, rich = by_id[app["id"]], by_id[second_app["id"]]
    assert (plain["test_version"], plain["latest_version"]) == (None, 1)
    assert plain["test_environment_status"] is None
    assert (rich["test_version"], rich["latest_version"]) == (1, 2)
    assert rich["test_environment_status"] == "running"  # 最新一筆
    assert plain["can_manage"] is True  # IT Admin 有 applications.manage

    # 搜尋：名稱（不分大小寫）與代碼；萬用字元要跳脫
    by_name = await world.it_admin.get(APPLICATIONS, q=f"{world.tag} 第二".upper())
    assert _ids(by_name) == {second_app["id"]}
    by_code = await world.it_admin.get(APPLICATIONS, q=app["code"])
    assert _ids(by_code) == {app["id"]}
    wildcard = await world.it_admin.get(APPLICATIONS, q="%")
    assert _ids(wildcard) == set()

    # 部門、狀態
    by_department = await world.it_admin.get(
        APPLICATIONS, q=world.tag, department_id=str(app["department"]["id"])
    )
    assert _ids(by_department) == {app["id"], second_app["id"]}
    other_department = await world.it_admin.get(
        APPLICATIONS, q=world.tag, department_id=str(world.parent_department)
    )
    assert _ids(other_department) == set()
    assert _ids(await world.it_admin.get(APPLICATIONS, q=world.tag, status="draft")) == {
        app["id"],
        second_app["id"],
    }
    assert _ids(await world.it_admin.get(APPLICATIONS, q=world.tag, status="testing")) == set()
    assert (await world.it_admin.get(APPLICATIONS, status="bogus")).status_code == 422

    # 分頁
    page1 = await world.it_admin.get(APPLICATIONS, q=world.tag, page_size=1, page=1)
    page2 = await world.it_admin.get(APPLICATIONS, q=world.tag, page_size=1, page=2)
    assert page1.json()["meta"] == {"page": 1, "page_size": 1, "total": 2}
    assert len(page1.json()["data"]) == len(page2.json()["data"]) == 1
    assert _ids(page1) | _ids(page2) == {app["id"], second_app["id"]}
    # 最近更新的排前面：建立版本會更新 updated_at
    assert page1.json()["data"][0]["id"] == second_app["id"]

    # 擁有者看到 can_manage，沒有關係的人看不到
    owner_list = await world.owner.get(APPLICATIONS, q=world.tag)
    assert {i["can_manage"] for i in owner_list.json()["data"]} == {True}
    assert _ids(await world.outsider.get(APPLICATIONS, q=world.tag)) == set()
    member_list = await world.member.get(APPLICATIONS, q=world.tag)
    assert {i["id"]: i["can_manage"] for i in member_list.json()["data"]}[app["id"]] is False


async def test_mine_lists_only_applications_with_role_assignments(world: World) -> None:
    db, app = world.database_url, world.application
    await assign_role(db, app, "applicant", user_id=world.user_assigned.id)
    await assign_role(
        db, app, "applicant", department_id=world.parent_department, include_descendants=True
    )
    await assign_role(db, app, "manager", platform_role_code=DEVELOPER)

    mine = {"q": world.tag, "mine": "true"}
    assert _ids(await world.user_assigned.get(APPLICATIONS, **mine)) == {app["id"]}
    assert _ids(await world.dept_with_descendants.get(APPLICATIONS, **mine)) == {app["id"]}
    assert _ids(await world.platform_role_user.get(APPLICATIONS, **mine)) == {app["id"]}
    # 專案成員、擁有者、IT Admin 有權限看到，但沒有應用角色就不在「我的應用」
    for actor in (world.owner, world.member, world.it_admin, world.outsider):
        assert _ids(await actor.get(APPLICATIONS, **mine)) == set()
    assert app["id"] in _ids(await world.owner.get(APPLICATIONS, q=world.tag))


# ---- 修改應用 ----


async def test_owner_renames_and_changes_owner_with_audit(world: World) -> None:
    app_path = f"{APPLICATIONS}/{world.application['id']}"
    new_owner = world.member.account
    response = await world.owner.patch(
        app_path, {"name": "  新的應用名稱  ", "owner_employee_no": new_owner.employee_no}
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["name"] == "新的應用名稱"
    assert data["owner"]["id"] == str(new_owner.id)
    assert data["can_manage"] is True  # 仍是專案 owner

    rows = await audit_rows(
        world.database_url, user_id=world.owner.id, action="application.updated"
    )
    [row] = [r for r in rows if r.resource_id == world.application["id"]]
    assert row.resource_type == "application"
    changes = row.details["changes"]
    assert changes["name"]["to"] == "新的應用名稱"
    assert changes["owner"]["from"]["id"] == str(world.owner.id)
    assert changes["owner"]["to"] == {"id": str(new_owner.id), "employee_no": new_owner.employee_no}

    # 沒有變更就不寫稽核
    again = await world.owner.patch(app_path, {"name": "新的應用名稱"})
    assert again.status_code == 200
    rows = await audit_rows(
        world.database_url, user_id=world.owner.id, action="application.updated"
    )
    assert len([r for r in rows if r.resource_id == world.application["id"]]) == 1

    # owner_id 也可以
    by_id = await world.owner.patch(app_path, {"owner_id": str(world.owner.id)})
    assert by_id.json()["data"]["owner"]["id"] == str(world.owner.id)


async def test_patch_permissions(world: World) -> None:
    app_path = f"{APPLICATIONS}/{world.application['id']}"
    body = {"name": "被改名"}
    assert (await world.member.patch(app_path, body)).status_code == 403
    assert (await world.auditor.patch(app_path, body)).status_code == 403
    assert (await world.outsider.patch(app_path, body)).status_code == 404
    admin = await world.it_admin.patch(app_path, body)
    assert admin.status_code == 200
    assert admin.json()["data"]["name"] == "被改名"


async def test_patch_owner_validation(world: World) -> None:
    app_path = f"{APPLICATIONS}/{world.application['id']}"
    disabled_account = await create_user_in(
        world.database_url, world.child_department, GENERAL_USER
    )
    await disable_user(world.database_url, disabled_account.id)
    disabled = await world.owner.patch(app_path, {"owner_id": str(disabled_account.id)})
    assert disabled.status_code == 409
    missing_no = await world.owner.patch(app_path, {"owner_employee_no": "no-such-employee"})
    assert missing_no.status_code == 422
    assert missing_no.json()["error"]["details"][0]["field"] == "owner_employee_no"
    missing_id = await world.owner.patch(app_path, {"owner_id": str(uuid.uuid4())})
    assert missing_id.status_code == 422
    assert missing_id.json()["error"]["details"][0]["field"] == "owner_id"
    both = await world.owner.patch(
        app_path,
        {"owner_id": str(world.member.id), "owner_employee_no": world.member.account.employee_no},
    )
    assert both.status_code == 422
    blank = await world.owner.patch(app_path, {"name": "   "})
    assert blank.status_code == 422


async def test_patch_archived_project_is_conflict(world: World) -> None:
    archived = await world.owner.delete(f"/api/v1/projects/{world.project['id']}")
    assert archived.status_code == 200
    response = await world.owner.patch(
        f"{APPLICATIONS}/{world.application['id']}", {"name": "封存後改名"}
    )
    assert response.status_code == 409


# ---- 應用角色指派 ----


def _roles_path(world: World) -> str:
    return f"{APPLICATIONS}/{world.application['id']}/role-assignments"


async def test_assignments_without_versions_is_422_and_empty_read(
    world: World, make_auth_client: ClientFactory
) -> None:
    project = await make_project(world.owner, f"無版本 {world.tag}")
    application = await application_of(world.owner, project)
    path = f"{APPLICATIONS}/{application['id']}/role-assignments"
    read = await world.owner.get(path)
    assert read.status_code == 200
    data = read.json()["data"]
    assert data["role_source"] is None and data["roles"] == [] and data["assignments"] == []
    put = await world.owner.put(path, {"assignments": []})
    assert put.status_code == 422
    assert put.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "還沒有任何版本" in put.json()["error"]["message"]


async def test_replace_assignments_is_whole_set_with_audit(world: World) -> None:
    path = _roles_path(world)
    target_user = world.user_assigned.account
    first = await world.owner.put(
        path,
        {
            "assignments": [
                {"role_code": "applicant", "employee_no": target_user.employee_no},
                {
                    "role_code": "manager",
                    "department_id": str(world.parent_department),
                    "include_descendants": True,
                },
            ]
        },
    )
    assert first.status_code == 200, first.text
    data = first.json()["data"]
    assert data["role_source"]["kind"] == "latest" and data["role_source"]["version"] == 1
    assert [r["code"] for r in data["roles"]] == ["applicant", "it_staff", "manager"]
    assert data["roles"][0]["default"] is True
    assert len(data["assignments"]) == 2
    by_type = {a["target_type"]: a for a in data["assignments"]}
    assert by_type["user"]["user"]["id"] == str(target_user.id)
    assert by_type["user"]["role_known"] is True
    assert by_type["department"]["include_descendants"] is True
    assert by_type["department"]["department"]["id"] == str(world.parent_department)
    assert data["can_manage"] is True
    assert data["department_options"] and data["platform_role_options"]
    assert {"id", "code", "name", "depth"} == set(data["department_options"][0])
    first_created = {a["id"]: a["created_at"] for a in data["assignments"]}

    # 整組取代：只剩一筆平台角色；使用者那筆保留不動需另行驗證
    second = await world.owner.put(
        path,
        {"assignments": [{"role_code": "it_staff", "platform_role_code": DEVELOPER}]},
    )
    assert second.status_code == 200, second.text
    remaining = second.json()["data"]["assignments"]
    assert [(a["target_type"], a["role_code"]) for a in remaining] == [
        ("platform_role", "it_staff")
    ]
    assert remaining[0]["platform_role"]["code"] == DEVELOPER
    assert not set(first_created) & {a["id"] for a in remaining}
    assert (await world.owner.get(path)).json()["data"]["assignments"] == remaining

    rows = await audit_rows(
        world.database_url, user_id=world.owner.id, action="application.role_assignments_changed"
    )
    mine = [r for r in rows if r.resource_id == world.application["id"]]
    assert len(mine) == 2
    assert {e["target_type"] for e in mine[0].details["added"]} == {"user", "department"}
    assert mine[0].details["removed"] == []
    assert mine[0].details["role_source_version"] == 1
    user_entry = next(e for e in mine[0].details["added"] if e["target_type"] == "user")
    assert user_entry["target_label"] == target_user.employee_no
    assert user_entry["include_descendants"] is False
    assert [e["target_type"] for e in mine[1].details["added"]] == ["platform_role"]
    assert mine[1].details["added"][0]["target_label"] == DEVELOPER
    assert {e["target_type"] for e in mine[1].details["removed"]} == {"user", "department"}
    assert any(e["target_label"] == target_user.employee_no for e in mine[1].details["removed"])

    # 沒有變更：不寫稽核，保留既有紀錄與 created_at
    unchanged = await world.owner.put(
        path, {"assignments": [{"role_code": "it_staff", "platform_role_code": DEVELOPER}]}
    )
    assert unchanged.json()["data"]["assignments"] == remaining
    rows = await audit_rows(
        world.database_url, user_id=world.owner.id, action="application.role_assignments_changed"
    )
    assert len([r for r in rows if r.resource_id == world.application["id"]]) == 2

    cleared = await world.owner.put(path, {"assignments": []})
    assert cleared.json()["data"]["assignments"] == []


async def test_replace_assignments_collects_all_errors(world: World) -> None:
    path = _roles_path(world)
    user = world.user_assigned.account
    response = await world.owner.put(
        path,
        {
            "assignments": [
                {"role_code": "ghost", "user_id": str(user.id)},
                {
                    "role_code": "applicant",
                    "user_id": str(user.id),
                    "department_id": str(world.parent_department),
                },
                {
                    "role_code": "applicant",
                    "user_id": str(user.id),
                    "employee_no": user.employee_no,
                },
                {"role_code": "applicant"},
                {
                    "role_code": "applicant",
                    "platform_role_code": DEVELOPER,
                    "include_descendants": True,
                },
                {"role_code": "applicant", "employee_no": "no-such-employee"},
                {"role_code": "applicant", "user_id": str(uuid.uuid4())},
                {"role_code": "applicant", "department_id": str(uuid.uuid4())},
                {"role_code": "applicant", "platform_role_code": "no_such_role"},
                {"role_code": "manager", "platform_role_code": DEVELOPER},
                {"role_code": "manager", "platform_role_code": DEVELOPER},
            ]
        },
    )
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["message"] == "應用角色指派有誤"
    paths = {d["path"]: d["message"] for d in error["details"]}
    assert "DSL 沒有宣告應用角色 ghost" in paths["assignments[0].role_code"]
    assert "assignments[1]" in paths
    assert "assignments[2]" in paths
    assert "assignments[3]" in paths
    assert "assignments[4].include_descendants" in paths
    assert "assignments[5].employee_no" in paths
    assert "assignments[6].user_id" in paths
    assert "assignments[7].department_id" in paths
    assert "assignments[8].platform_role_code" in paths
    assert paths["assignments[10]"] == "重複的指派"
    assert (await world.owner.get(_roles_path(world))).json()["data"]["assignments"] == []


async def test_disabled_user_cannot_be_newly_assigned(world: World) -> None:
    account = await create_user_in(world.database_url, world.child_department, GENERAL_USER)
    await disable_user(world.database_url, account.id)
    response = await world.owner.put(
        _roles_path(world),
        {"assignments": [{"role_code": "applicant", "user_id": str(account.id)}]},
    )
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["path"] == "assignments[0].user_id"


async def test_assignment_permissions(world: World) -> None:
    path = _roles_path(world)
    body: dict[str, Any] = {"assignments": []}
    assert (await world.member.put(path, body)).status_code == 403
    assert (await world.auditor.put(path, body)).status_code == 403  # 有 applications.read
    assert (await world.outsider.put(path, body)).status_code == 404
    assert (await world.outsider.get(path)).status_code == 404
    assert (await world.it_admin.put(path, body)).status_code == 200

    # 只能看：選項為空、can_manage 為 false
    for actor in (world.member, world.auditor):
        read = (await actor.get(path)).json()["data"]
        assert read["can_manage"] is False
        assert read["department_options"] == [] and read["platform_role_options"] == []
        assert read["roles"]


async def test_archived_project_blocks_assignment_changes(world: World) -> None:
    await world.owner.delete(f"/api/v1/projects/{world.project['id']}")
    response = await world.owner.put(_roles_path(world), {"assignments": []})
    assert response.status_code == 409


async def test_test_version_decides_role_source(world: World) -> None:
    db, app = world.database_url, world.application
    # v2 設為測試版本（有三個角色）；v3 多一個 DSL 角色但沒有成為測試版本
    old_id = await make_version(db, app, as_test_version=True)
    newer = dsl_for(app["code"])
    newer["roles"].append({"code": "extra", "name": "額外角色", "description": "新版才有的角色"})
    await make_version(db, app, dsl=newer)

    read = (await world.owner.get(_roles_path(world))).json()["data"]
    assert read["role_source"] == {"version_id": str(old_id), "version": 2, "kind": "test"}
    assert [r["code"] for r in read["roles"]] == ["applicant", "it_staff", "manager"]

    # 新版本才有的角色不能指派；已存在但測試版本沒有的指派標成 role_known=false
    rejected = await world.owner.put(
        _roles_path(world),
        {"assignments": [{"role_code": "extra", "platform_role_code": DEVELOPER}]},
    )
    assert rejected.status_code == 422
    assert rejected.json()["error"]["details"][0]["path"] == "assignments[0].role_code"
    await assign_role(db, app, "extra", platform_role_code=DEVELOPER)
    await assign_role(db, app, "manager", platform_role_code=GENERAL_USER)
    after = (await world.owner.get(_roles_path(world))).json()["data"]
    assert [(a["role_code"], a["role_known"]) for a in after["assignments"]] == [
        ("extra", False),
        ("manager", True),
    ]
