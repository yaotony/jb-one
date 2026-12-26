"""內部介面的驗證（#82）：用 `httpx.ASGITransport` 打連不到資料庫的 runtime app。

這些測試都不會碰到資料庫或 Redis：驗證失敗在動資料庫之前就回 401／422。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest

from jb_one_runtime.main import create_app
from jb_one_runtime.settings import RuntimeSettings

JWT_SECRET = "j" * 40
INTERNAL = "internal-secret-0123456789-abcdefghij"
UNREACHABLE_DB = "postgresql+asyncpg://nobody:unused@127.0.0.1:1/unreachable"

DEPLOY = {
    "application_id": str(uuid.uuid4()),
    "app_version_id": str(uuid.uuid4()),
}


def build_settings(**overrides: object) -> RuntimeSettings:
    values: dict[str, object] = {
        "runtime_database_url": UNREACHABLE_DB,
        "runtime_admin_database_url": UNREACHABLE_DB,
        "redis_url": "redis://127.0.0.1:1/0",
        "app_env": "test",
        "jwt_secret": JWT_SECRET,
        "runtime_internal_secret": INTERNAL,
        "health_check_timeout_seconds": 1.0,
    }
    values.update(overrides)
    return RuntimeSettings.model_validate(values)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(build_settings())
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as http:
        yield http
    await app.state.runtime_engine.dispose()
    await app.state.admin_engine.dispose()
    await app.state.redis.aclose()


def user_jwt() -> str:
    now = datetime.now(UTC)
    claims = {
        "sub": str(uuid.uuid4()),
        "type": "access",
        "iss": "jb-one",
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }
    return jwt.encode(claims, JWT_SECRET, algorithm="HS256")


INTERNAL_REQUESTS = [
    ("POST", "/runtime/internal/deployments", DEPLOY),
    ("POST", f"/runtime/internal/apps/{'demo'}/test-data/reset", None),
    ("GET", "/runtime/internal/users/00000000-0000-0000-0000-000000000001/inbox", None),
]


@pytest.mark.parametrize(("method", "path", "body"), INTERNAL_REQUESTS)
async def test_internal_endpoints_reject_missing_wrong_and_user_credentials(
    client: httpx.AsyncClient, method: str, path: str, body: dict[str, str] | None
) -> None:
    attempts: dict[str, dict[str, str]] = {
        "no header": {},
        "wrong secret": {"Authorization": "Bearer " + "x" * len(INTERNAL)},
        "empty bearer": {"Authorization": "Bearer "},
        "wrong scheme": {"Authorization": f"Basic {INTERNAL}"},
        "user jwt": {"Authorization": f"Bearer {user_jwt()}"},
    }
    for label, headers in attempts.items():
        response = await client.request(method, path, headers=headers, json=body)
        assert response.status_code == 401, label
        error = response.json()["error"]
        assert error["code"] == "UNAUTHORIZED", label
        assert response.headers["www-authenticate"] == "Bearer"
        assert INTERNAL not in response.text


async def test_internal_endpoints_are_closed_when_no_secret_is_configured() -> None:
    app = create_app(build_settings(runtime_internal_secret=None))
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as http:
            for token in ("", "anything", INTERNAL):
                headers = {"Authorization": f"Bearer {token}"} if token else {}
                response = await http.post(
                    "/runtime/internal/deployments", headers=headers, json=DEPLOY
                )
                assert response.status_code == 401
    finally:
        await app.state.runtime_engine.dispose()
        await app.state.admin_engine.dispose()
        await app.state.redis.aclose()


async def test_valid_secret_passes_auth_and_reaches_validation(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/runtime/internal/deployments",
        headers={"Authorization": f"Bearer {INTERNAL}"},
        json={"application_id": "not-a-uuid"},
    )

    # 通過驗證才會做請求驗證（沒有碰資料庫）
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_manifest_rejects_other_environments_with_422(client: httpx.AsyncClient) -> None:
    for env in ("prod", "production", ""):
        response = await client.get(
            "/runtime/apps/demo/manifest",
            params={"env": env},
            headers={"Authorization": f"Bearer {user_jwt()}"},
        )
        assert response.status_code == 422, env
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_manifest_requires_a_valid_user_token(client: httpx.AsyncClient) -> None:
    missing = await client.get("/runtime/apps/demo/manifest")
    assert missing.status_code == 401
    assert missing.json()["error"]["message"] == "請先登入"
    assert missing.headers["www-authenticate"] == "Bearer"

    bad = await client.get(
        "/runtime/apps/demo/manifest", headers={"Authorization": "Bearer not-a-token"}
    )
    assert bad.status_code == 401
    assert bad.json()["error"]["message"] == "登入已失效，請重新登入"

    # 內部密鑰不是使用者 token
    internal = await client.get(
        "/runtime/apps/demo/manifest", headers={"Authorization": f"Bearer {INTERNAL}"}
    )
    assert internal.status_code == 401


async def test_live_is_ok_and_ready_lists_every_failed_dependency(
    client: httpx.AsyncClient,
) -> None:
    live = await client.get("/runtime/health/live")
    assert live.status_code == 200
    assert live.json() == {"success": True, "data": {"status": "ok"}, "meta": {}}
    assert "X-Request-ID" in live.headers

    ready = await client.get("/runtime/health/ready")
    assert ready.status_code == 503
    error = ready.json()["error"]
    assert error["code"] == "SERVICE_UNAVAILABLE"
    assert {check["name"]: check["status"] for check in error["details"]} == {
        "database": "error",
        "database_admin": "error",
        "redis": "error",
    }
    assert "127.0.0.1" not in ready.text and "unused" not in ready.text


async def test_docs_are_disabled_in_production_only() -> None:
    for env, expected in (("test", 200), ("production", 404)):
        app = create_app(build_settings(app_env=env))
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as http:
                assert (await http.get("/openapi.json")).status_code == expected
        finally:
            await app.state.runtime_engine.dispose()
            await app.state.admin_engine.dispose()
            await app.state.redis.aclose()


async def test_cors_allows_the_frontend_origin_without_credentials(
    client: httpx.AsyncClient,
) -> None:
    response = await client.options(
        "/runtime/apps/demo/manifest",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert "access-control-allow-credentials" not in response.headers
