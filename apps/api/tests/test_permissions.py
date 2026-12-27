"""權限 dependency：有權限 200、無權限 403、未登入 401；Auditor 對寫入端點 403。"""

from __future__ import annotations

from typing import Annotated

import httpx
import pytest
from fastapi import Depends, FastAPI
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine

from app.api.deps import CurrentUser, require_permissions
from app.core.permissions import (
    AUDITOR,
    DEPARTMENT_ADMIN,
    DEVELOPER,
    GENERAL_USER,
    IT_ADMIN,
    PERMISSIONS,
    PROJECT_OWNER,
    READ_PERMISSIONS,
    ROLES,
    ROLES_BY_CODE,
    SYSTEM_ADMIN,
)
from app.models import User
from tests.auth_helpers import access_token_of, bearer, login
from tests.conftest import ClientFactory, create_user

READ_PATH = "/_probe/users"
WRITE_PATH = "/_probe/users"
PROJECT_PATH = "/_probe/projects"


def _add_protected_routes(app: FastAPI) -> None:
    """測試用受保護端點：模擬之後的 users／projects API 宣告權限的方式。"""

    @app.get(READ_PATH, dependencies=[Depends(require_permissions("users.read"))])
    async def list_users() -> dict[str, str]:
        return {"result": "ok"}

    @app.post(WRITE_PATH)
    async def create_user_probe(
        current: Annotated[CurrentUser, Depends(require_permissions("users.manage"))],
    ) -> dict[str, str]:
        return {"actor": str(current.user.id)}

    @app.post(PROJECT_PATH, dependencies=[Depends(require_permissions("projects.create"))])
    async def create_project() -> dict[str, str]:
        return {"result": "created"}


async def _token_for(client: httpx.AsyncClient, database_url: str, *roles: str) -> str:
    user = await create_user(database_url, roles=roles)
    response = await login(client, user)
    assert response.status_code == 200
    return access_token_of(response)


