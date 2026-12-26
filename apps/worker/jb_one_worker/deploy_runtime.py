"""部署任務的設定與每次執行的資源（#82）。

worker 呼叫 runtime 的內部介面（`POST /runtime/internal/deployments`）把應用版本部署到測試環境，
所以需要 `RUNTIME_INTERNAL_URL` 與 `RUNTIME_INTERNAL_SECRET`。**資料庫帳號沒有任何 runtime 角色的
密碼**：worker 只寫平台的 `deployments`、`applications`、`app_versions`、`audit_logs`，
應用 schema 的 DDL 一律由 runtime 執行。

測試用 `override_deploy_runtime(settings=..., client_factory=...)` 換掉設定與 HTTP client
（例如指向 `httpx.ASGITransport` 的 runtime app）。`client_factory` 一定在 worker 自己的
event loop 裡呼叫（`_async.run_sync` 在測試中會開新執行緒與新 loop）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from dataclasses import dataclass

import httpx
from pydantic import Field, SecretStr, ValidationError, field_validator
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import JWT_SECRET_MIN_LENGTH, ConfigurationError, DatabaseSettings
from app.core.database import create_engine, create_session_factory

ClientFactory = Callable[[], AbstractAsyncContextManager[httpx.AsyncClient]]


class DeployWorkerSettings(DatabaseSettings):
    redis_url: str = Field(description="Redis：Celery broker，以及部署完成後通知 runtime 快取失效")
    runtime_internal_url: str = Field(
        default="http://runtime:8001", description="runtime 的內部位址（compose 內部網路）"
    )
    runtime_internal_secret: SecretStr = Field(
        description="呼叫 runtime 內部介面的共享密鑰（與 runtime、api 同一個值），至少 32 字元"
    )
    runtime_deploy_timeout_seconds: float = Field(default=120.0, gt=0, le=3600)

    @field_validator("redis_url")
    @classmethod
    def _require_redis_scheme(cls, value: str) -> str:
        if not value.startswith(("redis://", "rediss://")):
            raise ValueError("必須以 redis:// 或 rediss:// 開頭")
        return value

    @field_validator("runtime_internal_url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("必須以 http:// 或 https:// 開頭")
        return value.rstrip("/")

    @field_validator("runtime_internal_secret")
    @classmethod
    def _secret_length(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < JWT_SECRET_MIN_LENGTH:
            raise ValueError(f"長度至少 {JWT_SECRET_MIN_LENGTH} 字元")
        return value


def load_deploy_worker_settings() -> DeployWorkerSettings:
    try:
        return DeployWorkerSettings()
    except ValidationError as exc:
        names = sorted({".".join(str(p) for p in e["loc"]).upper() for e in exc.errors()})
        raise ConfigurationError("部署任務設定缺少或格式錯誤：" + ", ".join(names)) from None


def default_client_factory(settings: DeployWorkerSettings) -> ClientFactory:
    def make() -> AbstractAsyncContextManager[httpx.AsyncClient]:
        return httpx.AsyncClient(
            base_url=settings.runtime_internal_url, timeout=settings.runtime_deploy_timeout_seconds
        )

    return make


@dataclass
class _Overrides:
    settings: DeployWorkerSettings | None = None
    client_factory: ClientFactory | None = None


_overrides = _Overrides()


@contextmanager
def override_deploy_runtime(
    *,
    settings: DeployWorkerSettings | None = None,
    client_factory: ClientFactory | None = None,
) -> Iterator[None]:
    """測試用：在 with 區塊內換掉設定與呼叫 runtime 的 HTTP client。"""
    previous = _Overrides(_overrides.settings, _overrides.client_factory)
    _overrides.settings = settings
    _overrides.client_factory = client_factory
    try:
        yield
    finally:
        _overrides.settings = previous.settings
        _overrides.client_factory = previous.client_factory


@dataclass
class DeployResources:
    settings: DeployWorkerSettings
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    redis: Redis
    client_factory: ClientFactory


@asynccontextmanager
async def open_deploy_resources() -> AsyncIterator[DeployResources]:
    settings = _overrides.settings or load_deploy_worker_settings()
    engine = create_engine(settings.database_url)
    redis: Redis = Redis.from_url(settings.redis_url, decode_responses=True)
    try:
        yield DeployResources(
            settings=settings,
            engine=engine,
            session_factory=create_session_factory(engine),
            redis=redis,
            client_factory=_overrides.client_factory or default_client_factory(settings),
        )
    finally:
        await redis.aclose()
        await engine.dispose()
