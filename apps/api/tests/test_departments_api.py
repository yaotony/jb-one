"""`/api/v1/departments`：階層列表、建立、修改、部門範圍、稽核。"""

from __future__ import annotations

import uuid

import pytest

from app.core.permissions import DEPARTMENT_ADMIN, GENERAL_USER, SYSTEM_ADMIN
from tests.admin_helpers import create_account, create_tree, token_for
from tests.auth_helpers import audit_rows
from tests.conftest import ClientFactory

DEPARTMENTS = "/api/v1/departments"


@pytest.mark.integration
async def test_list_is_hierarchical_depth_first_with_counts(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree = await create_tree(migrated_database)
    admin = await create_account(migrated_database, tree.root, SYSTEM_ADMIN)
    await create_account(migrated_database, tree.child, GENERAL_USER)
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        response = await client.get(DEPARTMENTS, headers=headers)

    items = response.json()["data"]
    order = [i["id"] for i in items]
    ids = [str(tree.root.id), str(tree.child.id), str(tree.grandchild.id)]
    assert [order.index(i) for i in ids] == sorted(order.index(i) for i in ids)
    assert order.index(str(tree.child.id)) == order.index(str(tree.root.id)) + 1
    by_id = {i["id"]: i for i in items}
    root, child, grand = (by_id[i] for i in ids)
    assert (root["depth"], child["depth"], grand["depth"]) == (0, 1, 2)
    assert child["parent_id"] == str(tree.root.id)
    assert (root["user_count"], child["user_count"], grand["user_count"]) == (1, 1, 0)
    assert (root["child_count"], child["child_count"], grand["child_count"]) == (1, 1, 0)


@pytest.mark.integration
async def test_system_admin_creates_updates_and_moves_departments_with_audit(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree = await create_tree(migrated_database)
    admin = await create_account(migrated_database, tree.root, SYSTEM_ADMIN)
    code = f"new-{uuid.uuid4().hex[:8]}"
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        created = await client.post(
            DEPARTMENTS,
            headers=headers,
            json={"code": code, "name": "新部門", "parent_id": str(tree.child.id)},
        )
        assert created.status_code == 201, created.text
        new_id = created.json()["data"]["id"]
        assert created.json()["data"]["depth"] == 2

        top = await client.post(
            DEPARTMENTS, headers=headers, json={"code": f"{code}-top", "name": "頂層"}
        )
        assert top.status_code == 201
        assert top.json()["data"]["parent_id"] is None

        dup = await client.post(
            DEPARTMENTS, headers=headers, json={"code": code.upper(), "name": "重複"}
        )
        assert dup.status_code == 409
        assert dup.json()["error"]["code"] == "CONFLICT"

        renamed = await client.patch(
            f"{DEPARTMENTS}/{new_id}", headers=headers, json={"name": "改名後"}
        )
        assert renamed.json()["data"]["name"] == "改名後"

        moved = await client.patch(
            f"{DEPARTMENTS}/{new_id}", headers=headers, json={"parent_id": str(tree.other.id)}
        )
        assert moved.status_code == 200
        assert moved.json()["data"]["parent_id"] == str(tree.other.id)

        to_top = await client.patch(
            f"{DEPARTMENTS}/{new_id}", headers=headers, json={"parent_id": None}
        )
        assert to_top.json()["data"]["parent_id"] is None

        # 不能形成迴圈：root 移到自己的孫部門底下
        cycle = await client.patch(
            f"{DEPARTMENTS}/{tree.root.id}",
            headers=headers,
            json={"parent_id": str(tree.grandchild.id)},
        )
        self_parent = await client.patch(
            f"{DEPARTMENTS}/{tree.root.id}", headers=headers, json={"parent_id": str(tree.root.id)}
        )
        bad_parent = await client.post(
            DEPARTMENTS,
            headers=headers,
            json={"code": f"{code}-x", "name": "x", "parent_id": str(uuid.uuid4())},
        )
        bad_code = await client.post(
            DEPARTMENTS, headers=headers, json={"code": "含 空白", "name": "x"}
        )

    assert cycle.status_code == 409
    assert self_parent.status_code == 409
    assert bad_parent.status_code == 422
    assert bad_code.status_code == 422
    created_rows = await audit_rows(
        migrated_database, user_id=admin.id, action="department.created"
    )
    assert str(new_id) in {r.resource_id for r in created_rows}
    updated_rows = await audit_rows(
        migrated_database, user_id=admin.id, action="department.updated"
    )
    assert [r.resource_id for r in updated_rows].count(str(new_id)) == 3


@pytest.mark.integration
async def test_department_admin_is_limited_to_own_tree(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree = await create_tree(migrated_database)
    dept_admin = await create_account(migrated_database, tree.child, DEPARTMENT_ADMIN)
    code = f"sub-{uuid.uuid4().hex[:8]}"
    async with make_auth_client() as client:
        headers = await token_for(client, dept_admin)
        listing = await client.get(DEPARTMENTS, headers=headers)
        visible = {i["id"]: i for i in listing.json()["data"]}
        assert set(visible) >= {str(tree.child.id), str(tree.grandchild.id)}
        assert str(tree.root.id) not in visible  # 上層看不到
        assert str(tree.other.id) not in visible
        assert visible[str(tree.child.id)]["depth"] == 0  # 可見範圍內的最上層

        created = await client.post(
            DEPARTMENTS,
            headers=headers,
            json={"code": code, "name": "下層新部門", "parent_id": str(tree.grandchild.id)},
        )
        assert created.status_code == 201, created.text

        renamed = await client.patch(
            f"{DEPARTMENTS}/{tree.grandchild.id}", headers=headers, json={"name": "孫部門改名"}
        )
        assert renamed.status_code == 200

        denied = [
            await client.post(
                DEPARTMENTS,
                headers=headers,
                json={"code": f"{code}-o", "name": "x", "parent_id": str(tree.other.id)},
            ),
            await client.post(
                DEPARTMENTS, headers=headers, json={"code": f"{code}-t", "name": "頂層"}
            ),
            await client.patch(
                f"{DEPARTMENTS}/{tree.root.id}", headers=headers, json={"name": "越權"}
            ),
            await client.patch(
                f"{DEPARTMENTS}/{tree.other.id}", headers=headers, json={"name": "越權"}
            ),
            await client.patch(
                f"{DEPARTMENTS}/{tree.grandchild.id}",
                headers=headers,
                json={"parent_id": str(tree.root.id)},
            ),
            await client.patch(
                f"{DEPARTMENTS}/{tree.grandchild.id}", headers=headers, json={"parent_id": None}
            ),
        ]
    for response in denied:
        assert response.status_code == 403, response.text


@pytest.mark.integration
async def test_set_and_clear_department_manager_with_audit(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree = await create_tree(migrated_database)
    admin = await create_account(migrated_database, tree.root, SYSTEM_ADMIN)
    manager = await create_account(migrated_database, tree.child, GENERAL_USER)
    path = f"{DEPARTMENTS}/{tree.child.id}"
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        before = await client.get(DEPARTMENTS, headers=headers)
        set_response = await client.patch(
            path, headers=headers, json={"manager_user_id": str(manager.id)}
        )
        listing = await client.get(DEPARTMENTS, headers=headers)
        same = await client.patch(path, headers=headers, json={"manager_user_id": str(manager.id)})
        untouched = await client.patch(path, headers=headers, json={"name": "只改名"})
        cleared = await client.patch(path, headers=headers, json={"manager_user_id": None})

    assert {i["id"]: i["manager"] for i in before.json()["data"]}[str(tree.child.id)] is None
    assert set_response.status_code == 200, set_response.text
    assert set_response.json()["data"]["manager"] == {
        "id": str(manager.id),
        "employee_no": manager.employee_no,
        "username": manager.username,
    }
    by_id = {i["id"]: i for i in listing.json()["data"]}
    assert by_id[str(tree.child.id)]["manager"]["id"] == str(manager.id)
    assert by_id[str(tree.root.id)]["manager"] is None
    assert same.status_code == 200
    # 沒帶 manager_user_id 不會動到主管
    assert untouched.json()["data"]["manager"]["id"] == str(manager.id)
    assert cleared.status_code == 200
    assert cleared.json()["data"]["manager"] is None

    rows = [
        r
        for r in await audit_rows(migrated_database, user_id=admin.id, action="department.updated")
        if r.resource_id == str(tree.child.id)
    ]
    manager_changes = [
        r.details["changes"]["manager_user_id"]
        for r in rows
        if "manager_user_id" in r.details["changes"]
    ]
    assert manager_changes == [
        {"from": None, "to": str(manager.id)},
        {"from": str(manager.id), "to": None},
    ]


@pytest.mark.integration
async def test_department_manager_must_exist_and_be_active(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree = await create_tree(migrated_database)
    admin = await create_account(migrated_database, tree.root, SYSTEM_ADMIN)
    disabled = await create_account(migrated_database, tree.child, GENERAL_USER, status="disabled")
    path = f"{DEPARTMENTS}/{tree.child.id}"
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        inactive = await client.patch(
            path, headers=headers, json={"manager_user_id": str(disabled.id)}
        )
        missing = await client.patch(
            path, headers=headers, json={"manager_user_id": str(uuid.uuid4())}
        )

    assert inactive.status_code == 409
    assert inactive.json()["error"]["message"] == "停用的使用者不能設為部門主管"
    assert missing.status_code == 422
    assert missing.json()["error"]["details"] == [{"field": "manager_user_id"}]


@pytest.mark.integration
async def test_department_admin_manager_is_limited_to_own_scope(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree = await create_tree(migrated_database)
    dept_admin = await create_account(migrated_database, tree.child, DEPARTMENT_ADMIN)
    inside = await create_account(migrated_database, tree.grandchild, GENERAL_USER)
    outside = await create_account(migrated_database, tree.other, GENERAL_USER)
    above = await create_account(migrated_database, tree.root, GENERAL_USER)
    async with make_auth_client() as client:
        headers = await token_for(client, dept_admin)
        ok = await client.patch(
            f"{DEPARTMENTS}/{tree.grandchild.id}",
            headers=headers,
            json={"manager_user_id": str(inside.id)},
        )
        outside_user = await client.patch(
            f"{DEPARTMENTS}/{tree.grandchild.id}",
            headers=headers,
            json={"manager_user_id": str(outside.id)},
        )
        above_user = await client.patch(
            f"{DEPARTMENTS}/{tree.grandchild.id}",
            headers=headers,
            json={"manager_user_id": str(above.id)},
        )
        outside_department = await client.patch(
            f"{DEPARTMENTS}/{tree.other.id}",
            headers=headers,
            json={"manager_user_id": str(inside.id)},
        )

    assert ok.status_code == 200, ok.text
    assert ok.json()["data"]["manager"]["id"] == str(inside.id)
    assert outside_user.status_code == 403
    assert outside_user.json()["error"]["message"] == "這位使用者不在你的部門範圍內"
    assert above_user.status_code == 403
    assert outside_department.status_code == 403
