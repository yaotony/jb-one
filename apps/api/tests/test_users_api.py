"""`/api/v1/users`：列表、建立、修改、部門範圍、CSV 匯入、解除 SSO、稽核。"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest

from app.core.permissions import DEPARTMENT_ADMIN, GENERAL_USER, SYSTEM_ADMIN
from tests.admin_helpers import (
    Tree,
    bind_sso,
    count_users_with_employee_nos,
    create_account,
    create_tree,
    fetch_user,
    token_for,
)
from tests.auth_helpers import audit_rows, login
from tests.conftest import ClientFactory

USERS = "/api/v1/users"


def _new_user_payload(department_id: uuid.UUID, **overrides: Any) -> dict[str, Any]:
    suffix = uuid.uuid4().hex[:10]
    payload: dict[str, Any] = {
        "employee_no": f"N{suffix}",
        "username": f"new_{suffix}",
        "email": f"New.{suffix}@Example.com",
        "department_id": str(department_id),
        "role_codes": [GENERAL_USER],
    }
    payload.update(overrides)
    return payload


def _csv(
    rows: list[str], header: str = "employee_no,username,email,department_code,roles"
) -> bytes:
    return ("\n".join([header, *rows]) + "\n").encode()


async def _import(
    client: httpx.AsyncClient, headers: dict[str, str], body: bytes
) -> httpx.Response:
    return await client.post(
        f"{USERS}/import", headers={**headers, "Content-Type": "text/csv"}, content=body
    )


# ---- 建立、查詢、修改 ----


@pytest.mark.integration
async def test_system_admin_creates_user_with_roles_and_audit(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree = await create_tree(migrated_database)
    admin = await create_account(migrated_database, tree.root, SYSTEM_ADMIN)
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        payload = _new_user_payload(
            tree.other.id,
            role_codes=[GENERAL_USER, DEPARTMENT_ADMIN],
            password="a-long-password-123",
        )
        response = await client.post(USERS, headers=headers, json=payload)

        assert response.status_code == 201, response.text
        data = response.json()["data"]
        assert data["email"] == payload["email"].lower()
        assert data["department"]["id"] == str(tree.other.id)
        assert sorted(r["code"] for r in data["roles"]) == [DEPARTMENT_ADMIN, GENERAL_USER]
        assert data["password_login_enabled"] is True
        assert data["sso_bound"] is False
        assert "password_hash" not in data and "a-long-password-123" not in str(data)

        # 新帳號可以用員工編號登入
        created = await client.post(
            "/api/v1/auth/login",
            json={"identifier": payload["employee_no"], "password": "a-long-password-123"},
        )
        assert created.status_code == 200

    rows = await audit_rows(migrated_database, user_id=admin.id, action="user.created")
    assert [row.resource_id for row in rows] == [data["id"]]
    assert "a-long-password-123" not in str(rows[0].details)


@pytest.mark.integration
async def test_create_rejects_duplicates_and_unknown_role_and_login_without_password(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree = await create_tree(migrated_database)
    admin = await create_account(migrated_database, tree.root, SYSTEM_ADMIN)
    existing = await create_account(migrated_database, tree.root, GENERAL_USER)
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        dup_no = await client.post(
            USERS,
            headers=headers,
            json=_new_user_payload(tree.root.id, employee_no=existing.employee_no),
        )
        dup_mail = await client.post(
            USERS,
            headers=headers,
            json=_new_user_payload(tree.root.id, email=existing.email.upper()),
        )
        bad_role = await client.post(
            USERS, headers=headers, json=_new_user_payload(tree.root.id, role_codes=["nope"])
        )
        no_password = await client.post(
            USERS,
            headers=headers,
            json=_new_user_payload(tree.root.id, password_login_enabled=True),
        )
        bad_dept = await client.post(USERS, headers=headers, json=_new_user_payload(uuid.uuid4()))

    assert dup_no.status_code == 409
    assert dup_no.json()["error"]["code"] == "CONFLICT"
    assert dup_mail.status_code == 409
    assert bad_role.status_code == 422
    assert bad_role.json()["error"]["code"] == "VALIDATION_ERROR"
    assert no_password.status_code == 422
    assert bad_dept.status_code == 422


@pytest.mark.integration
async def test_list_supports_paging_sorting_search_and_filters(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree = await create_tree(migrated_database)
    admin = await create_account(migrated_database, tree.root, SYSTEM_ADMIN)
    members = [await create_account(migrated_database, tree.child, GENERAL_USER) for _ in range(3)]
    disabled = await create_account(migrated_database, tree.child, GENERAL_USER, status="disabled")
    await create_account(migrated_database, tree.other, GENERAL_USER)
    async with make_auth_client() as client:
        headers = await token_for(client, admin)

        # 部門篩選含下層：root 底下有 admin、4 位 child 成員
        by_root = await client.get(
            USERS, headers=headers, params={"department_id": str(tree.root.id)}
        )
        assert by_root.json()["meta"]["total"] == 5

        page1 = await client.get(
            USERS,
            headers=headers,
            params={"department_id": str(tree.child.id), "page_size": 3, "sort": "-employee_no"},
        )
        body = page1.json()
        assert body["meta"] == {"page": 1, "page_size": 3, "total": 4}
        numbers = [u["employee_no"] for u in body["data"]]
        assert numbers == sorted(numbers, reverse=True)
        page2 = await client.get(
            USERS,
            headers=headers,
            params={
                "department_id": str(tree.child.id),
                "page_size": 3,
                "page": 2,
                "sort": "-employee_no",
            },
        )
        assert len(page2.json()["data"]) == 1

        search = await client.get(
            USERS, headers=headers, params={"q": members[0].email[:12].lower()}
        )
        assert members[0].id.hex not in search.text  # id 為帶連字號的字串
        assert any(u["id"] == str(members[0].id) for u in search.json()["data"])
        by_no = await client.get(USERS, headers=headers, params={"q": members[1].employee_no})
        assert [u["id"] for u in by_no.json()["data"]] == [str(members[1].id)]
        wildcard = await client.get(USERS, headers=headers, params={"q": "%"})
        assert wildcard.json()["meta"]["total"] == 0

        status = await client.get(
            USERS,
            headers=headers,
            params={"department_id": str(tree.child.id), "status": "disabled"},
        )
        assert [u["id"] for u in status.json()["data"]] == [str(disabled.id)]

        bad_sort = await client.get(USERS, headers=headers, params={"sort": "password_hash"})
        assert bad_sort.status_code == 422


@pytest.mark.integration
async def test_patch_updates_fields_roles_and_disables_user(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree = await create_tree(migrated_database)
    admin = await create_account(migrated_database, tree.root, SYSTEM_ADMIN)
    target = await create_account(migrated_database, tree.child, GENERAL_USER)
    renamed = f"改過的名字{uuid.uuid4().hex[:8]}"
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        target_token = await token_for(client, target)

        patched = await client.patch(
            f"{USERS}/{target.id}",
            headers=headers,
            json={
                "username": renamed,
                "department_id": str(tree.other.id),
                "password_login_enabled": False,
                "role_codes": [DEPARTMENT_ADMIN],
            },
        )
        assert patched.status_code == 200, patched.text
        data = patched.json()["data"]
        assert data["username"] == renamed
        assert data["department"]["id"] == str(tree.other.id)
        assert data["password_login_enabled"] is False
        assert [r["code"] for r in data["roles"]] == [DEPARTMENT_ADMIN]

        # 角色異動立即生效：原本沒有 users.read 的人現在有了
        assert (await client.get(USERS, headers=target_token)).status_code == 200

        disabled = await client.patch(
            f"{USERS}/{target.id}", headers=headers, json={"status": "disabled"}
        )
        assert disabled.status_code == 200
        assert disabled.json()["data"]["status"] == "disabled"
        # 停用後 access token 立即失效
        assert (await client.get(USERS, headers=target_token)).status_code == 401

        reenabled = await client.patch(
            f"{USERS}/{target.id}", headers=headers, json={"status": "active"}
        )
        assert reenabled.json()["data"]["status"] == "active"

    for action in ("user.updated", "user.roles_changed", "user.disabled", "user.enabled"):
        rows = await audit_rows(migrated_database, user_id=admin.id, action=action)
        assert [r.resource_id for r in rows] == [str(target.id)], action
    updated = (await audit_rows(migrated_database, user_id=admin.id, action="user.updated"))[0]
    assert updated.details["changes"]["username"]["to"] == renamed
    assert updated.details["changes"]["local_login_enabled"] == {"from": True, "to": False}


@pytest.mark.integration
async def test_cannot_disable_or_change_roles_of_self(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    admin = await create_account(migrated_database, None, SYSTEM_ADMIN)
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        disable = await client.patch(
            f"{USERS}/{admin.id}", headers=headers, json={"status": "disabled"}
        )
        demote = await client.patch(f"{USERS}/{admin.id}", headers=headers, json={"role_codes": []})
    assert disable.status_code == 409
    assert demote.status_code == 409


@pytest.mark.integration
async def test_admin_password_reset_revokes_sessions(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    admin = await create_account(migrated_database, None, SYSTEM_ADMIN)
    target = await create_account(migrated_database, None, GENERAL_USER)
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        await login(client, target)  # 目標使用者有一個有效的 refresh token
        reset = await client.patch(
            f"{USERS}/{target.id}", headers=headers, json={"password": "brand-new-password-1"}
        )
        assert reset.status_code == 200
        old = await login(client, target)
        new = await login(client, target, password="brand-new-password-1")
    assert old.status_code == 401
    assert new.status_code == 200
    rows = await audit_rows(migrated_database, user_id=admin.id, action="user.credential_reset")
    assert len(rows) == 1
    assert "brand-new-password-1" not in str(rows[0].details)


# ---- 部門範圍 ----


async def _dept_admin_setup(
    migrated_database: str,
) -> tuple[Tree, Any, Any, Any, Any]:
    tree = await create_tree(migrated_database)
    dept_admin = await create_account(migrated_database, tree.root, DEPARTMENT_ADMIN)
    in_child = await create_account(migrated_database, tree.child, GENERAL_USER)
    in_grand = await create_account(migrated_database, tree.grandchild, GENERAL_USER)
    elsewhere = await create_account(migrated_database, tree.other, GENERAL_USER)
    return tree, dept_admin, in_child, in_grand, elsewhere


@pytest.mark.integration
async def test_department_admin_sees_own_and_descendant_departments_only(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree, dept_admin, in_child, in_grand, elsewhere = await _dept_admin_setup(migrated_database)
    async with make_auth_client() as client:
        headers = await token_for(client, dept_admin)
        listing = await client.get(USERS, headers=headers, params={"page_size": 100})
        ids = {u["id"] for u in listing.json()["data"]}
        assert {str(dept_admin.id), str(in_child.id), str(in_grand.id)} <= ids
        assert str(elsewhere.id) not in ids
        assert listing.json()["meta"]["total"] == 3

        assert (await client.get(f"{USERS}/{in_grand.id}", headers=headers)).status_code == 200
        denied = await client.get(f"{USERS}/{elsewhere.id}", headers=headers)
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "FORBIDDEN"

        filtered = await client.get(
            USERS, headers=headers, params={"department_id": str(tree.other.id)}
        )
        assert filtered.status_code == 403


@pytest.mark.integration
async def test_department_admin_cannot_modify_or_create_outside_scope(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree, dept_admin, in_child, _, elsewhere = await _dept_admin_setup(migrated_database)
    async with make_auth_client() as client:
        headers = await token_for(client, dept_admin)
        patch_other = await client.patch(
            f"{USERS}/{elsewhere.id}", headers=headers, json={"username": "hijack"}
        )
        move_out = await client.patch(
            f"{USERS}/{in_child.id}", headers=headers, json={"department_id": str(tree.other.id)}
        )
        create_out = await client.post(
            USERS, headers=headers, json=_new_user_payload(tree.other.id)
        )
        unbind_other = await client.post(f"{USERS}/{elsewhere.id}/unbind-sso", headers=headers)
        create_in = await client.post(
            USERS, headers=headers, json=_new_user_payload(tree.grandchild.id)
        )
        move_in = await client.patch(
            f"{USERS}/{in_child.id}",
            headers=headers,
            json={"department_id": str(tree.grandchild.id)},
        )

    for response in (patch_other, move_out, create_out, unbind_other):
        assert response.status_code == 403, response.text
    assert create_in.status_code == 201
    assert move_in.status_code == 200
    assert (await fetch_user(migrated_database, elsewhere.id)).username == elsewhere.username


@pytest.mark.integration
async def test_department_admin_cannot_escalate_privileges(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree, dept_admin, in_child, _, _ = await _dept_admin_setup(migrated_database)
    system_admin_in_tree = await create_account(migrated_database, tree.child, SYSTEM_ADMIN)
    async with make_auth_client() as client:
        headers = await token_for(client, dept_admin)
        grant = await client.patch(
            f"{USERS}/{in_child.id}", headers=headers, json={"role_codes": [SYSTEM_ADMIN]}
        )
        create_admin = await client.post(
            USERS, headers=headers, json=_new_user_payload(tree.root.id, role_codes=[SYSTEM_ADMIN])
        )
        touch_admin = await client.patch(
            f"{USERS}/{system_admin_in_tree.id}", headers=headers, json={"status": "disabled"}
        )
        reset_admin = await client.patch(
            f"{USERS}/{system_admin_in_tree.id}",
            headers=headers,
            json={"password": "attacker-chosen-password"},
        )
    for response in (grant, create_admin, touch_admin, reset_admin):
        assert response.status_code == 403, response.text


# ---- CSV 匯入 ----


@pytest.mark.integration
async def test_import_valid_csv_creates_users(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree = await create_tree(migrated_database)
    admin = await create_account(migrated_database, tree.root, SYSTEM_ADMIN)
    s = uuid.uuid4().hex[:8]
    body = _csv(
        [
            f"E1{s},甲{s},Alpha.{s}@example.com,{tree.child.code},{GENERAL_USER};{DEPARTMENT_ADMIN}",
            f"E2{s},乙{s},beta.{s}@example.com,{tree.other.code},",
            "",
        ]
    )
    # Excel 另存的 UTF-8 CSV 會帶 BOM
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        response = await _import(client, headers, b"\xef\xbb\xbf" + body)
        listing = await client.get(USERS, headers=headers, params={"q": s})

    assert response.status_code == 201, response.text
    assert response.json()["data"] == {"created": 2}
    by_no = {u["employee_no"]: u for u in listing.json()["data"]}
    assert sorted(r["code"] for r in by_no[f"E1{s}"]["roles"]) == [DEPARTMENT_ADMIN, GENERAL_USER]
    assert [r["code"] for r in by_no[f"E2{s}"]["roles"]] == [GENERAL_USER]  # 留空 = 一般使用者
    assert by_no[f"E1{s}"]["email"] == f"alpha.{s}@example.com"
    assert by_no[f"E1{s}"]["password_login_enabled"] is False
    rows = await audit_rows(migrated_database, user_id=admin.id, action="user.imported")
    assert rows[-1].details["count"] == 2


@pytest.mark.integration
async def test_import_rejects_whole_batch_on_duplicates_and_reports_rows(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree = await create_tree(migrated_database)
    admin = await create_account(migrated_database, tree.root, SYSTEM_ADMIN)
    existing = await create_account(migrated_database, tree.root, GENERAL_USER)
    s = uuid.uuid4().hex[:8]
    dept = tree.root.code
    body = _csv(
        [
            f"OK{s},好{s},ok.{s}@example.com,{dept},",  # 第 2 行：本身沒問題
            f"{existing.employee_no},壞{s},bad.{s}@example.com,{dept},",  # 第 3 行：員工編號已存在
            f"DUP{s},重{s},{existing.email.upper()},{dept},",  # 第 4 行：email 已存在
            f"OK{s},同{s},same.{s}@example.com,{dept},",  # 第 5 行：與第 2 行員工編號重複
        ]
    )
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        response = await _import(client, headers, body)

    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "CONFLICT"
    reported = {(d["row"], d["field"]) for d in error["details"]}
    assert reported == {(3, "employee_no"), (4, "email"), (5, "employee_no")}
    # 整批拒絕：連沒問題的第 2 行也沒建立
    assert await count_users_with_employee_nos(migrated_database, [f"OK{s}", f"DUP{s}"]) == 0


@pytest.mark.integration
async def test_import_missing_fields_return_validation_error_with_rows(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree = await create_tree(migrated_database)
    admin = await create_account(migrated_database, tree.root, SYSTEM_ADMIN)
    s = uuid.uuid4().hex[:8]
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        missing_cells = await _import(
            client,
            headers,
            _csv(
                [
                    f"A{s},甲{s},a.{s}@example.com,{tree.root.code},",
                    f"B{s},,b.{s}@example.com,{tree.root.code},",  # 第 3 行缺 username
                    f"C{s},丙{s},c.{s}@example.com,,",  # 第 4 行缺 department_code
                    f"D{s},丁{s},not-an-email,{tree.root.code},",  # 第 5 行 email 格式錯
                ]
            ),
        )
        missing_column = await _import(
            client,
            headers,
            _csv([f"A{s},甲{s},a.{s}@example.com"], header="employee_no,username,email"),
        )
        unknown = await _import(
            client,
            headers,
            _csv(
                [
                    f"U{s},甲{s},u.{s}@example.com,no-such-dept,",
                    f"V{s},乙{s},v.{s}@example.com,{tree.root.code},no_such_role",
                ]
            ),
        )
        empty = await _import(client, headers, _csv([]))

    assert missing_cells.status_code == 422
    assert missing_cells.json()["error"]["code"] == "VALIDATION_ERROR"
    assert {(d["row"], d["field"]) for d in missing_cells.json()["error"]["details"]} == {
        (3, "username"),
        (4, "department_code"),
        (5, "email"),
    }
    assert missing_column.status_code == 422
    assert missing_column.json()["error"]["details"][0]["field"] == "department_code"
    assert unknown.status_code == 422
    assert {(d["row"], d["field"]) for d in unknown.json()["error"]["details"]} == {
        (2, "department_code"),
        (3, "roles"),
    }
    assert empty.status_code == 422
    assert await count_users_with_employee_nos(migrated_database, [f"A{s}", f"U{s}", f"V{s}"]) == 0


@pytest.mark.integration
async def test_department_admin_import_limited_to_own_tree(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree, dept_admin, *_ = await _dept_admin_setup(migrated_database)
    s = uuid.uuid4().hex[:8]
    async with make_auth_client() as client:
        headers = await token_for(client, dept_admin)
        outside = await _import(
            client, headers, _csv([f"X{s},甲{s},x.{s}@example.com,{tree.other.code},"])
        )
        escalate = await _import(
            client,
            headers,
            _csv([f"Y{s},乙{s},y.{s}@example.com,{tree.child.code},{SYSTEM_ADMIN}"]),
        )
        inside = await _import(
            client, headers, _csv([f"Z{s},丙{s},z.{s}@example.com,{tree.grandchild.code},"])
        )
    assert outside.status_code == 422
    assert outside.json()["error"]["details"][0]["row"] == 2
    assert escalate.status_code == 422
    assert inside.status_code == 201


# ---- 解除 SSO ----


@pytest.mark.integration
async def test_unbind_sso_clears_binding_and_writes_audit(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    admin = await create_account(migrated_database, None, SYSTEM_ADMIN)
    target = await create_account(migrated_database, None, GENERAL_USER)
    subject = await bind_sso(migrated_database, target.id)
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        before = await client.get(f"{USERS}/{target.id}", headers=headers)
        assert before.json()["data"]["sso_bound"] is True
        unbound = await client.post(f"{USERS}/{target.id}/unbind-sso", headers=headers)
        again = await client.post(f"{USERS}/{target.id}/unbind-sso", headers=headers)

    assert unbound.status_code == 200
    assert unbound.json()["data"]["sso_bound"] is False
    assert again.status_code == 409
    assert (await fetch_user(migrated_database, target.id)).external_subject is None
    rows = await audit_rows(migrated_database, user_id=admin.id, action="user.sso_unbound")
    assert [r.resource_id for r in rows] == [str(target.id)]
    assert rows[0].details["previous_subject"] == subject


@pytest.mark.integration
async def test_unknown_user_returns_404(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    admin = await create_account(migrated_database, None, SYSTEM_ADMIN)
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        response = await client.get(f"{USERS}/{uuid.uuid4()}", headers=headers)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


@pytest.mark.integration
async def test_project_owner_can_add_cross_department_member_despite_users_scope(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    """#7 加成員走自己的查詢（員工編號），不受 GET /users 的部門範圍限制。"""
    tree = await create_tree(migrated_database)
    owner = await create_account(migrated_database, tree.root, "project_owner")
    outsider = await create_account(migrated_database, tree.other, GENERAL_USER)
    async with make_auth_client() as client:
        headers = await token_for(client, owner)
        # 範圍內看不到別的部門的人
        assert (await client.get(f"{USERS}/{outsider.id}", headers=headers)).status_code == 403
        listing = await client.get(USERS, headers=headers, params={"q": outsider.employee_no})
        assert listing.json()["data"] == []

        created = await client.post(
            "/api/v1/projects",
            headers=headers,
            json={"name": f"跨部門專案{uuid.uuid4().hex[:6]}", "department_id": str(tree.root.id)},
        )
        assert created.status_code == 201, created.text
        project_id = created.json()["data"]["id"]
        added = await client.post(
            f"/api/v1/projects/{project_id}/members",
            headers=headers,
            json={"employee_no": outsider.employee_no},
        )
    assert added.status_code == 201, added.text