@pytest.mark.integration
async def test_user_with_permission_gets_200(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    async with make_auth_client(configure=_add_protected_routes) as client:
        token = await _token_for(client, migrated_database, SYSTEM_ADMIN)
        read = await client.get(READ_PATH, headers=bearer(token))
        write = await client.post(WRITE_PATH, headers=bearer(token))

    assert read.status_code == 200
    assert write.status_code == 200


@pytest.mark.integration
async def test_user_without_permission_gets_403(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    async with make_auth_client(configure=_add_protected_routes) as client:
        token = await _token_for(client, migrated_database, GENERAL_USER)
        response = await client.get(READ_PATH, headers=bearer(token))

    assert response.status_code == 403
    body = response.json()
    assert body == {
        "success": False,
        "error": {"code": "FORBIDDEN", "message": body["error"]["message"], "details": []},
    }


@pytest.mark.integration
async def test_user_without_any_role_gets_403(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    async with make_auth_client(configure=_add_protected_routes) as client:
        token = await _token_for(client, migrated_database)
        response = await client.post(PROJECT_PATH, headers=bearer(token))

    assert response.status_code == 403


@pytest.mark.integration
async def test_unauthenticated_request_gets_401(make_auth_client: ClientFactory) -> None:
    async with make_auth_client(configure=_add_protected_routes) as client:
        missing = await client.get(READ_PATH)
        garbage = await client.get(READ_PATH, headers=bearer("not-a-jwt"))
        basic = await client.get(READ_PATH, headers={"Authorization": "Basic dXNlcjpwdw=="})

    for response in (missing, garbage, basic):
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "UNAUTHORIZED"


@pytest.mark.integration
async def test_auditor_can_read_but_every_write_is_forbidden(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    async with make_auth_client(configure=_add_protected_routes) as client:
        token = await _token_for(client, migrated_database, AUDITOR)
        read = await client.get(READ_PATH, headers=bearer(token))
        writes = [
            await client.post(WRITE_PATH, headers=bearer(token)),
            await client.post(PROJECT_PATH, headers=bearer(token)),
        ]

    assert read.status_code == 200
    assert [response.status_code for response in writes] == [403, 403]


@pytest.mark.integration
async def test_disabled_user_token_is_rejected(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database, roles=(SYSTEM_ADMIN,))
    async with make_auth_client(configure=_add_protected_routes) as client:
        token = access_token_of(await login(client, user))
        engine = create_async_engine(migrated_database)
        async with engine.begin() as conn:
            await conn.execute(update(User).where(User.id == user.id).values(status="disabled"))
        await engine.dispose()
        response = await client.get(READ_PATH, headers=bearer(token))

    assert response.status_code == 401


# ---- 權限定義（不需要服務）----


def test_require_permissions_rejects_unknown_codes() -> None:
    with pytest.raises(ValueError, match=r"users\.raed"):
        require_permissions("users.raed")
    with pytest.raises(ValueError):
        require_permissions()


def test_auditor_has_only_read_permissions() -> None:
    auditor = ROLES_BY_CODE[AUDITOR].permissions
    assert auditor == READ_PERMISSIONS
    assert all(code.endswith(".read") for code in auditor)


def test_role_mapping_matches_decisions() -> None:
    assert ROLES_BY_CODE[SYSTEM_ADMIN].permissions == frozenset(PERMISSIONS)
    it_admin = ROLES_BY_CODE[IT_ADMIN].permissions
    assert "users.manage" not in it_admin
    assert "roles.manage" not in it_admin
    assert {"settings.manage", "audit_logs.read", "system.health.read"} <= it_admin
    assert ROLES_BY_CODE[GENERAL_USER].permissions == {
        "projects.read",
        "projects.create",
        "conversations.read",
        "conversations.write",
        "automation.read",
        "knowledge.read",
    }
    # 自動化（#69）：七個角色都能讀，只有 System Admin、IT Admin 能管理（開 n8n 編輯器）
    for code in (DEPARTMENT_ADMIN, PROJECT_OWNER, DEVELOPER, GENERAL_USER, AUDITOR):
        assert "automation.read" in ROLES_BY_CODE[code].permissions
        assert "automation.manage" not in ROLES_BY_CODE[code].permissions
    assert "automation.manage" in it_admin
    # 知識庫（#70）：七個角色都能檢索；管理只有 System Admin、IT Admin、Department Admin（本部門）
    for role in ROLES:
        assert "knowledge.read" in role.permissions
    for code in (SYSTEM_ADMIN, IT_ADMIN, DEPARTMENT_ADMIN):
        assert "knowledge.manage" in ROLES_BY_CODE[code].permissions
    for code in (PROJECT_OWNER, DEVELOPER, GENERAL_USER, AUDITOR):
        assert "knowledge.manage" not in ROLES_BY_CODE[code].permissions
    for code in (DEPARTMENT_ADMIN, PROJECT_OWNER, DEVELOPER, GENERAL_USER):
        assert "settings.manage" not in ROLES_BY_CODE[code].permissions
        # 專案成員都能在對話發言；能進哪些專案由可見性過濾器決定（ADR-0010）
        assert {"conversations.read", "conversations.write"} <= ROLES_BY_CODE[code].permissions
    assert "conversations.read" in ROLES_BY_CODE[AUDITOR].permissions
    assert "conversations.write" not in ROLES_BY_CODE[AUDITOR].permissions
    assert len(ROLES) == 7


def test_application_permission_codes_follow_phase_3_and_4_decisions() -> None:
    # #44：applications.read／manage；#40：contracts.confirm、gitea.admin（code_services.read 併入
    # applications.read，所以不另外定義）
    assert {"applications.read", "applications.manage", "contracts.confirm", "gitea.admin"} <= (
        PERMISSIONS.keys()
    )
    assert "code_services.read" not in PERMISSIONS
    for code in (SYSTEM_ADMIN, IT_ADMIN):
        assert {"applications.read", "applications.manage", "gitea.admin"} <= ROLES_BY_CODE[
            code
        ].permissions
    assert "applications.read" in ROLES_BY_CODE[AUDITOR].permissions
    assert "applications.manage" not in ROLES_BY_CODE[AUDITOR].permissions
    assert "contracts.confirm" in ROLES_BY_CODE[PROJECT_OWNER].permissions
    # Project Owner 對自己專案的 Application 自動有管理權，不靠平台權限碼
    for code in (PROJECT_OWNER, DEPARTMENT_ADMIN, DEVELOPER, GENERAL_USER):
        permissions = ROLES_BY_CODE[code].permissions
        assert not {"applications.read", "applications.manage", "gitea.admin"} & permissions


def test_integrations_manage_belongs_to_system_admin_and_it_admin_only() -> None:
    # #61：外部連線管理（憑證只能寫入不能讀出）只有 IT Admin 與 System Admin
    assert "integrations.manage" in PERMISSIONS
    assert "integrations.manage" in ROLES_BY_CODE[IT_ADMIN].permissions
    assert "integrations.manage" in ROLES_BY_CODE[SYSTEM_ADMIN].permissions
    for code in (DEPARTMENT_ADMIN, PROJECT_OWNER, DEVELOPER, GENERAL_USER, AUDITOR):
        assert "integrations.manage" not in ROLES_BY_CODE[code].permissions


def test_releases_approve_admin_belongs_to_system_admin_and_it_admin_only() -> None:
    # P5-e2 #77：發布申請的 IT Admin 階段；其他發布動作沿用 Project 成員與 applications.*
    assert "releases.approve.admin" in PERMISSIONS
    assert "releases.approve.admin" in ROLES_BY_CODE[IT_ADMIN].permissions
    assert "releases.approve.admin" in ROLES_BY_CODE[SYSTEM_ADMIN].permissions
    for code in (DEPARTMENT_ADMIN, PROJECT_OWNER, DEVELOPER, GENERAL_USER, AUDITOR):
        assert "releases.approve.admin" not in ROLES_BY_CODE[code].permissions
    assert [code for code in PERMISSIONS if code.startswith("releases.")] == [
        "releases.approve.admin"
    ]


def test_security_manage_belongs_to_system_admin_and_it_admin_only() -> None:
    # P5-c #74：資安掃描門檻與例外；讀取不需要權限碼（應用可見性）
    assert "security.manage" in PERMISSIONS
    assert "security.manage" in ROLES_BY_CODE[IT_ADMIN].permissions
    assert "security.manage" in ROLES_BY_CODE[SYSTEM_ADMIN].permissions
    for code in (DEPARTMENT_ADMIN, PROJECT_OWNER, DEVELOPER, GENERAL_USER, AUDITOR):
        assert "security.manage" not in ROLES_BY_CODE[code].permissions
    assert not any(code.startswith("security.") and code.endswith(".read") for code in PERMISSIONS)
