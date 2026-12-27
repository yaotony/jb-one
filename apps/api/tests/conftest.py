"""測試共用設定。

所有測試都透過 httpx.AsyncClient 對 ASGI app 發 HTTP 請求。

需要真實服務的測試標記 `integration`：
- 連線位址取自環境變數 DATABASE_URL、REDIS_URL。
- 本機沒有服務時自動 skip；CI 設定 REQUIRE_SERVICES=1，服務不可用時直接失敗，
  確保整合測試在 CI 上一定有真的執行。
"""

from __future__ import annotations

import asyncio
import gc
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings
from app.core.security import hash_password
from app.main import create_app
from app.models import Department, Role, User, UserRole

# 刻意指向沒有服務的位址（port 1），用來模擬依賴不可用。
UNREACHABLE_DATABASE_URL = "postgresql+asyncpg://nobody:unused@127.0.0.1:1/unreachable"
UNREACHABLE_REDIS_URL = "redis://127.0.0.1:1/0"

_REQUIRE_SERVICES = os.environ.get("REQUIRE_SERVICES") == "1"

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI = REPO_ROOT / "database" / "alembic.ini"
SEED_SCRIPT = REPO_ROOT / "database" / "seeds" / "seed.py"
API_DIR = REPO_ROOT / "apps" / "api"
TEST_PASSWORD = "correct-horse-battery-staple"
# 外部連線（#61）：固定的測試金鑰（base64 32 bytes）與內部服務簽章金鑰（≥32 字元）
TEST_INTEGRATIONS_KEY = "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="
TEST_INTERNAL_SECRET = "test-internal-service-secret-0123456789"


def _env_database_url() -> str | None:
    return os.environ.get("DATABASE_URL")


def _env_redis_url() -> str | None:
    return os.environ.get("REDIS_URL")


async def _database_reachable(url: str) -> bool:
    try:
        conn = await asyncpg.connect(
            url.replace("postgresql+asyncpg://", "postgresql://"), timeout=2
        )
    except Exception:
        return False
    await conn.close()
    return True


async def _redis_reachable(url: str) -> bool:
    client = Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)
    try:
        return bool(await client.ping())
    except Exception:
        return False
    finally:
        await client.aclose()


def _skip_or_fail(reason: str) -> None:
    if _REQUIRE_SERVICES:
        pytest.fail(f"REQUIRE_SERVICES=1 但{reason}")
    pytest.skip(reason)


@pytest.fixture(scope="session")
def database_url() -> str:
    url = _env_database_url()
    if not url:
        _skip_or_fail("未設定 DATABASE_URL，略過需要 PostgreSQL 的測試")
    assert url is not None
    if not asyncio.run(_database_reachable(url)):
        _skip_or_fail("DATABASE_URL 連不上 PostgreSQL，略過需要 PostgreSQL 的測試")
    return url


@pytest.fixture(scope="session")
def redis_url() -> str:
    url = _env_redis_url()
    if not url:
        _skip_or_fail("未設定 REDIS_URL，略過需要 Redis 的測試")
    assert url is not None
    if not asyncio.run(_redis_reachable(url)):
        _skip_or_fail("REDIS_URL 連不上 Redis，略過需要 Redis 的測試")
    return url


def pytest_collection_finish(session: pytest.Session) -> None:
    """收集完（所有模組都已匯入）先把現有物件凍結，排除在之後的 GC 之外。

    整個 session 下來物件數到百萬級，第 2 代 GC 一次要停 0.5 秒以上（CI 更慢）；測試設定的
    Redis 連線逾時是 `health_check_timeout_seconds`＝1 秒，剛好碰上 GC 時登入會因連不上 Redis 而
    500（P5-e2 #77 的 CI 在同一個測試連續觀察到，GC 依配置次數觸發，位置固定）。
    """
    gc.collect()
    gc.freeze()


_last_module: list[str] = []


def pytest_runtest_setup(item: pytest.Item) -> None:
    """每換一個測試檔：回收上一檔的垃圾後凍結留下來的物件，讓第 2 代 GC 只掃這一檔新建的物件。"""
    module = item.nodeid.split("::", 1)[0]
    if _last_module and _last_module[0] != module:
        gc.collect()
        gc.freeze()
    _last_module[:] = [module]


def build_settings(
    database_url: str = UNREACHABLE_DATABASE_URL,
    redis_url: str = UNREACHABLE_REDIS_URL,
    **overrides: object,
) -> Settings:
    values: dict[str, object] = {
        "database_url": database_url,
        "redis_url": redis_url,
        "app_env": "test",
        "app_version": "9.9.9-test",
        "health_check_timeout_seconds": 1.0,
        "integrations_encryption_key": TEST_INTEGRATIONS_KEY,
        "internal_service_secret": TEST_INTERNAL_SECRET,
    }
    values.update(overrides)
    return Settings.model_validate(values)


