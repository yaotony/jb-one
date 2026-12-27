"""在 sandbox-worker 啟動與清理程式碼服務的 container（P4-f #54；正式環境 P5-e1 #139）。

部署任務（一般 worker，沒有 Docker socket）的 `ServicesDeployStep` 把一份工作（`ServiceDeployJob`）
派到 `sandbox` 佇列，這裡執行後把結果寫進 Redis（`<prefix>:result:<job_id>`，保留 1 天），
部署步驟輪詢它。工作內容不含任何明文秘密：每個服務的環境變數（DB 連線字串、簽章金鑰、應用憑證）
由部署任務以 `SecretCipher` 加密成一段密文，這裡解密後只交給 Docker，不寫日誌也不寫進結果。

**啟動**（`ServiceDeployer.deploy`，每個服務）：

1. 容器名稱由部署步驟依 image digest＋環境變數的指紋決定（`service_container_name`）。同名而且
   執行中的 container 直接沿用（只改 DSL 的版本、或回復時舊版 container 還在跑，就不重建）；
   同名但已停止的移除後重建。
2. 啟動參數見 `jb_one_sandbox.containers`（非 root、唯讀、只 expose manifest port、只接
   `CODE_SERVICE_NETWORK`、cap_drop ALL、資源上限）；image 必須是設定的 registry、以 digest 鎖定。
3. 健康檢查：`http://<容器名稱>:<port><health_path>`，時限 `CODE_SERVICE_HEALTH_TIMEOUT_SECONDS`。

全部健康 → succeeded（**不移除舊版**）。任一失敗或任何例外 → 移除這次新建的 container
（舊版不動，繼續提供服務）→ failed。

**清理**（`ServiceDeployer.cleanup`）：部署成功、`test_version_id` 已經切到新版之後，部署流程才派
一份清理工作，移除同應用不在新版名單上的 container（舊版在測試環境切換之後才停）。

**環境**（P5-e1 #139）：工作帶 `environment`（預設 `test`）。正式環境的 container 名稱與標籤
（`jb-one.environment`）和測試環境分開，世代 key 也分開；清理只移除**同一個環境**不在名單上的
container（沒有環境標籤的舊 container 視為 test）。正式環境的工作另外帶健康檢查的重試次數與逾時
（`PROD_HEALTH_CHECK_RETRIES`／`PROD_HEALTH_CHECK_TIMEOUT_SECONDS`，由部署任務決定）。

**同一個應用的工作不會互相踩到**：

- 部署步驟派工時把 `<prefix>:latest:<應用代碼>` 設成這次的部署 id（世代）。工作開始時、回報成功前、
  清理移除前都會檢查：世代已經換成別的部署（例如部署逾時後已自動退回、或使用者又部署了一次）
  就放棄，只移除自己新建的 container，不碰其他的。
- 工作另有期限（`deadline`＝部署步驟的等待上限），排隊太久過了期限就直接放棄。
- 同一個應用的啟動與清理以 Redis 鎖（`<prefix>:lock:<應用代碼>`）排成一列。

**重啟與探測**（P7-h #60）：

- `ServiceDeployer.restart(ServiceRestartJob)`：Maintenance Agent 的白名單動作「重啟不健康的程式碼
  服務」（`restart_code_service`）派來的工作。同一把應用鎖；只重啟**標籤相符**（同應用、同環境、
  同服務、名稱相同）的既有 container，重啟後照部署的規則做健康檢查；結果寫 Redis，動作的驗證步驟
  輪詢它。不建立、不移除、不換 image。
- `ServiceDeployer.probe(ServiceProbeJob)`：觀察期與應用健康檢查（`jb_one_worker.observation`）
  每一輪派一份，對各應用目前版本的服務各打一次 health_path（不上鎖、不改任何 container），
  結果寫 Redis。排隊超過期限就放棄（呼叫端把沒有結果的服務當成「不明」，不算失敗）。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import Any, Literal

from jb_one_sandbox import (
    ContainerRuntime,
    ContainerRuntimeFactory,
    ContainerSpec,
    ContainerStartError,
    DockerContainerRuntime,
    HealthResult,
    SandboxUnavailableError,
    redact_secrets,
    service_base_url,
)
from jb_one_sandbox.containers import (
    CONTAINER_NAME_PATTERN,
    LABEL_APP,
    LABEL_CODE_SERVICE,
    LABEL_DIGEST,
    LABEL_ENVIRONMENT,
    LABEL_SERVICE,
    LABEL_VERSION,
)
from pydantic import BaseModel, Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis

from app.core.config import JWT_SECRET_MIN_LENGTH, ConfigurationError
from app.core.crypto import SecretCipher, SecretDecryptionError
from app.core.logging import get_logger

logger = get_logger(__name__)

RESULT_TTL_SECONDS = 24 * 3600
GENERATION_TTL_SECONDS = 7 * 24 * 3600
DEFAULT_REDIS_PREFIX = "jb-one:service-deploys"

START_FAILED = "SERVICE_START_FAILED"
HEALTH_FAILED = "SERVICE_HEALTH_CHECK_FAILED"
SECRETS_UNREADABLE = "SERVICE_SECRETS_UNREADABLE"
SUPERSEDED = "SERVICE_DEPLOY_SUPERSEDED"
EXPIRED = "SERVICE_DEPLOY_EXPIRED"
IMAGE_REJECTED = "SERVICE_IMAGE_REJECTED"
INTERNAL_ERROR = "INTERNAL_ERROR"
CONTAINER_NOT_FOUND = "SERVICE_CONTAINER_NOT_FOUND"
PROBE_CONCURRENCY = 8
PROBE_RESULT_TTL_SECONDS = 600

_IMAGE_RE = re.compile(r"^(?P<repo>[a-z0-9][a-z0-9.:/_-]*)@(?P<digest>sha256:[0-9a-f]{64})$")

ServiceEnvironment = Literal["test", "production"]


def result_key(prefix: str, job_id: str) -> str:
    return f"{prefix}:result:{job_id}"


def generation_key(prefix: str, app_code: str, environment: str = "test") -> str:
    """這個應用這個環境最近一次派出服務工作的部署 id（比它舊的工作一律放棄）。

    測試環境沿用 P4-f 的 key；正式環境另一把，兩個環境的部署不會互相取代。
    """
    if environment == "production":
        return f"{prefix}:latest:{app_code}:production"
    return f"{prefix}:latest:{app_code}"


def lock_key(prefix: str, app_code: str) -> str:
    return f"{prefix}:lock:{app_code}"


class ServiceDeployItem(BaseModel):
    name: str
    kind: str
    container_name: str = Field(pattern=CONTAINER_NAME_PATTERN)
    image: str = Field(description="以 digest 鎖定的完整參照 repository@sha256:...")
    image_digest: str
    port: int = Field(ge=1, le=65535)
    health_path: str = Field(pattern=r"^/[A-Za-z0-9/_.-]*$")
    env_ciphertext: str = Field(repr=False, description="環境變數 JSON 的 SecretCipher 密文")

    @model_validator(mode="after")
    def _image_locked_by_digest(self) -> ServiceDeployItem:
        match = _IMAGE_RE.fullmatch(self.image)
        if match is None or match.group("digest") != self.image_digest:
            raise ValueError("image 必須是 repository@sha256:<digest>，而且與 image_digest 相同")
        return self


class ServiceDeployJob(BaseModel):
    job_id: str
    deployment_id: str
    app_code: str
    app_version_id: str
    deadline: float = Field(description="epoch 秒；過了就放棄（部署步驟已經不等了）")
    services: list[ServiceDeployItem]
    environment: ServiceEnvironment = "test"
    health_retries: int = Field(default=1, ge=1, le=20, description="每個服務的健康檢查次數")
    health_timeout_seconds: float | None = Field(
        default=None,
        gt=0,
        le=1800,
        description="每次健康檢查的時限；None 用 CODE_SERVICE_HEALTH_TIMEOUT_SECONDS",
    )


class ServiceRestartJob(BaseModel):
    """重啟一個服務 container（P7-h #60）；名稱與標籤都要符合才會動手。"""

    job_id: str
    app_code: str = Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")
    environment: ServiceEnvironment = "production"
    service: str = Field(min_length=1, max_length=100)
    container_name: str = Field(pattern=CONTAINER_NAME_PATTERN)
    port: int = Field(ge=1, le=65535)
    health_path: str = Field(pattern=r"^/[A-Za-z0-9/_.-]*$")
    deadline: float = Field(description="epoch 秒；過了就放棄（動作的驗證已經不等了）")
    health_retries: int = Field(default=3, ge=1, le=20)
    health_timeout_seconds: float | None = Field(default=None, gt=0, le=1800)


