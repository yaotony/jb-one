"""部署任務的設定與每次執行的資源（#82）。

worker 呼叫 runtime 的內部介面（`POST /runtime/internal/deployments`）把應用版本部署到測試環境，
所以需要 `RUNTIME_INTERNAL_URL` 與 `RUNTIME_INTERNAL_SECRET`。**資料庫帳號沒有任何 runtime 角色的
密碼**：worker 只寫平台的 `deployments`、`applications`、`app_versions`、`audit_logs`，
應用 schema 的 DDL 一律由 runtime 執行。

測試用 `override_deploy_runtime(settings=..., client_factory=...)` 換掉設定與 HTTP client
（例如指向 `httpx.ASGITransport` 的 runtime app）。`client_factory` 一定在 worker 自己的
event loop 裡呼叫（`_async.run_sync` 在測試中會開新執行緒與新 loop）。

程式碼服務（P4-f #54）：部署步驟 `ServicesDeployStep` 另外需要
- `SECRETS_ENCRYPTION_KEY`：解密應用憑證，並把每個服務的環境變數加密後才交給 sandbox 佇列；
- `SERVICE_SIGNING_SECRET`：衍生應用專屬的簽章金鑰
  （`derive_app_signing_key`，注入 `JB_ONE_SIGNING_KEY`）；
- `CODE_SERVICE_DATABASE_URL_TEMPLATE`（選填）：服務連應用資料庫的連線字串樣板，見欄位說明；
- `dispatch_service_deploy(job)`／`dispatch_service_cleanup(job)`：把啟動與清理工作派到 sandbox 佇列
  （測試換成直接在程序內執行）。

正式環境（P5-e1 #139，`jb_one_worker.production`）另外需要：
- `dispatch_app_backup(job)`：把應用正式 schema 的備份派到 ops 佇列（ops-worker 有 pg_dump 與備份
  volume），結果從 Redis 讀（`APP_BACKUP_*`）；
- `PROD_HEALTH_CHECK_RETRIES`、`PROD_HEALTH_CHECK_TIMEOUT_SECONDS`：正式部署的健康檢查
  （runtime 的應用健康＋各服務的 health_path）。

觀察期與應用健康檢查（P7-h #60，`jb_one_worker.observation`）另外用
`dispatch_service_probe(job)`：把一輪服務健康探測派到 sandbox 佇列（一般 worker 連不到
code-services 網路）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import Field, SecretStr, ValidationError, field_validator
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import JWT_SECRET_MIN_LENGTH, ConfigurationError, DatabaseSettings
from app.core.database import create_engine, create_session_factory

ClientFactory = Callable[[], AbstractAsyncContextManager[httpx.AsyncClient]]
DispatchServiceDeploy = Callable[[dict[str, Any]], None]
DispatchServiceCleanup = Callable[[dict[str, Any]], None]
DispatchAppBackup = Callable[[dict[str, Any]], None]
DispatchServiceProbe = Callable[[dict[str, Any]], None]


class DeployWorkerSettings(DatabaseSettings):
    redis_url: str = Field(description="Redis：Celery broker，以及部署完成後通知 runtime 快取失效")
    runtime_internal_url: str = Field(
        default="http://runtime:8001", description="runtime 的內部位址（compose 內部網路）"
    )
    runtime_internal_secret: SecretStr = Field(
        description="呼叫 runtime 內部介面的共享密鑰（與 runtime、api 同一個值），至少 32 字元"
    )
    runtime_deploy_timeout_seconds: float = Field(default=120.0, gt=0, le=3600)

    # ---- 程式碼服務（P4-f #54）----
    secrets_encryption_key: SecretStr | None = Field(
        default=None, description="解密應用憑證、加密交給 sandbox 的環境變數（與 api 同一把）"
    )
    service_signing_secret: SecretStr | None = Field(
        default=None, description="平台簽章主金鑰；部署時只注入衍生出的應用專屬金鑰"
    )
    code_service_database_url_template: SecretStr | None = Field(
        default=None,
        description="服務的 DATABASE_URL 樣板，可用 {role}、{schema}、{code}；例如 "
        "postgresql://{role}:<密碼>@postgres:5432/jb_one。#82 的應用角色是 NOLOGIN、沒有密碼，"
        "所以要由維運另外建立可登入的角色並填這個樣板；沒設定時不注入 DATABASE_URL",
    )
    code_service_deploy_timeout_seconds: float = Field(default=600.0, gt=0, le=3600)
    code_service_deploy_poll_seconds: float = Field(default=2.0, gt=0, le=60)
    service_deploy_redis_key_prefix: str = Field(default="jb-one:service-deploys")

    # ---- 正式環境（P5-e1 #139）----
    prod_health_check_retries: int = Field(
        default=3, ge=1, le=20, description="正式部署健康檢查的次數（runtime 應用健康與每個服務）"
    )
    prod_health_check_timeout_seconds: float = Field(
        default=60.0, gt=0, le=1800, description="正式部署每次健康檢查的時限（秒）"
    )
    app_backup_keep: int = Field(
        default=10, ge=1, le=1000, description="每個應用保留最近幾份正式 schema 備份"
    )
    app_backup_timeout_seconds: float = Field(
        default=1800.0, gt=0, le=86400, description="等 ops-worker 備份完成的上限（秒）"
    )
    app_backup_poll_seconds: float = Field(default=2.0, gt=0, le=60)
    app_backup_redis_key_prefix: str = Field(default="jb-one:app-backups")

    @field_validator("redis_url")
    @classmethod
    def _require_redis_scheme(cls, value: str) -> str:
        if not value.startswith(("redis://", "rediss://")):
            raise ValueError("必須以 redis:// 或 rediss:// 開頭")
        return value

    @field_validator(
        "secrets_encryption_key",
        "service_signing_secret",
        "code_service_database_url_template",
        mode="before",
    )
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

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


def default_dispatch_service_deploy(job: dict[str, Any]) -> None:
    from jb_one_worker.service_deploy_tasks import enqueue_service_deploy

    enqueue_service_deploy(job)


def default_dispatch_service_cleanup(job: dict[str, Any]) -> None:
    from jb_one_worker.service_deploy_tasks import enqueue_service_cleanup

    enqueue_service_cleanup(job)


def default_dispatch_app_backup(job: dict[str, Any]) -> None:
    from jb_one_worker.backups.tasks import enqueue_app_backup

    enqueue_app_backup(job)


def default_dispatch_service_probe(job: dict[str, Any]) -> None:
    from jb_one_worker.service_deploy_tasks import enqueue_service_probe

    enqueue_service_probe(job)


@dataclass
class _Overrides:
    settings: DeployWorkerSettings | None = None
    client_factory: ClientFactory | None = None
    dispatch_service_deploy: DispatchServiceDeploy | None = None
    dispatch_service_cleanup: DispatchServiceCleanup | None = None
    dispatch_app_backup: DispatchAppBackup | None = None
    dispatch_service_probe: DispatchServiceProbe | None = None


_overrides = _Overrides()


@contextmanager
def override_deploy_runtime(
    *,
    settings: DeployWorkerSettings | None = None,
    client_factory: ClientFactory | None = None,
    dispatch_service_deploy: DispatchServiceDeploy | None = None,
    dispatch_service_cleanup: DispatchServiceCleanup | None = None,
    dispatch_app_backup: DispatchAppBackup | None = None,
    dispatch_service_probe: DispatchServiceProbe | None = None,
) -> Iterator[None]:
    """測試用：在 with 區塊內換掉設定、runtime 的 HTTP client、服務 container 與應用備份的派送。"""
    previous = _Overrides(
        _overrides.settings,
        _overrides.client_factory,
        _overrides.dispatch_service_deploy,
        _overrides.dispatch_service_cleanup,
        _overrides.dispatch_app_backup,
        _overrides.dispatch_service_probe,
    )
    _overrides.settings = settings
    _overrides.client_factory = client_factory
    _overrides.dispatch_service_deploy = dispatch_service_deploy
    _overrides.dispatch_service_cleanup = dispatch_service_cleanup
    _overrides.dispatch_app_backup = dispatch_app_backup
    _overrides.dispatch_service_probe = dispatch_service_probe
    try:
        yield
    finally:
        _overrides.settings = previous.settings
        _overrides.client_factory = previous.client_factory
        _overrides.dispatch_service_deploy = previous.dispatch_service_deploy
        _overrides.dispatch_service_cleanup = previous.dispatch_service_cleanup
        _overrides.dispatch_app_backup = previous.dispatch_app_backup
        _overrides.dispatch_service_probe = previous.dispatch_service_probe


@dataclass
class DeployResources:
    settings: DeployWorkerSettings
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    redis: Redis
    client_factory: ClientFactory
    dispatch_service_deploy: DispatchServiceDeploy = default_dispatch_service_deploy
    dispatch_service_cleanup: DispatchServiceCleanup = default_dispatch_service_cleanup
    dispatch_app_backup: DispatchAppBackup = default_dispatch_app_backup
    dispatch_service_probe: DispatchServiceProbe = default_dispatch_service_probe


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
            dispatch_service_deploy=(
                _overrides.dispatch_service_deploy or default_dispatch_service_deploy
            ),
            dispatch_service_cleanup=(
                _overrides.dispatch_service_cleanup or default_dispatch_service_cleanup
            ),
            dispatch_app_backup=_overrides.dispatch_app_backup or default_dispatch_app_backup,
            dispatch_service_probe=(
                _overrides.dispatch_service_probe or default_dispatch_service_probe
            ),
        )
    finally:
        await redis.aclose()
        await engine.dispose()
