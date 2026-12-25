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
