"""統一錯誤格式：未知路徑、驗證錯誤、未預期例外。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from pydantic import BaseModel, Field

from app.core.config import ConfigurationError
from app.main import create_app
from tests.conftest import ClientFactory


class _EchoPayload(BaseModel):
    name: str = Field(min_length=1)
    count: int


def _add_probe_routes(app: FastAPI) -> None:
    """測試用路由：模擬一般業務 API 的驗證與例外情境。"""

    @app.post("/_probe/echo")
    async def echo(payload: _EchoPayload) -> dict[str, object]:
        return {"name": payload.name, "count": payload.count}

    @app.get("/_probe/boom")
    async def boom() -> None:
        raise RuntimeError("secret-internal-detail")


async def test_unknown_path_returns_not_found_envelope(make_client: ClientFactory) -> None:
    async with make_client() as client:
        response = await client.get("/no/such/path")

    assert response.status_code == 404
    body = response.json()
    assert body["success"] is False
    assert body["error"]["code"] == "NOT_FOUND"
    assert isinstance(body["error"]["message"], str)
    assert body["error"]["details"] == []


async def test_wrong_method_returns_method_not_allowed_envelope(
    make_client: ClientFactory,
) -> None:
    async with make_client() as client:
        response = await client.post("/health/live")

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


async def test_validation_error_returns_validation_error_envelope(
    make_client: ClientFactory,
) -> None:
    async with make_client(configure=_add_probe_routes) as client:
        response = await client.post(
            "/_probe/echo", json={"name": "", "count": "not-a-number", "token": "s3cr3t"}
        )

    assert response.status_code == 422
    body = response.json()
    assert body["success"] is False
    assert body["error"]["code"] == "VALIDATION_ERROR"
    fields = {tuple(item["loc"]) for item in body["error"]["details"]}
    assert ("body", "name") in fields
    assert ("body", "count") in fields
    # 不把使用者送來的值反射回去
    assert "not-a-number" not in response.text
    assert "s3cr3t" not in response.text


async def test_unhandled_exception_returns_internal_error_without_stack_trace(
    make_client: ClientFactory,
) -> None:
    async with make_client(configure=_add_probe_routes) as client:
        response = await client.get("/_probe/boom", headers={"X-Request-ID": "boom-1"})

    assert response.status_code == 500
    body = response.json()
    assert body == {
        "success": False,
        "error": {
            "code": "INTERNAL_ERROR",
            "message": body["error"]["message"],
            "details": [],
        },
    }
    assert "Traceback" not in response.text
    assert "secret-internal-detail" not in response.text
    assert response.headers["X-Request-ID"] == "boom-1"


def test_startup_fails_and_names_missing_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)

    with pytest.raises(ConfigurationError) as exc_info:
        create_app()

    message = str(exc_info.value)
    assert "DATABASE_URL" in message
    assert "REDIS_URL" in message


def test_startup_rejects_non_asyncpg_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pw@db:5432/app")
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")

    with pytest.raises(ConfigurationError) as exc_info:
        create_app()

    message = str(exc_info.value)
    assert "DATABASE_URL" in message
    assert "pw" not in message
