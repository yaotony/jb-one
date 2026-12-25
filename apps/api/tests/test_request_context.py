"""Request ID header 與 JSON 結構化日誌。"""

from __future__ import annotations

import json
import uuid

import pytest

from tests.conftest import ClientFactory


async def test_response_echoes_incoming_request_id(make_client: ClientFactory) -> None:
    async with make_client() as client:
        response = await client.get("/health/live", headers={"X-Request-ID": "req-abc-123"})

    assert response.headers["X-Request-ID"] == "req-abc-123"


async def test_response_generates_uuid_request_id_when_missing(
    make_client: ClientFactory,
) -> None:
    async with make_client() as client:
        response = await client.get("/health/live")

    generated = response.headers["X-Request-ID"]
    assert str(uuid.UUID(generated)) == generated


async def test_error_responses_also_carry_request_id(make_client: ClientFactory) -> None:
    async with make_client() as client:
        response = await client.get("/missing", headers={"X-Request-ID": "req-404"})

    assert response.status_code == 404
    assert response.headers["X-Request-ID"] == "req-404"


async def test_unsafe_request_id_is_replaced(make_client: ClientFactory) -> None:
    async with make_client() as client:
        response = await client.get("/health/live", headers={"X-Request-ID": "bad id\twith spaces"})

    generated = response.headers["X-Request-ID"]
    assert str(uuid.UUID(generated)) == generated


async def test_access_log_is_json_with_request_context(
    make_client: ClientFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    async with make_client() as client:
        await client.get("/health/live", headers={"X-Request-ID": "req-log-1"})

    records = [
        json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")
    ]
    access = [r for r in records if r.get("event") == "http_request"]
    assert access, "沒有找到 http_request 存取日誌"
    entry = access[-1]
    assert entry["request_id"] == "req-log-1"
    assert entry["path"] == "/health/live"
    assert entry["status_code"] == 200
    assert entry["level"] == "info"
    assert isinstance(entry["duration_ms"], int | float)
    assert "timestamp" in entry
