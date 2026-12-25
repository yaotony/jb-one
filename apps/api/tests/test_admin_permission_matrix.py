"""七個內建角色 × users／departments／roles 每個端點：至少一個允許、一個 403。

「允許」的請求都是合法請求，預期 2xx；「拒絕」一律 403 與統一錯誤格式。
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx
import pytest

from app.core.permissions import (
    AUDITOR,
    DEPARTMENT_ADMIN,
    DEVELOPER,
    GENERAL_USER,
    IT_ADMIN,
    PROJECT_OWNER,
    ROLES,
    SYSTEM_ADMIN,
)
from tests.admin_helpers import (
    DepartmentFixture,
    bind_sso,
    create_account,
    create_custom_role,
    create_department,
    token_for,
)
from tests.conftest import ClientFactory
from tests.integration_helpers import create_connection_row

ALL_ROLES = tuple(role.code for role in ROLES)


@dataclass(frozen=True)
class Context:
    client: httpx.AsyncClient
    database_url: str
    department: DepartmentFixture
    headers: dict[str, str]


Call = Callable[[Context], Awaitable[httpx.Response]]


async def _target_user(ctx: Context) -> uuid.UUID:
    return (await create_account(ctx.database_url, ctx.department, GENERAL_USER)).id


async def list_users(ctx: Context) -> httpx.Response:
    return await ctx.client.get("/api/v1/users", headers=ctx.headers)


async def get_user(ctx: Context) -> httpx.Response:
    user_id = await _target_user(ctx)
    return await ctx.client.get(f"/api/v1/users/{user_id}", headers=ctx.headers)


async def create_user_call(ctx: Context) -> httpx.Response:
    suffix = uuid.uuid4().hex[:10]
    return await ctx.client.post(
        "/api/v1/users",
        headers=ctx.headers,
        json={
            "employee_no": f"M{suffix}",
            "username": f"matrix_{suffix}",
            "email": f"matrix.{suffix}@example.com",
            "department_id": str(ctx.department.id),
            "role_codes": [GENERAL_USER],
        },
    )


async def patch_user(ctx: Context) -> httpx.Response:
    user_id = await _target_user(ctx)
    return await ctx.client.patch(
        f"/api/v1/users/{user_id}",
        headers=ctx.headers,
        json={"username": f"renamed_{uuid.uuid4().hex[:10]}"},
    )


async def import_users(ctx: Context) -> httpx.Response:
    suffix = uuid.uuid4().hex[:10]
    csv_text = (
        "employee_no,username,email,department_code,roles\n"
        f"I{suffix},imp_{suffix},imp.{suffix}@example.com,{ctx.department.code},{GENERAL_USER}\n"
    )
    return await ctx.client.post(
        "/api/v1/users/import",
        headers={**ctx.headers, "Content-Type": "text/csv"},
        content=csv_text.encode(),
    )


async def unbind_sso(ctx: Context) -> httpx.Response:
    user_id = await _target_user(ctx)
    await bind_sso(ctx.database_url, user_id)
    return await ctx.client.post(f"/api/v1/users/{user_id}/unbind-sso", headers=ctx.headers)


async def list_departments(ctx: Context) -> httpx.Response:
    return await ctx.client.get("/api/v1/departments", headers=ctx.headers)


async def create_department_call(ctx: Context) -> httpx.Response:
    suffix = uuid.uuid4().hex[:10]
    return await ctx.client.post(
        "/api/v1/departments",
        headers=ctx.headers,
        json={"code": f"m-{suffix}", "name": f"矩陣 {suffix}", "parent_id": str(ctx.department.id)},
    )


async def patch_department(ctx: Context) -> httpx.Response:
    child = await create_department(ctx.database_url, parent_id=ctx.department.id, label="mp")
    return await ctx.client.patch(
        f"/api/v1/departments/{child.id}", headers=ctx.headers, json={"name": "改名"}
    )


async def list_roles(ctx: Context) -> httpx.Response:
    return await ctx.client.get("/api/v1/roles", headers=ctx.headers)


async def list_permissions(ctx: Context) -> httpx.Response:
    return await ctx.client.get("/api/v1/permissions", headers=ctx.headers)


async def create_role_call(ctx: Context) -> httpx.Response:
    suffix = uuid.uuid4().hex[:10]
    return await ctx.client.post(
        "/api/v1/roles",
        headers=ctx.headers,
        json={"code": f"matrix_{suffix}", "name": f"矩陣角色 {suffix}", "permission_codes": []},
    )


async def patch_role(ctx: Context) -> httpx.Response:
    role_id, _ = await create_custom_role(ctx.database_url)
    return await ctx.client.patch(
        f"/api/v1/roles/{role_id}",
        headers=ctx.headers,
        json={"name": f"改名 {uuid.uuid4().hex[:8]}"},
    )


async def delete_role(ctx: Context) -> httpx.Response:
    role_id, _ = await create_custom_role(ctx.database_url)
    return await ctx.client.delete(f"/api/v1/roles/{role_id}", headers=ctx.headers)


async def set_role_permissions(ctx: Context) -> httpx.Response:
    role_id, _ = await create_custom_role(ctx.database_url)
    return await ctx.client.post(
        f"/api/v1/roles/{role_id}/permissions",
        headers=ctx.headers,
        json={"permission_codes": ["projects.read"]},
    )


async def list_connections_call(ctx: Context) -> httpx.Response:
    return await ctx.client.get("/api/v1/integrations/connections", headers=ctx.headers)


async def get_connection_call(ctx: Context) -> httpx.Response:
    connection_id = await create_connection_row(ctx.database_url)
    return await ctx.client.get(
        f"/api/v1/integrations/connections/{connection_id}", headers=ctx.headers
    )


async def create_connection_call(ctx: Context) -> httpx.Response:
    return await ctx.client.post(
        "/api/v1/integrations/connections",
        headers=ctx.headers,
        json={
            "name": f"matrix-{uuid.uuid4().hex[:10]}",
            "type": "database",
            "config": {
                "kind": "mssql",
                "host": "mssql.example.com",
                "port": 1433,
                "database": "erp",
                "username": "reader",
            },
            "secret": "matrix-password-1234",
        },
    )


async def patch_connection_call(ctx: Context) -> httpx.Response:
    connection_id = await create_connection_row(ctx.database_url)
    return await ctx.client.patch(
        f"/api/v1/integrations/connections/{connection_id}",
        headers=ctx.headers,
        json={"status": "disabled"},
    )


async def delete_connection_call(ctx: Context) -> httpx.Response:
    connection_id = await create_connection_row(ctx.database_url)
    return await ctx.client.delete(
        f"/api/v1/integrations/connections/{connection_id}", headers=ctx.headers
    )


async def probe_connection_call(ctx: Context) -> httpx.Response:
    # MSSQL 的測試連線直接回「尚未支援」，不需要網路
    connection_id = await create_connection_row(ctx.database_url)
    return await ctx.client.post(
        f"/api/v1/integrations/connections/{connection_id}/test", headers=ctx.headers
    )


# 端點 → 允許的內建角色（依 app/core/permissions.py 的權限碼對應）
READ_USERS = {SYSTEM_ADMIN, IT_ADMIN, DEPARTMENT_ADMIN, PROJECT_OWNER, DEVELOPER, AUDITOR}
MANAGE_USERS = {SYSTEM_ADMIN, DEPARTMENT_ADMIN}
READ_DEPARTMENTS = {SYSTEM_ADMIN, IT_ADMIN, DEPARTMENT_ADMIN, PROJECT_OWNER, DEVELOPER, AUDITOR}
MANAGE_DEPARTMENTS = {SYSTEM_ADMIN, IT_ADMIN, DEPARTMENT_ADMIN}
READ_ROLES = {SYSTEM_ADMIN, IT_ADMIN, DEPARTMENT_ADMIN, AUDITOR}
MANAGE_ROLES = {SYSTEM_ADMIN}
MANAGE_INTEGRATIONS = {SYSTEM_ADMIN, IT_ADMIN}

ENDPOINTS: list[tuple[str, Call, set[str]]] = [
    ("GET /users", list_users, READ_USERS),
    ("GET /users/{id}", get_user, READ_USERS),
    ("POST /users", create_user_call, MANAGE_USERS),
    ("PATCH /users/{id}", patch_user, MANAGE_USERS),
    ("POST /users/import", import_users, MANAGE_USERS),
    ("POST /users/{id}/unbind-sso", unbind_sso, MANAGE_USERS),
    ("GET /departments", list_departments, READ_DEPARTMENTS),
    ("POST /departments", create_department_call, MANAGE_DEPARTMENTS),
    ("PATCH /departments/{id}", patch_department, MANAGE_DEPARTMENTS),
    ("GET /roles", list_roles, READ_ROLES),
    ("GET /permissions", list_permissions, READ_ROLES),
    ("POST /roles", create_role_call, MANAGE_ROLES),
    ("PATCH /roles/{id}", patch_role, MANAGE_ROLES),
    ("DELETE /roles/{id}", delete_role, MANAGE_ROLES),
    ("POST /roles/{id}/permissions", set_role_permissions, MANAGE_ROLES),
    ("GET /integrations/connections", list_connections_call, MANAGE_INTEGRATIONS),
    ("GET /integrations/connections/{id}", get_connection_call, MANAGE_INTEGRATIONS),
    ("POST /integrations/connections", create_connection_call, MANAGE_INTEGRATIONS),
    ("PATCH /integrations/connections/{id}", patch_connection_call, MANAGE_INTEGRATIONS),
    ("DELETE /integrations/connections/{id}", delete_connection_call, MANAGE_INTEGRATIONS),
    ("POST /integrations/connections/{id}/test", probe_connection_call, MANAGE_INTEGRATIONS),
]


@pytest.mark.integration
@pytest.mark.parametrize("role", ALL_ROLES)
async def test_permission_matrix_for_builtin_role(
    role: str, make_auth_client: ClientFactory, migrated_database: str
) -> None:
    root = await create_department(migrated_database, label="matrix")
    account = await create_account(migrated_database, root, role)
    async with make_auth_client() as client:
        headers = await token_for(client, account)
        ctx = Context(client, migrated_database, root, headers)
        failures: list[str] = []
        for name, call, allowed in ENDPOINTS:
            response = await call(ctx)
            if role in allowed:
                if not 200 <= response.status_code < 300:
                    failures.append(
                        f"{role} {name}：預期 2xx，實際 {response.status_code} {response.text}"
                    )
            elif response.status_code != 403 or response.json()["error"]["code"] != "FORBIDDEN":
                failures.append(f"{role} {name}：預期 403 FORBIDDEN，實際 {response.status_code}")
    assert not failures, "\n".join(failures)


@pytest.mark.integration
async def test_every_endpoint_has_an_allowed_and_a_forbidden_role() -> None:
    for name, _, allowed in ENDPOINTS:
        assert allowed, f"{name} 沒有任何允許的角色"
        assert set(ALL_ROLES) - allowed, f"{name} 沒有任何會被拒絕的角色"
    assert {role.code for role in ROLES} == set(ALL_ROLES)
    assert GENERAL_USER in set(ALL_ROLES) - READ_USERS


@pytest.mark.integration
async def test_unauthenticated_requests_get_401(make_auth_client: ClientFactory) -> None:
    async with make_auth_client() as client:
        for method, path in (
            ("GET", "/api/v1/users"),
            ("POST", "/api/v1/users"),
            ("GET", "/api/v1/departments"),
            ("GET", "/api/v1/roles"),
            ("GET", "/api/v1/permissions"),
            ("GET", "/api/v1/integrations/connections"),
        ):
            response = await client.request(method, path)
            assert response.status_code == 401, (method, path)
            assert response.json()["error"]["code"] == "UNAUTHORIZED"
