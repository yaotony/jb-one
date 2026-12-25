"""n8n 編輯器反向代理（#69）：只放行 automation.manage、一次性 ticket → session cookie、轉發規則。

n8n 是測試內的 ASGI 假伺服器（回顯收到的請求）；連真的 PostgreSQL／Redis（登入、ticket）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.permissions import (
    AUDITOR,
    DEPARTMENT_ADMIN,
    DEVELOPER,
    GENERAL_USER,
    IT_ADMIN,
    PROJECT_OWNER,
    ROLES,
    ROLES_BY_CODE,
    SYSTEM_ADMIN,
)
from app.models import AuditLog, Role, UserRole
from app.services.n8n_proxy import PROXY_PREFIX, SESSION_COOKIE
from tests.conftest import ClientFactory
from tests.project_helpers import Actor, create_department, create_user_in, sign_in

pytestmark = pytest.mark.integration

SESSION_URL = "/api/v1/automation/editor-session"
ALL_ROLES = tuple(role.code for role in ROLES)
MANAGE_AUTOMATION = {SYSTEM_ADMIN, IT_ADMIN}
Call = Callable[[Actor], Any]


@dataclass
class FakeN8nEditor:
    seen: list[dict[str, Any]] = field(default_factory=list)
    down: bool = False

    def app(self) -> FastAPI:
        app = FastAPI()

        @app.get("/signin-redirect")
        async def redirect() -> RedirectResponse:
            return RedirectResponse("/signin", status_code=302)

        @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
        async def echo(request: Request, path: str) -> JSONResponse:
            record = {
                "method": request.method,
                "path": "/" + path,
                "query": dict(request.query_params),
                "headers": {k.lower(): v for k, v in request.headers.items()},
                "cookies": dict(request.cookies),
                "body": (await request.body()).decode(),
            }
            self.seen.append(record)
            response = JSONResponse({"n8n": True, "path": "/" + path})
            response.set_cookie("n8n-auth", "n8n-session", path="/", httponly=True)
            return response

        return app

    def client(self) -> httpx.AsyncClient:
        asgi = httpx.ASGITransport(app=self.app())
        fake = self

        class _Transport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                if fake.down:
                    raise httpx.ConnectError("connection refused", request=request)
                return await asgi.handle_async_request(request)

        return httpx.AsyncClient(transport=_Transport(), base_url="http://n8n:5678")


@dataclass
class World:
    database_url: str
    client: httpx.AsyncClient
    n8n: FakeN8nEditor
    actors: dict[str, Actor]


@pytest.fixture
async def world(migrated_database: str, make_auth_client: ClientFactory) -> AsyncIterator[World]:
    fake = FakeN8nEditor()

    def configure(app: FastAPI) -> None:
        app.state.n8n_client = fake.client()

    dept = await create_department(migrated_database)
    async with make_auth_client(configure=configure) as client:
        actors = {
            role: await sign_in(client, await create_user_in(migrated_database, dept, role))
            for role in ALL_ROLES
        }
        yield World(migrated_database, client, fake, actors)


def test_role_mapping_for_automation_permissions() -> None:
    for role in ALL_ROLES:
        permissions = ROLES_BY_CODE[role].permissions
        assert "automation.read" in permissions, role
        assert ("automation.manage" in permissions) == (role in MANAGE_AUTOMATION), role
    assert {DEPARTMENT_ADMIN, PROJECT_OWNER, DEVELOPER, GENERAL_USER, AUDITOR} == (
        set(ALL_ROLES) - MANAGE_AUTOMATION
    )


async def test_permission_matrix(world: World) -> None:
    calls: list[tuple[str, Call]] = [
        ("POST /automation/editor-session", lambda a: a.post(SESSION_URL, {})),
        ("GET /automation/n8n/rest/settings", lambda a: a.get(f"{PROXY_PREFIX}/rest/settings")),
        (
            "POST /automation/n8n/rest/workflows",
            lambda a: a.post(f"{PROXY_PREFIX}/rest/workflows", {"name": "x"}),
        ),
    ]
    failures: list[str] = []
    for role, actor in world.actors.items():
        for name, call in calls:
            response = await call(actor)
            if role in MANAGE_AUTOMATION:
                if response.status_code != 200:
                    failures.append(f"{role} {name}：預期 200，實際 {response.status_code}")
            elif response.status_code != 403 or response.json()["error"]["code"] != "FORBIDDEN":
                failures.append(f"{role} {name}：預期 403，實際 {response.status_code}")
    assert not failures, "\n".join(failures)
    # 只有放行的請求到得了 n8n
    assert len(world.n8n.seen) == 2 * 2


async def test_unauthenticated_gets_401_and_never_reaches_n8n(world: World) -> None:
    for method, path in (
        ("POST", SESSION_URL),
        ("GET", f"{PROXY_PREFIX}/"),
        ("GET", f"{PROXY_PREFIX}/rest/settings"),
        ("POST", f"{PROXY_PREFIX}/rest/login"),
    ):
        world.client.cookies.clear()
        response = await world.client.request(method, path)
        assert response.status_code == 401, (method, path)
        assert response.json()["error"]["code"] == "UNAUTHORIZED"
    bogus = await world.client.get(
        f"{PROXY_PREFIX}/", headers={"Cookie": f"{SESSION_COOKIE}=not-a-token"}
    )
    assert bogus.status_code == 401
    assert world.n8n.seen == []


async def test_ticket_sets_session_cookie_then_proxies(world: World) -> None:
    admin = world.actors[IT_ADMIN]
    issued = await admin.post(SESSION_URL, {})
    assert issued.status_code == 200, issued.text
    data = issued.json()["data"]
    assert data["expires_in"] == 60
    assert data["url"].startswith(f"{PROXY_PREFIX}/?jb_ticket=")

    world.client.cookies.clear()
    opened = await world.client.get(data["url"] + "&tab=1")
    assert opened.status_code == 303
    assert opened.headers["location"] == f"{PROXY_PREFIX}/?tab=1"
    set_cookie = opened.headers["set-cookie"]
    assert set_cookie.startswith(f"{SESSION_COOKIE}=")
    assert f"Path={PROXY_PREFIX}" in set_cookie
    assert "HttpOnly" in set_cookie and "SameSite=strict" in set_cookie
    assert world.n8n.seen == []

    # ticket 只能用一次
    reused = await world.client.get(data["url"])
    assert reused.status_code == 401

    # 之後靠 cookie（沒有 Authorization header）
    page = await world.client.get(f"{PROXY_PREFIX}/rest/settings?x=1")
    assert page.status_code == 200, page.text
    assert page.json() == {"n8n": True, "path": "/rest/settings"}
    [seen] = world.n8n.seen
    assert seen["path"] == "/rest/settings" and seen["query"] == {"x": "1"}
    # 平台的 session cookie、refresh cookie 與 Authorization 不會轉給 n8n
    assert SESSION_COOKIE not in seen["cookies"]
    assert "jb_one_refresh" not in seen["cookies"]
    assert "authorization" not in seen["headers"]
    assert seen["headers"]["x-forwarded-proto"] == "http"
    # n8n 的 cookie 改成只送到代理路徑
    assert f"Path={PROXY_PREFIX}/" in page.headers["set-cookie"]

    # n8n 自己的 cookie 會轉過去
    await world.client.get(f"{PROXY_PREFIX}/rest/me")
    assert world.n8n.seen[-1]["cookies"].get("n8n-auth") == "n8n-session"

    # n8n 的相對 Location 指回代理路徑
    moved = await world.client.get(f"{PROXY_PREFIX}/signin-redirect")
    assert moved.status_code == 302
    assert moved.headers["location"] == f"{PROXY_PREFIX}/signin"

    # 開啟編輯器寫稽核
    engine = create_async_engine(world.database_url)
    try:
        async with engine.connect() as conn:
            actions = (
                (await conn.execute(select(AuditLog.action).where(AuditLog.user_id == admin.id)))
                .scalars()
                .all()
            )
    finally:
        await engine.dispose()
    assert "automation.editor.open" in actions


async def test_cookie_rechecks_permission_every_request(world: World) -> None:
    admin = world.actors[IT_ADMIN]
    url = (await admin.post(SESSION_URL, {})).json()["data"]["url"]
    world.client.cookies.clear()
    assert (await world.client.get(url)).status_code == 303
    assert (await world.client.get(f"{PROXY_PREFIX}/")).status_code == 200

    engine = create_async_engine(world.database_url)
    try:
        async with engine.begin() as conn:
            role_id = await conn.scalar(select(Role.id).where(Role.code == IT_ADMIN))
            await conn.execute(
                delete(UserRole).where(UserRole.user_id == admin.id, UserRole.role_id == role_id)
            )
    finally:
        await engine.dispose()
    denied = await world.client.get(f"{PROXY_PREFIX}/")
    assert denied.status_code == 403


async def test_n8n_unreachable_returns_503(world: World) -> None:
    world.n8n.down = True
    response = await world.actors[SYSTEM_ADMIN].get(f"{PROXY_PREFIX}/rest/settings")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


async def test_root_without_slash_redirects(world: World) -> None:
    response = await world.actors[GENERAL_USER].get(PROXY_PREFIX)
    assert response.status_code == 307
    assert response.headers["location"] == f"{PROXY_PREFIX}/"