class ServiceProbeTarget(BaseModel):
    app_code: str = Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")
    environment: ServiceEnvironment = "production"
    service: str = Field(min_length=1, max_length=100)
    container_name: str = Field(pattern=CONTAINER_NAME_PATTERN)
    port: int = Field(ge=1, le=65535)
    health_path: str = Field(pattern=r"^/[A-Za-z0-9/_.-]*$")

    @property
    def key(self) -> str:
        return probe_key(self.app_code, self.service)


class ServiceProbeJob(BaseModel):
    """一輪健康探測（P7-h #60）：每個目標打一次 health_path。"""

    job_id: str
    deadline: float = Field(description="epoch 秒；過了就放棄")
    timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    targets: list[ServiceProbeTarget] = Field(max_length=500)


def probe_key(app_code: str, service: str) -> str:
    """探測結果的鍵（`<應用代碼>/<服務>`）。"""
    return f"{app_code}/{service}"


class ServiceCleanupJob(BaseModel):
    deployment_id: str
    app_code: str
    keep: list[str] = Field(description="要保留的容器名稱（這個環境目前版本的服務）")
    environment: ServiceEnvironment = "test"


class ServiceDeploySettings(BaseSettings):
    """sandbox-worker 啟動服務 container 用的設定。"""

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    redis_url: str
    secrets_encryption_key: SecretStr = Field(description="解密服務環境變數的金鑰（與 api 同一把）")
    code_service_registry: str = Field(
        default="127.0.0.1:5001",
        pattern=r"^[a-z0-9][a-z0-9.:-]{0,100}$",
        description="只接受這個 registry 的 image（與建置推送的位址相同）",
    )
    code_service_network: str = Field(
        default="jb-one-code-services",
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,100}$",
        description="服務 container 唯一連接的 Docker 網路（compose 建立的 internal 網路）",
    )
    code_service_health_timeout_seconds: float = Field(default=60.0, gt=0, le=1800)
    code_service_memory_mb: int = Field(default=512, ge=64, le=32768)
    code_service_cpus: float = Field(default=1.0, gt=0, le=16)
    code_service_pids_limit: int = Field(default=256, ge=32, le=8192)
    code_service_lock_wait_seconds: float = Field(
        default=600.0, gt=0, le=7200, description="等同一個應用的其他服務工作結束的上限"
    )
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
    redis: Redis | None  # None：單元測試不接 Redis（不檢查世代、不上鎖）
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


