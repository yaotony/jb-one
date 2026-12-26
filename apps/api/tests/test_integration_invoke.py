"""平台代呼叫 HTTP 外部連線（#63）：憑證不出平台、允許清單、類型、path 驗證、SSRF、稽核。"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from tests.conftest import ClientFactory
from tests.notification_helpers import NotifyWorld, invoke_url, notify_world, post_internal

pytestmark = pytest.mark.integration

SECRET = "sk-invoke-Zx9Qw8Er7Ty6"


def _handler(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/text"):
        return httpx.Response(200, text="純文字回應", headers={"Content-Type": "text/plain"})
    if request.url.path.endswith("/big"):
        return httpx.Response(200, json={"data": "x" * 4000})
    if request.url.path.endswith("/missing"):
        return httpx.Response(404, json={"error": "not found"})
    body = json.loads(request.content) if request.content else None
    return httpx.Response(201, json={"echo": body, "query": dict(request.url.params)})


@pytest.fixture
async def world(
    migrated_database: str, make_auth_client: ClientFactory
) -> AsyncIterator[NotifyWorld]:
    async with notify_world(migrated_database, make_auth_client, http_handler=_handler) as built:
        yield built


async def _invoke(world: NotifyWorld, connection: str, **body: Any) -> httpx.Response:
    payload: dict[str, Any] = {"project_id": world.project_id, "method": "POST", "path": "/items"}
    payload.update(body)
    return await post_internal(world.client, invoke_url(connection), payload)


async def test_invoke_http_connection_with_platform_credentials(world: NotifyWorld) -> None:
    connection = await world.connection("http")
    flow_id = str(uuid.uuid4())
    response = await _invoke(
        world,
        connection,
        body={"名稱": "請假單"},
        query={"page": 2, "active": True},
        flow_id=flow_id,
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    data = response.json()["data"]
    assert data["status_code"] == 201
    assert data["ok"] is True
    assert data["body"] == {"echo": {"名稱": "請假單"}, "query": {"page": "2", "active": "true"}}
    assert SECRET not in json.dumps(data)

    [request] = world.teams.requests  # RecordingTransport 記下平台發出的請求
    assert str(request.url).startswith("https://api.example.com/v2/items?")
    assert request.headers["Authorization"] == f"Bearer {SECRET}"
    assert request.method == "POST"

    [audit] = await world.audits("integration.connection_invoked", connection)
    assert audit.user_id is None
    assert audit.details["status_code"] == 201
    assert audit.details["path"] == "/items"
    assert audit.details["flow_id"] == flow_id
    assert SECRET not in json.dumps(audit.details)


async def test_upstream_errors_and_text_and_truncation(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    async with notify_world(
        migrated_database,
        make_auth_client,
        http_handler=_handler,
        integrations_invoke_max_response_bytes=1024,
    ) as world:
        connection = await world.connection("http")
        missing = (await _invoke(world, connection, method="GET", path="/missing")).json()["data"]
        assert (missing["status_code"], missing["ok"]) == (404, False)
        text = (await _invoke(world, connection, method="GET", path="/text")).json()["data"]
        assert text["body"] == "純文字回應"
        big = (await _invoke(world, connection, method="GET", path="/big")).json()["data"]
        assert big["truncated"] is True
        assert isinstance(big["body"], str) and len(big["body"]) == 1024


async def test_project_must_be_allowed(world: NotifyWorld) -> None:
    connection = await world.connection("http", allowed=False)
    response = await _invoke(world, connection)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "INTEGRATION_PROJECT_NOT_ALLOWED"
    assert world.teams.requests == []
    assert len(await world.audits("integration.connection_invoke_denied", connection)) == 1


async def test_non_http_types_are_not_supported(world: NotifyWorld) -> None:
    for kind in ("database", "smtp", "teams_webhook"):
        connection = await world.connection(kind)
        response = await _invoke(world, connection)
        assert response.status_code == 422, kind
        assert response.json()["error"]["code"] == "INTEGRATION_TYPE_NOT_SUPPORTED"
    assert world.teams.requests == []


async def test_disabled_and_missing(world: NotifyWorld) -> None:
    disabled = await world.connection("http", status="disabled")
    assert (await _invoke(world, disabled)).status_code == 409
    assert (await _invoke(world, str(uuid.uuid4()))).status_code == 404


@pytest.mark.parametrize(
    "path",
    ["https://evil.example/x", "//evil.example/x", "/a/../admin", "/a?x=1", "/a%2F..%2Fb", "/a#f"],
)
async def test_unsafe_paths_are_422(world: NotifyWorld, path: str) -> None:
    connection = await world.connection("http")
    response = await _invoke(world, connection, path=path)
    assert response.status_code == 422
    assert world.teams.requests == []


async def test_blocked_target_is_502(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    async with notify_world(
        migrated_database,
        make_auth_client,
        http_handler=_handler,
        resolver_mapping={"api.example.com": ["169.254.169.254"]},
    ) as world:
        connection = await world.connection("http")
        response = await _invoke(world, connection)
        assert response.status_code == 502
        assert response.json()["error"]["code"] == "INTEGRATION_INVOKE_FAILED"
        assert world.teams.requests == []


async def test_invoke_requires_internal_signature(world: NotifyWorld) -> None:
    connection = await world.connection("http")
    response = await world.client.post(
        invoke_url(connection),
        headers=world.admin.headers,
        json={"project_id": world.project_id, "method": "GET", "path": "/"},
    )
    assert response.status_code == 401
    assert world.teams.requests == []