ClientFactory = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]


@asynccontextmanager
async def _client_for(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client


@pytest.fixture
def make_client() -> ClientFactory:
    """建立指定依賴位址的 app 並回傳 HTTP client（含 lifespan 啟動與關閉）。

    可傳入 `configure=callable(app)` 在 app 建立後額外掛測試用路由。
    """

    @asynccontextmanager
    async def factory(
        database_url: str = UNREACHABLE_DATABASE_URL,
        redis_url: str = UNREACHABLE_REDIS_URL,
        configure: Callable[[FastAPI], None] | None = None,
    ) -> AsyncIterator[httpx.AsyncClient]:
        app = create_app(build_settings(database_url, redis_url))
        if configure is not None:
            configure(app)
        async with _client_for(app) as client:
            yield client

    return factory


# ---- 登入／權限整合測試共用 ----


def run_tool(
    args: list[str], database_url: str, **extra_env: str
) -> subprocess.CompletedProcess[str]:
    """在子程序執行 alembic 或 seed（與正式指令相同的進入點）。"""
    env = {key: value for key, value in os.environ.items() if not key.startswith("SEED_ADMIN_")}
    env.update(DATABASE_URL=database_url, **extra_env)
    return subprocess.run(  # noqa: S603 - 參數全部由測試程式決定
        [sys.executable, *args],
        cwd=API_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def alembic_args(*command: str) -> list[str]:
    return ["-m", "alembic", "-c", str(ALEMBIC_INI), *command]


@pytest.fixture(scope="session")
def migrated_database(database_url: str) -> str:
    """確保測試資料庫已 migrate 到 head 並跑過 seed（兩者都冪等）。"""
    for args in (alembic_args("upgrade", "head"), [str(SEED_SCRIPT)]):
        result = run_tool(args, database_url)
        assert result.returncode == 0, result.stderr
    return database_url


@dataclass(frozen=True)
class AccountFixture:
    id: uuid.UUID
    employee_no: str
    username: str
    email: str
    password: str


async def create_user(
    database_url: str,
    *,
    roles: tuple[str, ...] = (),
    password: str | None = TEST_PASSWORD,
    password_login_enabled: bool = True,
    status: str = "active",
) -> AccountFixture:
    """直接在資料庫建立測試使用者（員工編號、email 都是唯一值），歸在預設部門。"""
    suffix = uuid.uuid4().hex[:12]
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            department_id = await conn.scalar(
                select(Department.id).where(Department.code == "default")
            )
            assert department_id is not None, "找不到預設部門，請先執行 seed"
            user_id = await conn.scalar(
                insert(User)
                .values(
                    employee_no=f"T{suffix}",
                    username=f"user_{suffix}",
                    email=f"User.{suffix}@Example.com",
                    password_hash=hash_password(password) if password else None,
                    password_login_enabled=password_login_enabled,
                    status=status,
                    department_id=department_id,
                )
                .returning(User.id)
            )
            for code in roles:
                role_id = await conn.scalar(select(Role.id).where(Role.code == code))
                assert role_id is not None, f"找不到角色 {code}"
                await conn.execute(insert(UserRole).values(user_id=user_id, role_id=role_id))
    finally:
        await engine.dispose()
    assert user_id is not None
    return AccountFixture(
        id=user_id,
        employee_no=f"T{suffix}",
        username=f"user_{suffix}",
        email=f"User.{suffix}@Example.com",
        password=password or "",
    )


@pytest.fixture
def make_auth_client(migrated_database: str, redis_url: str) -> ClientFactory:
    """連真實 PostgreSQL／Redis 的 client。每次建立都用獨立的 rate limit key 前綴，
    測試之間的計數互不影響；cookie 不設 Secure，httpx 才會在 http 測試連線送出。"""

    @asynccontextmanager
    async def factory(
        configure: Callable[[FastAPI], None] | None = None,
        **overrides: object,
    ) -> AsyncIterator[httpx.AsyncClient]:
        values: dict[str, object] = {
            "auth_cookie_secure": False,
            "rate_limit_key_prefix": f"jb-one-test:{uuid.uuid4().hex}",
        }
        values.update(overrides)
        app = create_app(build_settings(migrated_database, redis_url, **values))
        if configure is not None:
            configure(app)
        async with _client_for(app) as client:
            yield client

    return factory