def _failed(code: str, message: str, services: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"status": "failed", "error_code": code, "message": message, "services": services or {}}


class ServiceDeployer:
    # 正式環境健康檢查重試之間的間隔（秒；測試可改小）
    health_retry_interval_seconds = 1.0

    def __init__(self, resources: ServiceDeployResources) -> None:
        self._res = resources

    @property
    def _prefix(self) -> str:
        return self._res.settings.service_deploy_redis_key_prefix

    async def _superseded(
        self, app_code: str, deployment_id: str, environment: str = "test"
    ) -> bool:
        if self._res.redis is None:
            return False
        current = await self._res.redis.get(generation_key(self._prefix, app_code, environment))
        return current is not None and str(current) != deployment_id

    @asynccontextmanager
    async def _app_lock(self, app_code: str) -> AsyncIterator[None]:
        """同一個應用的啟動與清理排成一列。

        拿不到鎖就等，最多 `code_service_lock_wait_seconds`。
        """
        redis = self._res.redis
        if redis is None:
            yield
            return
        key, token = lock_key(self._prefix, app_code), uuid.uuid4().hex
        settings = self._res.settings
        ttl = int(
            settings.code_service_lock_wait_seconds
            + settings.code_service_health_timeout_seconds * 4
        )
        deadline = time.monotonic() + settings.code_service_lock_wait_seconds
        while not await redis.set(key, token, nx=True, ex=ttl):
            if time.monotonic() >= deadline:
                raise SandboxUnavailableError("同一個應用的其他服務工作還沒結束，這次沒有執行")
            await asyncio.sleep(1)
        try:
            yield
        finally:
            if await redis.get(key) == token:
                await redis.delete(key)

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
                LABEL_ENVIRONMENT: job.environment,
            },
            memory_bytes=s.code_service_memory_mb * 1024 * 1024,
            nano_cpus=int(s.code_service_cpus * 1_000_000_000),
            pids_limit=s.code_service_pids_limit,
        )

    def _image_allowed(self, item: ServiceDeployItem) -> bool:
        return item.image.startswith(f"{self._res.settings.code_service_registry}/")

    async def deploy(self, job: ServiceDeployJob) -> dict[str, Any]:
        async with self._app_lock(job.app_code):
            if time.time() > job.deadline:
                return _failed(EXPIRED, "排隊超過部署的等待上限，沒有啟動任何服務")
            if await self._superseded(job.app_code, job.deployment_id, job.environment):
                return _failed(SUPERSEDED, "這個應用已經有更新的部署，這次沒有啟動任何服務")
            created: list[str] = []
            try:
                result = await self._start_all(job, created)
                if result["status"] == "succeeded" and (
                    time.time() > job.deadline
                    or await self._superseded(job.app_code, job.deployment_id, job.environment)
                ):
                    result = _failed(
                        SUPERSEDED, "服務啟動完成時部署已經不再等待（逾時或有更新的部署）"
                    )
            except BaseException:
                await self._remove_all(created)
                raise
            if result["status"] != "succeeded":
                await self._remove_all(created)
            return result

    async def _remove_all(self, names: list[str]) -> None:
        for name in names:
            try:
                await self._res.runtime.remove(name)
            except Exception:
                logger.warning("service_container_remove_failed", container=name, exc_info=True)

    async def _start_all(self, job: ServiceDeployJob, created: list[str]) -> dict[str, Any]:
        runtime = self._res.runtime
        existing = {
            c.name: c
            for c in await runtime.list_containers(
                {LABEL_CODE_SERVICE: "1", LABEL_APP: job.app_code}
            )
        }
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
            if not self._image_allowed(item):
                failure = (IMAGE_REJECTED, f"{item.name} 的 image 不是內部 registry 的 image")
                services[item.name] = _entry(item, base_url, "start_failed", "image 來源不合格")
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
            health = await self._check_health(
                f"{base_url}{item.health_path}",
                retries=job.health_retries,
                timeout_seconds=job.health_timeout_seconds,
            )
            detail = redact_secrets(health.detail)
            if not health.ok:
                failure = (HEALTH_FAILED, f"{item.name} 健康檢查失敗：{detail}")
                services[item.name] = _entry(item, base_url, "unhealthy", detail)
                continue
            services[item.name] = _entry(item, base_url, "reused" if reuse else "healthy", detail)
        if failure is not None:
            return _failed(failure[0], failure[1], services)
        return {"status": "succeeded", "error_code": None, "message": None, "services": services}

    async def _check_health(
        self, url: str, *, retries: int, timeout_seconds: float | None
    ) -> HealthResult:
        """健康檢查：最多 `retries` 次，任一次成功就算通過。"""
        timeout = timeout_seconds or self._res.settings.code_service_health_timeout_seconds
        health = await self._res.runtime.check_health(url, timeout)
        for _ in range(retries - 1):
            if health.ok:
                break
            await asyncio.sleep(self.health_retry_interval_seconds)
            health = await self._res.runtime.check_health(url, timeout)
        return health

    async def restart(self, job: ServiceRestartJob) -> dict[str, Any]:
        """重啟標籤相符的既有 container 並做健康檢查（P7-h #60）。"""
        async with self._app_lock(job.app_code):
            if time.time() > job.deadline:
                return _failed(EXPIRED, "排隊超過動作的等待上限，沒有重啟")
            match = None
            for container in await self._res.runtime.list_containers(
                {LABEL_CODE_SERVICE: "1", LABEL_APP: job.app_code}
            ):
                labels = container.labels
                if (
                    container.name == job.container_name
                    and labels.get(LABEL_SERVICE) == job.service
                    and labels.get(LABEL_ENVIRONMENT, "test") == job.environment
                ):
                    match = container
                    break
            if match is None:
                return _failed(
                    CONTAINER_NOT_FOUND,
                    f"找不到 {job.service} 目前版本的 container（可能已被移除），沒有重啟",
                )
            try:
                await self._res.runtime.restart(match.name)
            except ContainerStartError as exc:
                return _failed(
                    START_FAILED, f"{job.service} 重啟失敗：{redact_secrets(exc.message)}"
                )
            base_url = service_base_url(match.name, job.port)
            health = await self._check_health(
                f"{base_url}{job.health_path}",
                retries=job.health_retries,
                timeout_seconds=job.health_timeout_seconds,
            )
            detail = redact_secrets(health.detail)
            entry = {"container": match.name, "status": "healthy" if health.ok else "unhealthy"}
            if not health.ok:
                return _failed(
                    HEALTH_FAILED,
                    f"{job.service} 已重啟但健康檢查沒通過：{detail}",
                    {job.service: {**entry, "detail": detail}},
                )
            return {
                "status": "succeeded",
                "error_code": None,
                "message": f"{job.service} 已重啟，健康檢查通過",
                "services": {job.service: {**entry, "detail": detail}},
            }

    async def probe(self, job: ServiceProbeJob) -> dict[str, Any]:
        """對每個目標打一次 health_path；不上鎖、不改任何 container（P7-h #60）。"""
        if time.time() > job.deadline:
            return {"status": "expired", "results": {}}
        limit = asyncio.Semaphore(PROBE_CONCURRENCY)

        async def one(target: ServiceProbeTarget) -> tuple[str, dict[str, Any]]:
            url = f"{service_base_url(target.container_name, target.port)}{target.health_path}"
            async with limit:
                try:
                    health = await self._res.runtime.check_health(url, job.timeout_seconds)
                except Exception as exc:
                    return target.key, {"ok": False, "detail": f"探測失敗（{type(exc).__name__}）"}
            return target.key, {"ok": health.ok, "detail": redact_secrets(health.detail)}

        pairs = await asyncio.gather(*(one(target) for target in job.targets))
        return {"status": "succeeded", "results": dict(pairs)}

    async def cleanup(self, job: ServiceCleanupJob) -> list[str]:
        """移除同應用、同環境不在 `keep` 裡的服務 container；部署已經不是最新的就什麼都不做。"""
        async with self._app_lock(job.app_code):
            if await self._superseded(job.app_code, job.deployment_id, job.environment):
                return []
            keep = set(job.keep)
            removed: list[str] = []
            for container in await self._res.runtime.list_containers(
                {LABEL_CODE_SERVICE: "1", LABEL_APP: job.app_code}
            ):
                # 沒有環境標籤的是 P5-e1 之前建立的測試環境 container
                if container.labels.get(LABEL_ENVIRONMENT, "test") != job.environment:
                    continue
                if container.name not in keep:
                    await self._res.runtime.remove(container.name)
                    removed.append(container.name)
            return sorted(removed)


