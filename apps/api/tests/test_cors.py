"""CORS：允許的 origin 可帶 cookie 呼叫 API，其他 origin 不給 CORS header。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from tests.conftest import ClientFactory, build_settings

ALLOWED = "http://localhost:3000"


async def test_preflight_from_allowed_origin(make_client: ClientFactory) -> None:
    async with make_client() as client:
        response = await client.options(
            "/api/v1/auth/login",
            headers={
                "Origin": ALLOWED,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type,authorization",
            },
        )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ALLOWED
    assert response.headers["access-control-allow-credentials"] == "true"
    assert "POST" in response.headers["access-control-allow-methods"]
    allowed_headers = response.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed_headers
    assert "content-type" in allowed_headers
    assert response.headers["X-Request-ID"]


async def test_preflight_from_unknown_origin_is_rejected(make_client: ClientFactory) -> None:
    async with make_client() as client:
        response = await client.options(
            "/api/v1/auth/login",
            headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "POST"},
        )

    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


async def test_simple_request_exposes_request_id(make_client: ClientFactory) -> None:
    async with make_client() as client:
        allowed = await client.get("/health/live", headers={"Origin": ALLOWED})
        unknown = await client.get("/health/live", headers={"Origin": "https://evil.example.com"})

    assert allowed.headers["access-control-allow-origin"] == ALLOWED
    assert allowed.headers["access-control-allow-credentials"] == "true"
    assert "x-request-id" in allowed.headers["access-control-expose-headers"].lower()
    assert "access-control-allow-origin" not in unknown.headers


def test_cors_origins_parsed_from_comma_separated_value() -> None:
    settings = build_settings(cors_origins=" https://a.example.com , https://b.example.com ")
    assert settings.cors_origin_list == ["https://a.example.com", "https://b.example.com"]


@pytest.mark.parametrize("value", ["*", "localhost:3000", "https://a.example.com/"])
def test_cors_origins_rejects_unsafe_values(value: str) -> None:
    with pytest.raises(ValidationError):
        build_settings(cors_origins=value)
