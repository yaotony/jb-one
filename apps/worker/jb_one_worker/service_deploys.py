"""在 sandbox-worker 啟動程式碼服務的測試環境 container（P4-f #54）。

部署任務（一般 worker，沒有 Docker socket）的 `ServicesDeployStep` 把一份工作（`ServiceDeployJob`）
派到 `sandbox` 佇列，這裡執行後把結果寫進 Redis（`<prefix>:result:<job_id>`，保留 1 天），
部署步驟輪詢它。工作內容不含任何明文秘密：每個服務的環境變數（DB 連線字串、簽章金鑰、應用憑證）
由部署任務以 `SecretCipher` 加密成一段密文，這裡解密後只交給 Docker，不寫日誌也不寫進結果。

流程（每個服務）：

1. 容器名稱由部署步驟依 image digest＋環境變數的指紋決定（`service_container_name`）。同名而且
   執行中的 container 直接沿用（只改 DSL 的版本、或回復時舊版 container 還在跑，就不重建）；
   同名但已停止的移除後重建。
2. 啟動參數見 `jb_one_sandbox.containers`（非 root、唯讀、只 expose manifest port、只接
   `CODE_SERVICE_NETWORK`、cap_drop ALL、資源上限）。
3. 健康檢查：`http://<容器名稱>:<port><health_path>`，時限 `CODE_SERVICE_HEALTH_TIMEOUT_SECONDS`。

全部健康 → 移除同應用其他的服務 container（不在這次名單上的；舊版在新版健康後才停）→ succeeded。
任一失敗 → 移除這次新建的 container（舊版不動，繼續提供服務）→ failed（`SERVICE_START_FAILED`／
`SERVICE_HEALTH_CHECK_FAILED`），結果帶每個服務的狀態與說明。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import Any

from jb_one_sandbox import (
    ContainerRuntime,
    ContainerRuntimeFactory,
    ContainerSpec,
    ContainerStartError,
    DockerContainerRuntime,
    SandboxUnavailableError,
    redact_secrets,
    service_base_url,
)
from jb_one_sandbox.containers import (
    CONTAINER_NAME_PATTERN,
    LABEL_APP,
    LABEL_CODE_SERVICE,
    LABEL_DIGEST,
    LABEL_SERVICE,
    LABEL_VERSION,
)
from pydantic import BaseModel, Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis

from app.core.config import JWT_SECRET_MIN_LENGTH, ConfigurationError
from app.core.crypto import SecretCipher, SecretDecryptionError
from app.core.logging import get_logger

logger = get_logger(__name__)

RESULT_TTL_SECONDS = 24 * 3600
DEFAULT_REDIS_PREFIX = "jb-one:service-deploys"

START_FAILED = "SERVICE_START_FAILED"
HEALTH_FAILED = "SERVICE_HEALTH_CHECK_FAILED"
SECRETS_UNREADABLE = "SERVICE_SECRETS_UNREADABLE"
INTERNAL_ERROR = "INTERNAL_ERROR"


def result_key(prefix: str, job_id: str) -> str:
    return f"{prefix}:result:{job_id}"


class ServiceDeployItem(BaseModel):
    name: str
    kind: str
    container_name: str = Field(pattern=CONTAINER_NAME_PATTERN)
    image: str = Field(description="以 digest 鎖定的完整參照 repository@sha256:...")
    image_digest: str
    port: int = Field(ge=1, le=65535)
    health_path: str = Field(pattern=r"^/[A-Za-z0-9/_.-]*$")
    env_ciphertext: str = Field(repr=False, description="環境變數 JSON 的 SecretCipher 密文")


class ServiceDeployJob(BaseModel):
    job_id: str
    deployment_id: str
    app_code: str
    app_version_id: str
    services: list[ServiceDeployItem]


class ServiceDeploySettings(BaseSettings):
    """sandbox-worker 啟動服務 container 用的設定。"""

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    redis_url: str
    secrets_encryption_key: SecretStr = Field(description="解密服務環境變數的金鑰（與 api 同一把）")
    code_service_network: str = Field(
        default="jb-one-code-services",
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,100}$",
        description="服務 container 唯一連接的 Docker 網路（compose 建立的 internal 網路）",
    )
    code_service_health_timeout_seconds: float = Field(default=60.0, gt=0, le=1800)
    code_service_memory_mb: int = Field(default=512, ge=64, le=32768)
    code_service_cpus: float = Field(default=1.0, gt=0, le=16)
    code_service_pids_limit: int = Field(default=256, ge=32, le=8192)
    service_deploy_redis_key_prefix: str = Field(default=DEFAULT_REDIS_PREFIX)

    @field_validator("secrets_encryption_key")
    @classmethod
    def _key_length(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < JWT_SECRET_MIN_LENGTH:
            raise ValueError(f"長度至少 {JWT_SECRET_MIN_LENGTH} 字元")
        return value


def load_service_deploy_settings() -> ServiceDeploySettings:
    try:
        return ServiceDeploySettings()
    except ValidationError as exc:
        names = sorted({".".join(str(p) for p in e["loc"]).upper() for e in exc.errors()})
        raise ConfigurationError(
            "sandbox-worker 服務部署設定缺少或格式錯誤：" + ", ".join(names)
        ) from None


@dataclass
class _Overrides:
    settings: ServiceDeploySettings | None = None
    container_factory: ContainerRuntimeFactory | None = None


_overrides = _Overrides()


@contextmanager
def override_service_deploys(
    *,
    settings: ServiceDeploySettings | None = None,
    container_factory: ContainerRuntimeFactory | None = None,
) -> Iterator[None]:
    """測試用：換掉設定與 container runtime（`jb_one_sandbox.testing.FakeContainerRuntime`）。"""
    previous = _Overrides(_overrides.settings, _overrides.container_factory)
    _overrides.settings = settings
    _overrides.container_factory = container_factory
    try:
        yield
    finally:
        _overrides.settings = previous.settings
        _overrides.container_factory = previous.container_factory


@dataclass
class ServiceDeployResources:
    settings: ServiceDeploySettings
    redis: Redis
    cipher: SecretCipher
    runtime: ContainerRuntime


@asynccontextmanager
async def open_service_deploy_resources() -> AsyncIterator[ServiceDeployResources]:
    settings = _overrides.settings or load_service_deploy_settings()
    redis: Redis = Redis.from_url(settings.redis_url, decode_responses=True)
    factory = _overrides.container_factory or DockerContainerRuntime
    try:
        yield ServiceDeployResources(
            settings=settings,
            redis=redis,
            cipher=SecretCipher(settings.secrets_encryption_key.get_secret_value()),
            runtime=factory(),
        )
    finally:
        await redis.aclose()


def _entry(item: ServiceDeployItem, base_url: str, status: str, detail: str) -> dict[str, Any]:
    return {
        "kind": item.kind,
        "image_digest": item.image_digest,
        "base_url": base_url,
        "port": item.port,
        "health_path": item.health_path,
        "status": status,
        "detail": detail,
    }


class ServiceDeployer:
    def __init__(self, resources: ServiceDeployResources) -> None:
        self._res = resources

    def _spec(
        self, job: ServiceDeployJob, item: ServiceDeployItem, env: dict[str, str]
    ) -> ContainerSpec:
        s = self._res.settings
        return ContainerSpec(
            name=item.container_name,
            image=item.image,
            port=item.port,
            network=s.code_service_network,
            environment=env,
            labels={
                LABEL_CODE_SERVICE: "1",
                LABEL_APP: job.app_code,
                LABEL_SERVICE: item.name,
                LABEL_VERSION: job.app_version_id,
                LABEL_DIGEST: item.image_digest,
            },
            memory_bytes=s.code_service_memory_mb * 1024 * 1024,
            nano_cpus=int(s.code_service_cpus * 1_000_000_000),
            pids_limit=s.code_service_pids_limit,
        )

    async def deploy(self, job: ServiceDeployJob) -> dict[str, Any]:
        runtime = self._res.runtime
        existing = {
            c.name: c
            for c in await runtime.list_containers(
                {LABEL_CODE_SERVICE: "1", LABEL_APP: job.app_code}
            )
        }
        created: list[str] = []
        services: dict[str, dict[str, Any]] = {}
        failure: tuple[str, str] | None = None
        for item in job.services:
            name = item.container_name
            base_url = service_base_url(name, item.port)
            if failure is not None:
                services[item.name] = _entry(
                    item, base_url, "not_started", "前一個服務失敗，沒有啟動"
                )
                continue
            current = existing.get(name)
            reuse = current is not None and current.running
            if not reuse:
                if current is not None:
                    await runtime.remove(name)
                try:
                    env = json.loads(self._res.cipher.decrypt(item.env_ciphertext))
                except (SecretDecryptionError, ValueError):
                    failure = (SECRETS_UNREADABLE, f"{item.name} 的環境變數無法解密")
                    services[item.name] = _entry(item, base_url, "start_failed", "環境變數無法解密")
                    continue
                try:
                    await runtime.start(self._spec(job, item, env))
                except ContainerStartError as exc:
                    detail = redact_secrets(exc.message)
                    failure = (START_FAILED, f"{item.name} 啟動失敗：{detail}")
                    services[item.name] = _entry(item, base_url, "start_failed", detail)
                    continue
                created.append(name)
            health = await runtime.check_health(
                f"{base_url}{item.health_path}",
                self._res.settings.code_service_health_timeout_seconds,
            )
            detail = redact_secrets(health.detail)
            if not health.ok:
                failure = (HEALTH_FAILED, f"{item.name} 健康檢查失敗：{detail}")
                services[item.name] = _entry(item, base_url, "unhealthy", detail)
                continue
            services[item.name] = _entry(item, base_url, "reused" if reuse else "healthy", detail)
        if failure is not None:
            for name in created:
                await runtime.remove(name)
            return {
                "status": "failed",
                "error_code": failure[0],
                "message": failure[1],
                "services": services,
                "stopped": [],
            }
        keep = {item.container_name for item in job.services}
        stopped: list[str] = []
        for name in existing:
            if name not in keep:
                await runtime.remove(name)
                stopped.append(name)
        return {
            "status": "succeeded",
            "error_code": None,
            "message": None,
            "services": services,
            "stopped": sorted(stopped),
        }


async def run_service_deploy(payload: dict[str, Any]) -> str:
    """sandbox 佇列的入口：執行一份工作並把結果寫進 Redis；回傳 succeeded／failed。"""
    job = ServiceDeployJob.model_validate(payload)
    async with open_service_deploy_resources() as resources:
        try:
            result = await ServiceDeployer(resources).deploy(job)
        except SandboxUnavailableError as exc:
            result = {
                "status": "failed",
                "error_code": exc.code,
                "message": exc.message,
                "services": {},
                "stopped": [],
            }
        except Exception as exc:
            logger.exception("service_deploy_unexpected_error", deployment_id=job.deployment_id)
            result = {
                "status": "failed",
                "error_code": INTERNAL_ERROR,
                "message": f"啟動服務時發生未預期的錯誤（{type(exc).__name__}）",
                "services": {},
                "stopped": [],
            }
        key = result_key(resources.settings.service_deploy_redis_key_prefix, job.job_id)
        await resources.redis.set(
            key, json.dumps(result, ensure_ascii=False), ex=RESULT_TTL_SECONDS
        )
        logger.info(
            "service_deploy_finished",
            deployment_id=job.deployment_id,
            status=result["status"],
            error_code=result.get("error_code"),
            services=sorted(result.get("services", {})),
        )
        return str(result["status"])


def new_job_id() -> str:
    return uuid.uuid4().hex
