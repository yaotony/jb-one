"""sandbox-worker 的設定與每次建置的資源（P4-c #51）。

sandbox-worker 是平台內唯一掛 Docker socket 的程序，所以憑證範圍刻意縮到最小（docs/SECURITY.md）：
- 有：`DATABASE_URL`（寫建置狀態）、`REDIS_URL`（佇列、併發名額、SSE）、`SECRETS_ENCRYPTION_KEY`
  （解密「只限這個 repo」的 Agent token）、`GITEA_URL`。
- 沒有：`GITEA_ADMIN_TOKEN`、`JWT_SECRET`、`SERVICE_SIGNING_SECRET`、`ANTHROPIC_API_KEY`。
  這些設定類別裡根本沒有對應欄位，compose 也不傳。

Gitea 一律用該應用 repo 的 Agent token 連線（`GitFactory`），讀程式碼與回報狀態檢查都只限那個 repo。
測試用 `override_build_runtime(...)` 換掉設定、Git client 與 Sandbox runner（假實作）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass

from jb_one_git import DEFAULT_STATUS_CONTEXT, GitClient, GiteaClient, GiteaSettings
from jb_one_sandbox import (
    DockerSandboxRunner,
    RunnerFactory,
    SandboxSettings,
    SandboxUnavailableError,
    load_sandbox_settings,
)
from pydantic import Field, SecretStr, ValidationError, field_validator
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.build_settings import BuildLogSettings
from app.core.config import JWT_SECRET_MIN_LENGTH, ConfigurationError, DatabaseSettings
from app.core.crypto import SecretCipher
from app.core.database import create_engine, create_session_factory


class BuildWorkerSettings(DatabaseSettings, BuildLogSettings):
    redis_url: str = Field(description="Redis：Celery broker、併發名額、SSE pub/sub")
    secrets_encryption_key: SecretStr = Field(
        description="解密應用 repo Agent token 的金鑰（與 api 同一把）"
    )
    gitea_url: str | None = Field(
        default=None, description="Gitea 內部位址，例如 http://gitea:3000"
    )
    gitea_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    gitea_required_status_context: str = Field(
        default=DEFAULT_STATUS_CONTEXT, min_length=1, max_length=255
    )
    sandbox_max_concurrent_builds: int = Field(
        default=2, ge=1, le=64, description="全平台同時執行的建置上限，超過的排隊"
    )
    build_redis_key_prefix: str = Field(default="jb-one:builds")
    # 合併後的正式 image（P4-f #54）推到內部 registry：
    # `<CODE_SERVICE_REGISTRY>/<CODE_SERVICE_REPOSITORY_PREFIX>/<應用代碼>/<服務>@sha256:...`。
    # 推送與部署時拉取的都是主機的 Docker daemon，所以位址要是主機連得到的
    # （開發預設 127.0.0.1:5001）
    code_service_registry: str = Field(
        default="127.0.0.1:5001", pattern=r"^[a-z0-9][a-z0-9.:-]{0,100}$"
    )
    code_service_repository_prefix: str = Field(
        default="jb-one-apps", pattern=r"^[a-z0-9][a-z0-9._/-]{0,60}$"
    )
    log_level: str = "INFO"

    @field_validator("redis_url")
    @classmethod
    def _require_redis_scheme(cls, value: str) -> str:
        if not value.startswith(("redis://", "rediss://")):
            raise ValueError("必須以 redis:// 或 rediss:// 開頭")
        return value

    @field_validator("secrets_encryption_key")
    @classmethod
    def _key_length(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < JWT_SECRET_MIN_LENGTH:
            raise ValueError(f"長度至少 {JWT_SECRET_MIN_LENGTH} 字元")
        return value

    @field_validator("gitea_url", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value


def load_build_worker_settings() -> BuildWorkerSettings:
    try:
        return BuildWorkerSettings()
    except ValidationError as exc:
        names = sorted({".".join(str(p) for p in e["loc"]).upper() for e in exc.errors()})
        raise ConfigurationError("sandbox-worker 設定缺少或格式錯誤：" + ", ".join(names)) from None


GitFactory = Callable[[str], GitClient]


def default_git_factory(settings: BuildWorkerSettings) -> GitFactory:
    """用 Agent token 建 Gitea client。

    GiteaClient 只把 token 放在 header；欄位名稱沿用 `gitea_admin_token`，但值是 Agent token。
    """

    def make(agent_token: str) -> GitClient:
        if settings.gitea_url is None:
            raise SandboxUnavailableError("sandbox-worker 尚未設定 GITEA_URL，無法讀取應用 repo")
        return GiteaClient(
            GiteaSettings(
                gitea_url=settings.gitea_url,
                gitea_admin_token=SecretStr(agent_token),
                gitea_timeout_seconds=settings.gitea_timeout_seconds,
            )
        )

    return make


def default_runner_factory(sandbox: SandboxSettings) -> RunnerFactory:
    return lambda git, log: DockerSandboxRunner(git, log, settings=sandbox)


@dataclass
class _Overrides:
    settings: BuildWorkerSettings | None = None
    sandbox: SandboxSettings | None = None
    git_factory: GitFactory | None = None
    runner_factory: RunnerFactory | None = None


_overrides = _Overrides()


@contextmanager
def override_build_runtime(
    *,
    settings: BuildWorkerSettings | None = None,
    sandbox: SandboxSettings | None = None,
    git_factory: GitFactory | None = None,
    runner_factory: RunnerFactory | None = None,
) -> Iterator[None]:
    """測試用：在 with 區塊內換掉設定、Git client（例如 FakeGitClient）與 Sandbox runner。"""
    previous = _Overrides(
        _overrides.settings, _overrides.sandbox, _overrides.git_factory, _overrides.runner_factory
    )
    _overrides.settings = settings
    _overrides.sandbox = sandbox
    _overrides.git_factory = git_factory
    _overrides.runner_factory = runner_factory
    try:
        yield
    finally:
        _overrides.settings = previous.settings
        _overrides.sandbox = previous.sandbox
        _overrides.git_factory = previous.git_factory
        _overrides.runner_factory = previous.runner_factory


@dataclass
class BuildResources:
    settings: BuildWorkerSettings
    sandbox: SandboxSettings
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    redis: Redis
    cipher: SecretCipher
    git_factory: GitFactory
    runner_factory: RunnerFactory

    @property
    def running_key(self) -> str:
        return f"{self.settings.build_redis_key_prefix}:running"

    @property
    def waiting_key(self) -> str:
        return f"{self.settings.build_redis_key_prefix}:waiting"

    @property
    def slot_ttl_seconds(self) -> int:
        s = self.sandbox
        return s.sandbox_build_timeout_seconds + 2 * s.sandbox_check_timeout_seconds + 300


@asynccontextmanager
async def open_build_resources() -> AsyncIterator[BuildResources]:
    settings = _overrides.settings or load_build_worker_settings()
    sandbox = _overrides.sandbox or load_sandbox_settings()
    engine = create_engine(settings.database_url)
    factory = create_session_factory(engine)
    redis: Redis = Redis.from_url(settings.redis_url, decode_responses=True)
    try:
        yield BuildResources(
            settings=settings,
            sandbox=sandbox,
            engine=engine,
            session_factory=factory,
            redis=redis,
            cipher=SecretCipher(settings.secrets_encryption_key.get_secret_value()),
            git_factory=_overrides.git_factory or default_git_factory(settings),
            runner_factory=_overrides.runner_factory or default_runner_factory(sandbox),
        )
    finally:
        await redis.aclose()
        await engine.dispose()
