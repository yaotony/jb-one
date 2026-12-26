"""Prometheus 指標端點 `/metrics`（#45）：權限、OpenAPI、HTTP 指標遞增、依賴不可用時照常輸出。

不需要外部服務：依賴都指向不存在的位址，模擬 Redis 掛掉；Prometheus／Loki 本來就不會被連線。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from prometheus_client import REGISTRY
from pydantic import ValidationError

from app.main import create_app
from tests.conftest import UNREACHABLE_DATABASE_URL, UNREACHABLE_REDIS_URL, build_settings

TOKEN = "metrics-test-token-0123456789"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@asynccontextmanager
async def metrics_client(
    client: tuple[str, int] = ("127.0.0.1", 50123), **overrides: object
) -> AsyncIterator[httpx.AsyncClient]:
    values: dict[str, object] = {"metrics_token": TOKEN}
    values.update(overrides)
    app = create_app(build_settings(UNREACHABLE_DATABASE_URL, UNREACHABLE_REDIS_URL, **values))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False, client=client)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            yield c


def sample(name: str, labels: dict[str, str]) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


async def test_metrics_returns_prometheus_text_with_token_from_allowed_source() -> None:
    async with metrics_client() as client:
        response = await client.get("/metrics", headers=AUTH)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    body = response.text
    for name in (
        "jb_one_http_requests_total",
        "jb_one_http_request_duration_seconds",
        "jb_one_celery_queue_length",
        "jb_one_ai_calls_total",
        "jb_one_ai_cost_twd_total",
        "jb_one_ai_circuit_open",
    ):
        assert f"# TYPE {name}" in body
    assert "_created" not in body


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-token-0123456789"},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": "Bearer "},
        {"Authorization": TOKEN},
    ],
    ids=["missing", "wrong", "basic", "empty", "no-scheme"],
)
async def test_metrics_rejects_missing_or_wrong_token(headers: dict[str, str]) -> None:
    async with metrics_client() as client:
        response = await client.get("/metrics", headers=headers)

    assert response.status_code == 403
    assert response.json() == {
        "success": False,
        "error": {"code": "FORBIDDEN", "message": "沒有權限讀取監控指標", "details": []},
    }
    assert "jb_one_" not in response.text


async def test_metrics_rejects_source_outside_allowed_networks() -> None:
    async with metrics_client(client=("203.0.113.9", 4000)) as client:
        assert (await client.get("/metrics", headers=AUTH)).status_code == 403
    async with metrics_client(metrics_allowed_cidrs="10.20.0.0/16") as client:
        assert (await client.get("/metrics", headers=AUTH)).status_code == 403
    async with metrics_client(
        client=("10.20.3.4", 4000), metrics_allowed_cidrs="10.20.0.0/16"
    ) as client:
        assert (await client.get("/metrics", headers=AUTH)).status_code == 200


async def test_metrics_is_closed_when_token_not_configured() -> None:
    async with metrics_client(metrics_token=None) as client:
        response = await client.get("/metrics", headers=AUTH)
    assert response.status_code == 403


async def test_metrics_endpoint_is_not_in_openapi() -> None:
    labels = {"method": "GET", "route": "/openapi.json", "status": "200"}
    before = sample("jb_one_http_requests_total", labels)
    async with metrics_client() as client:
        schema = (await client.get("/openapi.json")).json()
    assert "/metrics" not in schema["paths"]
    # 非 FastAPI 的固定路由以實際路徑當樣板
    assert sample("jb_one_http_requests_total", labels) == before + 1
    assert not any("metrics" in path for path in schema["paths"])


def test_metrics_settings_validation() -> None:
    with pytest.raises(ValidationError, match="metrics_token"):
        build_settings(metrics_token="short")
    with pytest.raises(ValidationError, match="metrics_allowed_cidrs"):
        build_settings(metrics_allowed_cidrs="not-a-network")
    with pytest.raises(ValidationError, match="metrics_allowed_cidrs"):
        build_settings(metrics_allowed_cidrs=" , ")
    assert build_settings(metrics_token="").metrics_token is None


async def test_http_metrics_increment_after_requests() -> None:
    live = {"method": "GET", "route": "/health/live", "status": "200"}
    project = {"method": "GET", "route": "/api/v1/projects/{project_id}", "status": "401"}
    unmatched = {"method": "GET", "route": "unmatched", "status": "404"}
    before = {
        key: sample("jb_one_http_requests_total", labels)
        for key, labels in (("live", live), ("project", project), ("unmatched", unmatched))
    }
    duration_before = sample(
        "jb_one_http_request_duration_seconds_count", {"method": "GET", "route": "/health/live"}
    )

    async with metrics_client() as client:
        for _ in range(2):
            assert (await client.get("/health/live")).status_code == 200
        response = await client.get("/api/v1/projects/123e4567-e89b-12d3-a456-426614174000")
        assert response.status_code == 401
        assert (await client.get("/no-such-path/12345")).status_code == 404
        body = (await client.get("/metrics", headers=AUTH)).text

    assert sample("jb_one_http_requests_total", live) == before["live"] + 2
    # 路徑樣板（含上層 router 的 prefix），不是實際的 UUID
    assert sample("jb_one_http_requests_total", project) == before["project"] + 1
    assert sample("jb_one_http_requests_total", unmatched) == before["unmatched"] + 1
    assert (
        sample(
            "jb_one_http_request_duration_seconds_count",
            {"method": "GET", "route": "/health/live"},
        )
        == duration_before + 2
    )
    assert "123e4567" not in body
    assert "no-such-path" not in body


async def test_metrics_still_served_when_redis_is_down() -> None:
    """Redis 掛掉時 /metrics 照樣 200；讀不到的狀態記成 refresh 錯誤，不讓抓取失敗。"""
    queue_errors = sample("jb_one_metrics_refresh_errors_total", {"source": "queue"})
    circuit_errors = sample("jb_one_metrics_refresh_errors_total", {"source": "circuit"})
    async with metrics_client() as client:
        response = await client.get("/metrics", headers=AUTH)
        live = await client.get("/health/live")

    assert response.status_code == 200
    assert live.status_code == 200
    assert sample("jb_one_metrics_refresh_errors_total", {"source": "queue"}) == queue_errors + 1
    assert (
        sample("jb_one_metrics_refresh_errors_total", {"source": "circuit"}) == circuit_errors + 1
    )
