"""`/api/v1/roles`、`/api/v1/permissions`：內建角色唯讀、自訂角色 CRUD、稽核。"""

from __future__ import annotations

import uuid

import pytest

from app.core.permissions import GENERAL_USER, PERMISSIONS, ROLES_BY_CODE, SYSTEM_ADMIN
from tests.admin_helpers import create_account, create_custom_role, token_for
from tests.auth_helpers import audit_rows
from tests.conftest import ClientFactory

ROLES = "/api/v1/roles"


@pytest.mark.integration
async def test_lists_builtin_roles_flagged_readonly_and_all_permissions(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    admin = await create_account(migrated_database, None, SYSTEM_ADMIN)
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        roles = await client.get(ROLES, headers=headers)
        permissions = await client.get("/api/v1/permissions", headers=headers)

    by_code = {r["code"]: r for r in roles.json()["data"]}
    assert set(ROLES_BY_CODE) <= set(by_code)
    for code, definition in ROLES_BY_CODE.items():
        assert by_code[code]["builtin"] is True
        assert set(definition.permissions) <= set(by_code[code]["permissions"])
    assert by_code[SYSTEM_ADMIN]["user_count"] >= 1
    assert {p["code"] for p in permissions.json()["data"]} == set(PERMISSIONS)


@pytest.mark.integration
async def test_builtin_roles_cannot_be_modified_or_deleted(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    admin = await create_account(migrated_database, None, SYSTEM_ADMIN)
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        by_code = {
            r["code"]: r["id"] for r in (await client.get(ROLES, headers=headers)).json()["data"]
        }
        for code in ROLES_BY_CODE:
            role_id = by_code[code]
            delete = await client.delete(f"{ROLES}/{role_id}", headers=headers)
            rename = await client.patch(
                f"{ROLES}/{role_id}", headers=headers, json={"name": "改名"}
            )
            perms = await client.post(
                f"{ROLES}/{role_id}/permissions", headers=headers, json={"permission_codes": []}
            )
            for response in (delete, rename, perms):
                assert response.status_code == 409, (code, response.text)
                assert response.json()["error"]["code"] == "CONFLICT"
        # 刪除被拒後角色與權限都還在
        after = {r["code"]: r for r in (await client.get(ROLES, headers=headers)).json()["data"]}
        assert set(ROLES_BY_CODE) <= set(after)
        assert after[SYSTEM_ADMIN]["permissions"]


@pytest.mark.integration
async def test_custom_role_create_update_set_permissions_delete_with_audit(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    admin = await create_account(migrated_database, None, SYSTEM_ADMIN)
    code = f"qa_{uuid.uuid4().hex[:8]}"
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        created = await client.post(
            ROLES,
            headers=headers,
            json={"code": code, "name": f"品管 {code}", "permission_codes": ["projects.read"]},
        )
        assert created.status_code == 201, created.text
        role = created.json()["data"]
        assert role["builtin"] is False
        assert role["permissions"] == ["projects.read"]

        dup = await client.post(ROLES, headers=headers, json={"code": code, "name": "另一個名字"})
        assert dup.status_code == 409
        bad_code = await client.post(ROLES, headers=headers, json={"code": "Bad Code", "name": "x"})
        assert bad_code.status_code == 422
        unknown_perm = await client.post(
            ROLES,
            headers=headers,
            json={"code": f"{code}_x", "name": "x", "permission_codes": ["nope.read"]},
        )
        assert unknown_perm.status_code == 422

        renamed = await client.patch(
            f"{ROLES}/{role['id']}", headers=headers, json={"name": "新名字 " + code}
        )
        assert renamed.json()["data"]["name"] == "新名字 " + code

        replaced = await client.post(
            f"{ROLES}/{role['id']}/permissions",
            headers=headers,
            json={"permission_codes": ["users.read", "projects.read", "audit_logs.read"]},
        )
        assert replaced.status_code == 200
        assert replaced.json()["data"]["permissions"] == [
            "audit_logs.read",
            "projects.read",
            "users.read",
        ]

        shrunk = await client.post(
            f"{ROLES}/{role['id']}/permissions",
            headers=headers,
            json={"permission_codes": ["users.read"]},
        )
        assert shrunk.json()["data"]["permissions"] == ["users.read"]

        deleted = await client.delete(f"{ROLES}/{role['id']}", headers=headers)
        assert deleted.status_code == 204
        missing = await client.delete(f"{ROLES}/{role['id']}", headers=headers)
        assert missing.status_code == 404
        listing = await client.get(ROLES, headers=headers)
        assert role["id"] not in {r["id"] for r in listing.json()["data"]}

    for action in ("role.created", "role.updated", "role.permissions_changed", "role.deleted"):
        rows = await audit_rows(migrated_database, user_id=admin.id, action=action)
        assert role["id"] in {r.resource_id for r in rows}, action
    changed = [
        r
        for r in await audit_rows(
            migrated_database, user_id=admin.id, action="role.permissions_changed"
        )
        if r.resource_id == role["id"]
    ]
    assert changed[0].details["added"] == ["audit_logs.read", "users.read"]
    assert changed[1].details["removed"] == ["audit_logs.read", "projects.read"]


@pytest.mark.integration
async def test_role_with_assigned_users_cannot_be_deleted_until_unassigned(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    admin = await create_account(migrated_database, None, SYSTEM_ADMIN)
    holder = await create_account(migrated_database, None, GENERAL_USER)
    role_id, role_code = await create_custom_role(migrated_database, assign_to=holder.id)
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        refused = await client.delete(f"{ROLES}/{role_id}", headers=headers)
        assert refused.status_code == 409
        assert "1" in refused.json()["error"]["message"]

        listed = {r["code"]: r for r in (await client.get(ROLES, headers=headers)).json()["data"]}
        assert listed[role_code]["user_count"] == 1

        unassign = await client.patch(
            f"/api/v1/users/{holder.id}", headers=headers, json={"role_codes": [GENERAL_USER]}
        )
        assert unassign.status_code == 200
        allowed = await client.delete(f"{ROLES}/{role_id}", headers=headers)
    assert allowed.status_code == 204


@pytest.mark.integration
async def test_custom_role_permissions_take_effect_for_assigned_users(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    admin = await create_account(migrated_database, None, SYSTEM_ADMIN)
    holder = await create_account(migrated_database, None)
    role_id, _ = await create_custom_role(migrated_database, assign_to=holder.id)
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        holder_headers = await token_for(client, holder)
        assert (await client.get("/api/v1/users", headers=holder_headers)).status_code == 403
        await client.post(
            f"{ROLES}/{role_id}/permissions",
            headers=headers,
            json={"permission_codes": ["users.read"]},
        )
        assert (await client.get("/api/v1/users", headers=holder_headers)).status_code == 200
