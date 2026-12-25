"""健康檢查端點的對外行為。"""

from __future__ import annotations

import pytest

from tests.conftest import ClientFactory


def _checks_by_name(items: list[dict[str, object]]) -> dict[object, dict[str, object]]:
    return {item["name"]: item for item in items}


async def test_live_returns_200_without_touching_dependencies(make_client: ClientFactory) -> None:
    # 依賴全部指向不存在的位址，/health/live 仍然要 200。
    async with make_client() as client:
        response = await client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"success": True, "data": {"status": "alive"}, "meta": {}}


async def test_ready_returns_503_and_lists_each_failed_dependency(
    make_client: ClientFactory,
) -> None:
    async with make_client() as client:
        response = await client.get("/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["success"] is False
    assert body["error"]["code"] == "SERVICE_UNAVAILABLE"
    assert "database" in body["error"]["message"]
    assert "redis" in body["error"]["message"]
    checks = _checks_by_name(body["error"]["details"])
    assert checks["database"]["status"] == "error"
    assert checks["redis"]["status"] == "error"
    # 不洩漏連線字串或主機位址
    assert "127.0.0.1" not in response.text
    assert "unused" not in response.text


async def test_health_returns_503_when_dependencies_down(make_client: ClientFactory) -> None:
    async with make_client() as client:
        response = await client.get("/health")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


@pytest.mark.integration
async def test_ready_returns_200_when_all_dependencies_ok(
    make_client: ClientFactory, database_url: str, redis_url: str
) -> None:
    async with make_client(database_url, redis_url) as client:
        response = await client.get("/health/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["data"]["status"] == "ready"
    checks = _checks_by_name(body["data"]["checks"])
    assert set(checks) == {"database", "redis"}
    assert all(check["status"] == "ok" for check in checks.values())


@pytest.mark.integration
async def test_ready_returns_503_naming_redis_when_only_redis_down(
    make_client: ClientFactory, database_url: str
) -> None:
    async with make_client(database_url=database_url) as client:
        response = await client.get("/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["error"]["message"].endswith("redis")
    checks = _checks_by_name(body["error"]["details"])
    assert checks["database"]["status"] == "ok"
    assert checks["redis"]["status"] == "error"


@pytest.mark.integration
async def test_ready_returns_503_naming_database_when_only_database_down(
    make_client: ClientFactory, redis_url: str
) -> None:
    async with make_client(redis_url=redis_url) as client:
        response = await client.get("/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["error"]["message"].endswith("database")
    checks = _checks_by_name(body["error"]["details"])
    assert checks["database"]["status"] == "error"
    assert checks["redis"]["status"] == "ok"


@pytest.mark.integration
async def test_health_includes_version_and_environment(
    make_client: ClientFactory, database_url: str, redis_url: str
) -> None:
    async with make_client(database_url, redis_url) as client:
        response = await client.get("/health")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["status"] == "ready"
    assert data["version"] == "9.9.9-test"
    assert data["environment"] == "test"
