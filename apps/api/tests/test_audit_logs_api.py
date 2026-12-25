"""`/api/v1/audit-logs`：篩選、分頁、權限、部門範圍、敏感值遮蔽，以及各類操作都有稽核紀錄。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.permissions import (
    AUDITOR,
    DEPARTMENT_ADMIN,
    DEVELOPER,
    GENERAL_USER,
    IT_ADMIN,
    PROJECT_OWNER,
    SYSTEM_ADMIN,
)
from app.models import AuditLog
from app.services.audit import sanitize_details
from tests.admin_helpers import create_account, create_tree, token_for
from tests.auth_helpers import bearer, login
from tests.conftest import TEST_PASSWORD, ClientFactory, create_user
from tests.sso_helpers import FakeProvider, install, new_oid, sso_login, sso_overrides

AUDIT = "/api/v1/audit-logs"
ACTIONS = f"{AUDIT}/actions"

pytestmark = pytest.mark.integration


async def _insert_rows(database_url: str, rows: list[dict[str, Any]]) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(insert(AuditLog), rows)
    finally:
        await engine.dispose()


def _row(action: str, **fields: Any) -> dict[str, Any]:
    """executemany 需要每列欄位一致，所以未指定的欄位明確補預設值。"""
    row: dict[str, Any] = {
        "action": action,
        "resource_type": "thing",
        "resource_id": None,
        "user_id": None,
        "ip": None,
        "request_id": None,
        "details": {},
        "created_at": datetime.now(UTC),
    }
    row.update(fields)
    return row


# ---- 權限 ----


@pytest.mark.parametrize("role", [SYSTEM_ADMIN, IT_ADMIN, AUDITOR, DEPARTMENT_ADMIN])
async def test_roles_with_audit_read_can_query(
    make_auth_client: ClientFactory, migrated_database: str, role: str
) -> None:
    account = await create_account(migrated_database, None, role)
    async with make_auth_client() as client:
        headers = await token_for(client, account)
        response = await client.get(AUDIT, headers=headers)
        assert response.status_code == 200, response.text
        assert set(response.json()["meta"]) == {"page", "page_size", "total"}
        assert (await client.get(ACTIONS, headers=headers)).status_code == 200


@pytest.mark.parametrize("role", [PROJECT_OWNER, DEVELOPER, GENERAL_USER])
async def test_other_roles_are_forbidden(
    make_auth_client: ClientFactory, migrated_database: str, role: str
) -> None:
    account = await create_account(migrated_database, None, role)
    async with make_auth_client() as client:
        headers = await token_for(client, account)
        for path in (AUDIT, ACTIONS):
            response = await client.get(path, headers=headers)
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "FORBIDDEN"


async def test_requires_login(make_auth_client: ClientFactory) -> None:
    async with make_auth_client() as client:
        assert (await client.get(AUDIT)).status_code == 401
        assert (await client.get(ACTIONS)).status_code == 401


# ---- 篩選、排序、分頁 ----


async def test_filters_sorting_and_pagination(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    admin = await create_account(migrated_database, None, SYSTEM_ADMIN)
    actor = await create_user(migrated_database)
    tag = uuid.uuid4().hex[:10]
    base = datetime(2031, 1, 1, tzinfo=UTC)
    rid = f"rid-{tag}"
    await _insert_rows(
        migrated_database,
        [
            _row(
                f"t{tag}.alpha",
                created_at=base + timedelta(minutes=i),
                resource_type="widget",
                resource_id=str(i),
                user_id=actor.id,
                ip="10.1.2.3",
                request_id=rid if i == 0 else f"other-{tag}-{i}",
                details={"i": i},
            )
            for i in range(5)
        ]
        + [
            _row(f"t{tag}.beta", created_at=base + timedelta(hours=1), resource_type="gadget"),
            _row(f"t{tag}_x", created_at=base + timedelta(hours=2)),  # 底線不應被當萬用字元
        ],
    )
    async with make_auth_client() as client:
        headers = await token_for(client, admin)

        async def query(**params: Any) -> dict[str, Any]:
            response = await client.get(AUDIT, headers=headers, params=params)
            assert response.status_code == 200, response.text
            body: dict[str, Any] = response.json()
            return body

        # action 前綴：預設 created_at 由新到舊
        body = await query(action=f"t{tag}.")
        assert body["meta"]["total"] == 6
        assert body["data"][0]["action"] == f"t{tag}.beta"
        times = [item["created_at"] for item in body["data"]]
        assert times == sorted(times, reverse=True)

        # 底線被跳脫，不會比對到 t{tag}_x 以外的東西；t{tag}_ 只命中 _x
        assert (await query(action=f"t{tag}_"))["meta"]["total"] == 1

        # 每筆欄位
        alpha = (await query(action=f"t{tag}.alpha", sort="created_at"))["data"]
        assert [item["resource_id"] for item in alpha] == ["0", "1", "2", "3", "4"]
        first = alpha[0]
        assert set(first) == {
            "id",
            "created_at",
            "user",
            "action",
            "resource_type",
            "resource_id",
            "ip",
            "request_id",
            "details",
        }
        assert first["user"] == {
            "id": str(actor.id),
            "username": actor.username,
            "employee_no": actor.employee_no,
        }
        assert first["ip"] == "10.1.2.3"
        assert first["details"] == {"i": 0}

        # 分頁
        page1 = await query(action=f"t{tag}.alpha", page=1, page_size=2, sort="created_at")
        page3 = await query(action=f"t{tag}.alpha", page=3, page_size=2, sort="created_at")
        assert page1["meta"] == {"page": 1, "page_size": 2, "total": 5}
        assert [i["resource_id"] for i in page1["data"]] == ["0", "1"]
        assert [i["resource_id"] for i in page3["data"]] == ["4"]

        # 其他篩選
        assert (await query(action=f"t{tag}.", resource_type="gadget"))["meta"]["total"] == 1
        by_request = await query(request_id=rid)
        assert [i["action"] for i in by_request["data"]] == [f"t{tag}.alpha"]
        by_user = await query(user_id=str(actor.id))
        assert by_user["meta"]["total"] == 5
        window = await query(
            action=f"t{tag}.",
            **{"from": "2031-01-01T00:02:00Z", "to": "2031-01-01T00:03:00+00:00"},
        )
        assert sorted(i["resource_id"] for i in window["data"]) == ["2", "3"]
        # 沒帶時區的時間視為 UTC
        naive = await query(action=f"t{tag}.", **{"from": "2031-01-01T01:00:00"})
        assert [i["action"] for i in naive["data"]] == [f"t{tag}.beta"]

        # 驗證錯誤
        for params in (
            {"page_size": 201},
            {"page_size": 0},
            {"page": 0},
            {"sort": "details"},
            {"from": "not-a-date"},
            {"user_id": "nope"},
            {"from": "2031-02-01T00:00:00Z", "to": "2031-01-01T00:00:00Z"},
        ):
            response = await client.get(AUDIT, headers=headers, params=params)
            assert response.status_code == 422, params
        assert (await query(page_size=200))["meta"]["page_size"] == 200

        actions = (await client.get(ACTIONS, headers=headers)).json()["data"]
        assert actions == sorted(actions)
        assert {f"t{tag}.alpha", f"t{tag}.beta", f"t{tag}_x"} <= set(actions)


# ---- 部門範圍 ----


async def test_department_admin_only_sees_own_department_tree(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    tree = await create_tree(migrated_database)
    dept_admin = await create_account(migrated_database, tree.root, DEPARTMENT_ADMIN)
    inside = await create_account(migrated_database, tree.grandchild, GENERAL_USER)
    outside = await create_account(migrated_database, tree.other, GENERAL_USER)
    system_admin = await create_account(migrated_database, tree.other, SYSTEM_ADMIN)
    tag = uuid.uuid4().hex[:10]
    await _insert_rows(
        migrated_database,
        [
            _row(f"s{tag}.inside", user_id=inside.id),
            _row(f"s{tag}.outside", user_id=outside.id),
            _row(f"s{tag}.system", user_id=None),
        ],
    )
    async with make_auth_client() as client:
        scoped = await token_for(client, dept_admin)
        full = await token_for(client, system_admin)

        mine = await client.get(AUDIT, headers=scoped, params={"action": f"s{tag}."})
        assert [i["action"] for i in mine.json()["data"]] == [f"s{tag}.inside"]
        assert mine.json()["meta"]["total"] == 1

        everything = await client.get(AUDIT, headers=full, params={"action": f"s{tag}."})
        assert everything.json()["meta"]["total"] == 3

        # 指定範圍外的使用者：空結果，不洩漏存在與否
        denied = await client.get(AUDIT, headers=scoped, params={"user_id": str(outside.id)})
        assert denied.status_code == 200
        assert denied.json()["data"] == []

        scoped_actions = (await client.get(ACTIONS, headers=scoped)).json()["data"]
        assert f"s{tag}.inside" in scoped_actions
        assert f"s{tag}.outside" not in scoped_actions
        assert f"s{tag}.system" not in scoped_actions
        full_actions = (await client.get(ACTIONS, headers=full)).json()["data"]
        assert {f"s{tag}.outside", f"s{tag}.system"} <= set(full_actions)


# ---- 敏感值 ----


def test_sanitize_details_redacts_sensitive_keys_recursively() -> None:
    cleaned = sanitize_details(
        {
            "password": "p1",
            "New_Password": "p2",
            "nested": {"access_token": "t1", "items": [{"refresh_token": "t2", "ok": 1}]},
            "cookie": "c",
            "ok": "keep",
        }
    )
    assert cleaned["password"] == cleaned["New_Password"] == "[已移除]"
    assert cleaned["cookie"] == "[已移除]"
    assert cleaned["nested"]["access_token"] == "[已移除]"
    assert cleaned["nested"]["items"] == [{"refresh_token": "[已移除]", "ok": 1}]
    assert cleaned["ok"] == "keep"


async def test_response_masks_sensitive_detail_keys(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    admin = await create_account(migrated_database, None, AUDITOR)
    tag = uuid.uuid4().hex[:10]
    # 繞過 recorder 直接寫入，模擬舊資料或漏網的欄位；查詢端仍要遮蔽。
    await _insert_rows(
        migrated_database,
        [
            _row(
                f"m{tag}.leak",
                details={
                    "password": "hunter2-secret",
                    "refresh_token": "rt-secret",
                    "nested": {"Authorization": "Bearer abc", "cookie_value": "ck-secret"},
                    "safe": "visible",
                },
            )
        ],
    )
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        response = await client.get(AUDIT, headers=headers, params={"action": f"m{tag}."})
    text = response.text
    for secret in ("hunter2-secret", "rt-secret", "Bearer abc", "ck-secret"):
        assert secret not in text
    details = response.json()["data"][0]["details"]
    assert details["password"] == "[已移除]"
    assert details["refresh_token"] == "[已移除]"
    assert details["nested"]["Authorization"] == "[已移除]"
    assert details["safe"] == "visible"


# ---- 每一類操作都有稽核紀錄 ----


async def test_every_operation_category_leaves_an_audit_row(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    """依序做登入、SSO、使用者、部門、角色、Project、成員、封存，
    再用各回應的 X-Request-ID 回頭查稽核表。"""
    admin = await create_account(migrated_database, None, SYSTEM_ADMIN)
    sso_user = await create_user(migrated_database, password=None)
    member = await create_user(migrated_database, roles=(GENERAL_USER,))
    provider = FakeProvider()
    expected: list[tuple[httpx.Response, str]] = []
    suffix = uuid.uuid4().hex[:8]

    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        # 登入失敗、成功
        failed = await login(client, admin, password="wrong-password-123")
        assert failed.status_code == 401
        expected.append((failed, "auth.login.failed"))
        ok = await login(client, admin)
        assert ok.status_code == 200
        expected.append((ok, "auth.login.succeeded"))
        headers = bearer(ok.json()["data"]["access_token"])

        # SSO 首次綁定與登入
        sso = await sso_login(client, provider, oid=new_oid(), email=sso_user.email)
        assert sso.status_code == 302
        expected += [(sso, "auth.sso.bind"), (sso, "auth.sso.login")]

        async def do(method: str, path: str, action: str, **kwargs: Any) -> httpx.Response:
            response = await client.request(method, path, headers=headers, **kwargs)
            assert response.status_code in (200, 201), response.text
            expected.append((response, action))
            return response

        created = await do(
            "POST",
            "/api/v1/users",
            "user.created",
            json={
                "employee_no": f"A{suffix}",
                "username": f"audit_{suffix}",
                "email": f"audit.{suffix}@example.com",
                "department_id": str(
                    (await client.get("/api/v1/auth/me", headers=headers)).json()["data"][
                        "department"
                    ]["id"]
                ),
                "role_codes": [GENERAL_USER],
                "password": TEST_PASSWORD,
            },
        )
        await do(
            "PATCH",
            f"/api/v1/users/{created.json()['data']['id']}",
            "user.roles_changed",
            json={"role_codes": [DEVELOPER]},
        )
        await do(
            "POST",
            "/api/v1/departments",
            "department.created",
            json={"code": f"aud-{suffix}", "name": f"稽核部門 {suffix}"},
        )
        await do(
            "POST",
            "/api/v1/roles",
            "role.created",
            json={"code": f"aud_{suffix}", "name": f"稽核角色 {suffix}", "permission_codes": []},
        )
        project = await do("POST", "/api/v1/projects", "project.create", json={"name": "稽核專案"})
        project_id = project.json()["data"]["id"]
        await do(
            "POST",
            f"/api/v1/projects/{project_id}/members",
            "project.member.add",
            json={"user_id": str(member.id), "role": "member"},
        )
        await do("DELETE", f"/api/v1/projects/{project_id}", "project.archive")

        # 回頭查稽核表
        collected: list[httpx.Response] = []
        for response, action in expected:
            request_id = response.headers["X-Request-ID"]
            found = await client.get(AUDIT, headers=headers, params={"request_id": request_id})
            collected.append(found)
            assert found.status_code == 200, found.text
            actions = [item["action"] for item in found.json()["data"]]
            assert action in actions, f"{action} 沒有稽核紀錄（{request_id}：{actions}）"

        # 密碼錯誤的登入失敗，操作者是被嘗試登入的帳號
        assert collected[0].json()["data"][0]["user"]["id"] == str(admin.id)

        # 查詢結果不含密碼或 refresh token 值
        refresh_cookie = ok.cookies.get("jb_one_refresh")
        assert refresh_cookie
        for found in collected:
            assert TEST_PASSWORD not in found.text
            assert "wrong-password-123" not in found.text
            assert refresh_cookie not in found.text
            assert headers["Authorization"].split()[1] not in found.text
