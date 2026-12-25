"""Project 與成員 API：ADR-0010 的可見性、寫入權限、封存、稽核。

測試資料庫是共用的（其他測試也會建專案），所以只斷言「自己建立的專案」是否出現在結果裡，
不斷言總數。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest

from app.core.permissions import (
    AUDITOR,
    DEPARTMENT_ADMIN,
    DEVELOPER,
    GENERAL_USER,
    IT_ADMIN,
    SYSTEM_ADMIN,
)
from tests.auth_helpers import audit_rows
from tests.conftest import ClientFactory
from tests.project_helpers import (
    PROJECTS,
    Actor,
    add_member,
    create_department,
    create_user_in,
    make_project,
    sign_in,
)

pytestmark = pytest.mark.integration


@dataclass
class World:
    """同一組 Project 與各種身分。

    部門：root ─ child；other 是另一個獨立部門。
    - project_root：root 部門，owner＋member 是成員
    - project_child：child 部門，只有 child_user 是成員
    - project_other：other 部門，只有 other_user 是成員
    """

    database_url: str
    owner: Actor
    member: Actor
    colleague: Actor  # 同部門、不是成員
    dept_admin: Actor  # root 的 Department Admin
    other_dept_admin: Actor
    child_user: Actor
    admin: Actor
    auditor: Actor
    project_root: dict[str, Any]
    project_child: dict[str, Any]
    project_other: dict[str, Any]

    @property
    def root_id(self) -> str:
        return str(self.project_root["id"])

    def ids(self) -> set[str]:
        return {str(p["id"]) for p in (self.project_root, self.project_child, self.project_other)}


@pytest.fixture
async def world(migrated_database: str, make_auth_client: ClientFactory) -> AsyncIterator[World]:
    db = migrated_database
    root = await create_department(db)
    child = await create_department(db, parent_id=root)
    other = await create_department(db)
    async with make_auth_client() as client:
        owner = await sign_in(client, await create_user_in(db, root, GENERAL_USER))
        member = await sign_in(client, await create_user_in(db, root, GENERAL_USER))
        colleague = await sign_in(client, await create_user_in(db, root, GENERAL_USER))
        dept_admin = await sign_in(client, await create_user_in(db, root, DEPARTMENT_ADMIN))
        other_dept_admin = await sign_in(client, await create_user_in(db, other, DEPARTMENT_ADMIN))
        child_user = await sign_in(client, await create_user_in(db, child, GENERAL_USER))
        other_user = await sign_in(client, await create_user_in(db, other, GENERAL_USER))
        admin = await sign_in(client, await create_user_in(db, other, SYSTEM_ADMIN))
        auditor = await sign_in(client, await create_user_in(db, other, AUDITOR))

        project_root = await make_project(owner, "根部門專案")
        assert (await add_member(owner, str(project_root["id"]), member.account)).status_code == 201
        project_child = await make_project(child_user, "子部門專案")
        project_other = await make_project(other_user, "他部門專案")
        yield World(
            database_url=db,
            owner=owner,
            member=member,
            colleague=colleague,
            dept_admin=dept_admin,
            other_dept_admin=other_dept_admin,
            child_user=child_user,
            admin=admin,
            auditor=auditor,
            project_root=project_root,
            project_child=project_child,
            project_other=project_other,
        )


def _detail(world: World, project: dict[str, Any]) -> str:
    return f"{PROJECTS}/{project['id']}"


# ---- 可見性（列表與明細） ----


async def test_member_sees_only_projects_they_belong_to(world: World) -> None:
    visible = await world.member.list_ids()
    assert world.root_id in visible
    assert not ({str(world.project_child["id"]), str(world.project_other["id"])} & visible)
    assert (await world.member.get(_detail(world, world.project_root))).status_code == 200
    assert (await world.member.get(_detail(world, world.project_child))).status_code == 404


async def test_same_department_non_member_sees_nothing(world: World) -> None:
    assert not (world.ids() & await world.colleague.list_ids())
    for project in (world.project_root, world.project_child, world.project_other):
        assert (await world.colleague.get(_detail(world, project))).status_code == 404


async def test_department_admin_sees_own_department_tree_only(world: World) -> None:
    visible = await world.dept_admin.list_ids()
    assert {world.root_id, str(world.project_child["id"])} <= visible
    assert str(world.project_other["id"]) not in visible
    assert (await world.dept_admin.get(_detail(world, world.project_child))).status_code == 200
    assert (await world.dept_admin.get(_detail(world, world.project_other))).status_code == 404

    # 另一個部門的 Department Admin 看不到 root 樹，只看得到自己部門的
    other_visible = await world.other_dept_admin.list_ids()
    assert str(world.project_other["id"]) in other_visible
    assert not ({world.root_id, str(world.project_child["id"])} & other_visible)


async def test_admin_and_auditor_see_everything(world: World) -> None:
    for actor in (world.admin, world.auditor):
        assert world.ids() <= await actor.list_ids()
        for project in (world.project_root, world.project_child, world.project_other):
            assert (await actor.get(_detail(world, project))).status_code == 200


async def test_it_admin_sees_everything(world: World, make_auth_client: ClientFactory) -> None:
    default = await create_department(world.database_url)
    async with make_auth_client() as client:
        it_admin = await sign_in(
            client, await create_user_in(world.database_url, default, IT_ADMIN)
        )
        assert world.ids() <= await it_admin.list_ids()
        assert (await it_admin.get(_detail(world, world.project_child))).status_code == 200


async def test_unauthenticated_and_unknown_project(world: World) -> None:
    response = await world.owner.client.get(PROJECTS)
    assert response.status_code == 401
    missing = await world.owner.get(f"{PROJECTS}/{uuid.uuid4()}")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "NOT_FOUND"


async def test_removed_member_loses_access_in_list_and_detail(world: World) -> None:
    assert world.root_id in await world.member.list_ids()
    response = await world.owner.delete(
        f"{_detail(world, world.project_root)}/members/{world.member.id}"
    )
    assert response.status_code == 200

    assert world.root_id not in await world.member.list_ids()
    assert (await world.member.get(_detail(world, world.project_root))).status_code == 404
    assert (
        await world.member.get(f"{_detail(world, world.project_root)}/members")
    ).status_code == 404


# ---- 建立 ----


async def test_create_adds_owner_as_member_and_defaults_department(world: World) -> None:
    project = world.project_root
    assert project["my_role"] == "owner"
    assert project["member_count"] == 1  # 建立當下只有 owner；member 是之後加的
    assert project["can_write"] is True
    department = project["department"]
    assert isinstance(department, dict)

    members = (await world.owner.get(f"{_detail(world, project)}/members")).json()["data"]
    roles = {m["user_id"]: m["role"] for m in members}
    assert roles[str(world.owner.id)] == "owner"
    assert roles[str(world.member.id)] == "member"
    # 預設部門是建立者的部門
    mine = (await world.owner.get(_detail(world, project))).json()["data"]
    assert mine["member_count"] == 2
    assert mine["department"]["id"] == department["id"]
    assert mine["owner"]["id"] == str(world.owner.id)


async def test_create_in_other_department_requires_admin_scope(world: World) -> None:
    other_dept = str(world.project_other["department"]["id"])
    denied = await world.owner.post(PROJECTS, {"name": "越界專案", "department_id": other_dept})
    assert denied.status_code == 403
    allowed = await world.admin.post(PROJECTS, {"name": "管理者代建", "department_id": other_dept})
    assert allowed.status_code == 201
    missing = await world.admin.post(
        PROJECTS, {"name": "沒有這個部門", "department_id": str(uuid.uuid4())}
    )
    assert missing.status_code == 422


async def test_create_validates_name(world: World) -> None:
    for body in ({"name": ""}, {"name": "   "}, {}):
        assert (await world.owner.post(PROJECTS, body)).status_code == 422


async def test_auditor_cannot_create(world: World) -> None:
    assert (await world.auditor.post(PROJECTS, {"name": "稽核員專案"})).status_code == 403


# ---- 封存與篩選 ----


async def test_archive_hides_from_default_list_but_still_queryable(world: World) -> None:
    response = await world.owner.delete(_detail(world, world.project_root))
    assert response.status_code == 200
    assert response.json()["data"]["status"] == "archived"

    assert world.root_id not in await world.owner.list_ids()
    assert world.root_id in await world.owner.list_ids(include_archived="true")
    assert world.root_id in await world.owner.list_ids(status="archived")
    assert world.root_id not in await world.owner.list_ids(status="active")
    # 明細仍可查；重複封存是冪等的
    assert (await world.owner.get(_detail(world, world.project_root))).status_code == 200
    assert (await world.owner.delete(_detail(world, world.project_root))).status_code == 200


async def test_archived_project_is_read_only(world: World) -> None:
    await world.owner.delete(_detail(world, world.project_root))
    assert (
        await world.owner.patch(_detail(world, world.project_root), {"name": "改名"})
    ).status_code == 409
    added = await add_member(world.owner, world.root_id, world.colleague.account)
    assert added.status_code == 409


async def test_list_pagination_and_meta(world: World) -> None:
    for index in range(3):
        await make_project(world.owner, f"分頁 {index}")
    response = await world.owner.get(PROJECTS, page=1, page_size=2)
    body = response.json()
    assert response.status_code == 200
    assert len(body["data"]) == 2
    assert body["meta"]["page"] == 1
    assert body["meta"]["page_size"] == 2
    assert body["meta"]["total"] == 4  # root 專案＋3 個
    page2 = (await world.owner.get(PROJECTS, page=2, page_size=2)).json()
    assert {p["id"] for p in body["data"]}.isdisjoint({p["id"] for p in page2["data"]})
    assert (await world.owner.get(PROJECTS, page_size=101)).status_code == 422
    assert (await world.owner.get(PROJECTS, status="bogus")).status_code == 422


# ---- 修改 ----


async def test_owner_and_admin_can_update_member_cannot(world: World) -> None:
    path = _detail(world, world.project_root)
    updated = await world.owner.patch(path, {"name": "新名稱", "description": "說明"})
    assert updated.status_code == 200
    assert updated.json()["data"]["name"] == "新名稱"
    assert updated.json()["data"]["description"] == "說明"
    assert (await world.dept_admin.patch(path, {"description": None})).status_code == 200
    assert (await world.admin.patch(path, {"name": "管理者改名"})).status_code == 200

    assert (await world.member.patch(path, {"name": "成員改名"})).status_code == 403
    assert (await world.auditor.patch(path, {"name": "稽核改名"})).status_code == 403
    assert (await world.colleague.patch(path, {"name": "外人改名"})).status_code == 404
    assert (await world.other_dept_admin.patch(path, {"name": "別部門管理者"})).status_code == 404
    assert (await world.owner.patch(path, {})).status_code == 422
    assert (await world.owner.patch(path, {"name": "  "})).status_code == 422


# ---- 成員 ----


async def test_non_owner_member_cannot_change_members(world: World) -> None:
    path = f"{_detail(world, world.project_root)}/members"
    response = await world.member.post(path, {"user_id": str(world.colleague.id)})
    assert response.status_code == 403
    response = await world.member.delete(f"{path}/{world.owner.id}")
    assert response.status_code == 403
    # 成員仍然讀得到成員名單
    assert (await world.member.get(path)).status_code == 200
    # 被拒絕後同事仍然看不到
    assert world.root_id not in await world.colleague.list_ids()


async def test_auditor_member_writes_are_forbidden(world: World) -> None:
    path = f"{_detail(world, world.project_root)}/members"
    assert (await world.auditor.post(path, {"user_id": str(world.colleague.id)})).status_code == 403
    assert (await world.auditor.delete(f"{path}/{world.member.id}")).status_code == 403
    assert (await world.auditor.delete(_detail(world, world.project_root))).status_code == 403


async def test_owner_adds_member_by_user_id_or_employee_no(world: World) -> None:
    path = f"{_detail(world, world.project_root)}/members"
    by_id = await world.owner.post(path, {"user_id": str(world.colleague.id)})
    assert by_id.status_code == 201
    assert by_id.json()["data"]["role"] == "member"
    assert world.root_id in await world.colleague.list_ids()

    extra = await create_user_in(
        world.database_url, uuid.UUID(str(world.project_root["department"]["id"])), GENERAL_USER
    )
    by_no = await world.owner.post(path, {"employee_no": extra.employee_no, "role": "owner"})
    assert by_no.status_code == 201
    assert by_no.json()["data"]["role"] == "owner"


async def test_add_member_rejections(world: World) -> None:
    path = f"{_detail(world, world.project_root)}/members"
    duplicate = await world.owner.post(path, {"user_id": str(world.member.id)})
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "CONFLICT"
    assert (await world.owner.post(path, {"user_id": str(uuid.uuid4())})).status_code == 422
    assert (await world.owner.post(path, {"employee_no": "不存在的編號"})).status_code == 422
    assert (await world.owner.post(path, {})).status_code == 422
    both = {"user_id": str(world.colleague.id), "employee_no": world.colleague.account.employee_no}
    assert (await world.owner.post(path, both)).status_code == 422
    assert (
        await world.owner.post(path, {"user_id": str(world.colleague.id), "role": "boss"})
    ).status_code == 422


async def test_remove_member_rules(world: World) -> None:
    path = f"{_detail(world, world.project_root)}/members"
    # 專案建立者不能被移出
    assert (await world.owner.delete(f"{path}/{world.owner.id}")).status_code == 409
    # 不是成員
    assert (await world.owner.delete(f"{path}/{world.colleague.id}")).status_code == 404
    # 管理者可以移除成員
    assert (await world.dept_admin.delete(f"{path}/{world.member.id}")).status_code == 200


async def test_member_list_shape(world: World) -> None:
    members = (await world.owner.get(f"{_detail(world, world.project_root)}/members")).json()[
        "data"
    ]
    assert members[0]["role"] == "owner"
    assert set(members[0]) == {"user_id", "employee_no", "username", "email", "role", "created_at"}


# ---- 稽核 ----


async def test_mutations_write_audit_logs(world: World) -> None:
    path = _detail(world, world.project_root)
    await world.owner.patch(path, {"name": "稽核用改名"})
    await world.owner.post(f"{path}/members", {"user_id": str(world.colleague.id)})
    await world.owner.delete(f"{path}/members/{world.colleague.id}")
    await world.owner.delete(path)

    rows = await audit_rows(world.database_url, user_id=world.owner.id)
    by_action = {row.action: row for row in rows if row.resource_id == world.root_id}
    assert {
        "project.update",
        "project.archive",
        "project.member.add",
        "project.member.remove",
    } <= set(by_action)
    assert by_action["project.member.add"].details["user_id"] == str(world.colleague.id)
    assert by_action["project.update"].details["fields"] == ["name"]
    created = [row for row in rows if row.action == "project.create"]
    assert created and created[0].resource_type == "project"


async def test_denied_write_leaves_no_mutation_audit(world: World) -> None:
    await world.member.patch(_detail(world, world.project_root), {"name": "被拒"})
    rows = await audit_rows(world.database_url, user_id=world.member.id, action="project.update")
    assert rows == []


async def test_developer_can_create_and_owns_project(
    world: World, make_auth_client: ClientFactory
) -> None:
    dept = await create_department(world.database_url)
    async with make_auth_client() as client:
        dev = await sign_in(client, await create_user_in(world.database_url, dept, DEVELOPER))
        project = await make_project(dev, "開發者專案")
        assert project["can_write"] is True
        assert str(project["id"]) in await dev.list_ids()