async def run_service_deploy(payload: dict[str, Any]) -> str:
    """sandbox 佇列的入口：執行一份工作並把結果寫進 Redis；回傳 succeeded／failed。"""
    job = ServiceDeployJob.model_validate(payload)
    async with open_service_deploy_resources() as resources:
        try:
            result = await ServiceDeployer(resources).deploy(job)
        except SandboxUnavailableError as exc:
            result = _failed(exc.code, exc.message)
        except Exception as exc:
            logger.exception("service_deploy_unexpected_error", deployment_id=job.deployment_id)
            result = _failed(INTERNAL_ERROR, f"啟動服務時發生未預期的錯誤（{type(exc).__name__}）")
        assert resources.redis is not None  # noqa: S101 - 正式資源一定有 Redis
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


async def run_service_cleanup(payload: dict[str, Any]) -> list[str]:
    """sandbox 佇列的入口：部署成功、測試環境已切換後，移除舊版的服務 container。"""
    job = ServiceCleanupJob.model_validate(payload)
    async with open_service_deploy_resources() as resources:
        removed = await ServiceDeployer(resources).cleanup(job)
        logger.info(
            "service_cleanup_finished", deployment_id=job.deployment_id, removed=len(removed)
        )
        return removed


async def _store(
    resources: ServiceDeployResources,
    job_id: str,
    result: dict[str, Any],
    ttl: int = RESULT_TTL_SECONDS,
) -> None:
    assert resources.redis is not None  # noqa: S101 - 正式資源一定有 Redis
    key = result_key(resources.settings.service_deploy_redis_key_prefix, job_id)
    await resources.redis.set(key, json.dumps(result, ensure_ascii=False), ex=ttl)


