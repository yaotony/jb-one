import pytest

from app import __version__
from tests.conftest import UNREACHABLE_DATABASE_URL, UNREACHABLE_REDIS_URL, http_client, make_app


async def test_live_is_ok_without_any_dependency() -> None:
    async with http_client(make_app()) as client:
        response = await client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"success": True, "data": {"status": "ok"}, "meta": {}}


@pytest.mark.parametrize("path", ["/health/ready", "/health"])
async def test_reports_every_dependency_when_all_are_down(path: str) -> None:
    async with http_client(make_app()) as client:
        response = await client.get(path)

    assert response.status_code == 503
    assert response.json() == {
        "success": False,
        "error": {
            "code": "SERVICE_UNAVAILABLE",
            "message": "One or more dependencies are unavailable",
            "details": [
                {"name": "postgresql", "status": "error"},
                {"name": "redis", "status": "error"},
            ],
        },
    }


@pytest.mark.integration
async def test_ready_is_ok_when_dependencies_are_up(database_url: str, redis_url: str) -> None:
    async with http_client(make_app(database_url, redis_url)) as client:
        response = await client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "data": {
            "status": "ok",
            "checks": [
                {"name": "postgresql", "status": "ok"},
                {"name": "redis", "status": "ok"},
            ],
        },
        "meta": {},
    }


@pytest.mark.integration
async def test_health_adds_version_and_environment(database_url: str, redis_url: str) -> None:
    async with http_client(make_app(database_url, redis_url)) as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json()["data"]["version"] == __version__
    assert response.json()["data"]["environment"] == "test"


@pytest.mark.integration
async def test_ready_names_redis_when_only_redis_is_down(database_url: str) -> None:
    async with http_client(make_app(database_url, UNREACHABLE_REDIS_URL)) as client:
        response = await client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["error"]["details"] == [
        {"name": "postgresql", "status": "ok"},
        {"name": "redis", "status": "error"},
    ]


@pytest.mark.integration
async def test_ready_names_postgresql_when_only_postgresql_is_down(redis_url: str) -> None:
    async with http_client(make_app(UNREACHABLE_DATABASE_URL, redis_url)) as client:
        response = await client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["error"]["details"] == [
        {"name": "postgresql", "status": "error"},
        {"name": "redis", "status": "ok"},
    ]