async def run_service_restart(payload: dict[str, Any]) -> str:
    """sandbox 佇列的入口：重啟一個服務 container（白名單動作，P7-h #60）並把結果寫進 Redis。"""
    job = ServiceRestartJob.model_validate(payload)
    async with open_service_deploy_resources() as resources:
        try:
            result = await ServiceDeployer(resources).restart(job)
        except SandboxUnavailableError as exc:
            result = _failed(exc.code, exc.message)
        except Exception as exc:
            logger.exception("service_restart_unexpected_error", app_code=job.app_code)
            result = _failed(INTERNAL_ERROR, f"重啟服務時發生未預期的錯誤（{type(exc).__name__}）")
        await _store(resources, job.job_id, result)
        logger.info(
            "service_restart_finished",
            app_code=job.app_code,
            service=job.service,
            environment=job.environment,
            status=result["status"],
            error_code=result.get("error_code"),
        )
        return str(result["status"])


async def run_service_probe(payload: dict[str, Any]) -> str:
    """sandbox 佇列的入口：一輪服務健康探測（觀察期與應用健康檢查，P7-h #60）。"""
    job = ServiceProbeJob.model_validate(payload)
    async with open_service_deploy_resources() as resources:
        try:
            result = await ServiceDeployer(resources).probe(job)
        except Exception as exc:
            logger.exception("service_probe_unexpected_error")
            result = {"status": "failed", "error": type(exc).__name__, "results": {}}
        # 每分鐘一份，只有這一輪用得到：短 TTL，不在 Redis 累積
        await _store(resources, job.job_id, result, ttl=PROBE_RESULT_TTL_SECONDS)
        return str(result["status"])
