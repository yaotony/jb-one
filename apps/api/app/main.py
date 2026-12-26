"""FastAPI 應用程式工廠。

啟動方式：`uvicorn app.main:create_app --factory`。
啟動流程只讀取設定、建立連線物件，不執行任何 migration。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import health, metrics
from app.api.v1 import router as v1_router
from app.core.build_settings import BuildLogSettings, load_build_log_settings
from app.core.config import ConfigurationError, Settings, load_settings
from app.core.crypto import SecretCipher
from app.core.database import create_engine, create_session_factory
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.metrics import MetricsAccess
from app.core.ops_config import OpsConfig, load_ops_config
from app.core.redis import RedisManager
from app.middleware.request_context import REQUEST_ID_HEADER, RequestContextMiddleware
from app.services.integration_crypto import build_cipher
from app.services.integration_probe import ConnectionProber
from app.services.llm_calls import SqlCallLogStore
from app.services.oidc import EntraProvider, OidcProvider
from app.services.ops_clients import build_ops_clients
from jb_one_git import (
    GitConfigurationError,
    GiteaSettings,
    build_git_client,
    load_gitea_settings,
)
from jb_one_llm import (
    AIGateway,
    GatewayConfigurationError,
    GatewaySettings,
    RedisStateStore,
    build_gateway,
    load_gateway_settings,
)

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    logger.info("app_startup", environment=settings.app_env, version=settings.app_version)
    try:
        yield
    finally:
        gateway: AIGateway = app.state.ai_gateway
        anthropic_provider = gateway.provider("anthropic")
        aclose = getattr(anthropic_provider, "aclose", None)
        if aclose is not None:
            await aclose()
        if app.state.git_client is not None:
            await app.state.git_client.aclose()
        n8n_client = getattr(app.state, "n8n_client", None)
        if n8n_client is not None:
            await n8n_client.aclose()
        await app.state.redis.close()
        await app.state.db_engine.dispose()
        logger.info("app_shutdown")


def create_app(
    settings: Settings | None = None,
    gateway_settings: GatewaySettings | None = None,
    gitea_settings: GiteaSettings | None = None,
    build_settings: BuildLogSettings | None = None,
    ops_config: OpsConfig | None = None,
) -> FastAPI:
    settings = settings or load_settings()
    ops_config = ops_config or load_ops_config()
    if gateway_settings is None:
        try:
            gateway_settings = load_gateway_settings()
        except GatewayConfigurationError as exc:
            raise ConfigurationError(str(exc)) from None
    if gitea_settings is None:
        try:
            gitea_settings = load_gitea_settings()
        except GitConfigurationError as exc:
            raise ConfigurationError(str(exc)) from None
    configure_logging(settings.log_level)

    is_production = settings.app_env == "production"
    app = FastAPI(
        title="AI Enterprise Builder API",
        version=settings.app_version,
        lifespan=lifespan,
        docs_url=None if is_production else "/docs",
        redoc_url=None,
        openapi_url=None if is_production else "/openapi.json",
    )

    app.state.settings = settings
    app.state.db_engine = create_engine(
        settings.database_url,
        connect_timeout=settings.health_check_timeout_seconds,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
    )
    app.state.session_factory = create_session_factory(app.state.db_engine)
    app.state.redis = RedisManager(
        settings.redis_url, socket_timeout=settings.health_check_timeout_seconds
    )
    # SSO 未啟用時為 None（端點回 404）；測試可改成本機簽發 ID Token 的假 provider。
    oidc_provider: OidcProvider | None = (
        EntraProvider(settings, app.state.redis) if settings.sso_enabled else None
    )
    app.state.oidc_provider = oidc_provider
    # AI Gateway（ADR-0004、0014）：API key 只在 GatewaySettings 讀取；
    # 測試用 `app.state.ai_gateway.set_provider(FakeProvider(...))` 注入假 Provider。
    app.state.ai_gateway = build_gateway(
        gateway_settings,
        state=RedisStateStore(app.state.redis.client),
        call_log=SqlCallLogStore(app.state.session_factory),
    )
    # 外部連線（#61）：沒設定加密金鑰時為 None（development／test；integrations API 回 503）。
    # 測試用 `app.state.integration_prober = ConnectionProber(settings, resolver=..., ...)` 換假的。
    app.state.credential_cipher = build_cipher(settings)
    if app.state.credential_cipher is None:
        logger.warning(
            "integrations_not_configured",
            hint="設定 INTEGRATIONS_ENCRYPTION_KEY（base64 32 bytes）後外部連線管理才可使用",
        )
    app.state.integration_prober = ConnectionProber(settings)

    # 內部 Gitea（ADR-0006）：GITEA_URL／GITEA_ADMIN_TOKEN 未設定時為 None（應用 repo 記為待重試）；
    # 測試用 `app.state.git_client = FakeGitClient()` 注入假實作（jb_one_git.testing）。
    app.state.gitea_settings = gitea_settings
    app.state.git_client = build_git_client(gitea_settings)
    # 加密平台內秘密（應用 repo 的 Agent token），金鑰來自 SECRETS_ENCRYPTION_KEY
    app.state.secret_cipher = SecretCipher(settings.secrets_encryption_key_value)

    # 程式碼服務建置日誌（P4-c #51）：sandbox-worker 寫、api 只讀（compose volume `build-logs`）
    app.state.build_settings = build_settings or load_build_log_settings()

    # 程式碼服務代理（#49）的 httpx transport；None 表示真的連線，測試注入 httpx.MockTransport
    app.state.service_proxy_transport = None
    # 呼叫 runtime 內部介面（重設測試資料，#82）的 httpx transport；None 表示真的連線，
    # 測試改成 httpx.ASGITransport 指向 runtime app
    app.state.runtime_transport = None
    # Prometheus 指標端點的存取規則（來源網段＋bearer token，#45）；不連 Prometheus。
    app.state.metrics_access = MetricsAccess.from_settings(settings)
    if not app.state.metrics_access.enabled:
        logger.info("metrics_endpoint_disabled", reason="METRICS_TOKEN 未設定，/metrics 一律 403")

    # 異常紀錄與告警（#48）：webhook 密鑰、Prometheus／Alertmanager 查詢介面（測試換成
    # `app.services.ops_testing` 的假實作）；不在啟動時連線，監控元件停掉不影響平台。
    app.state.ops_config = ops_config
    app.state.ops_clients = build_ops_clients(ops_config)

    register_exception_handlers(app)
    # 後加的 middleware 在外層：RequestContext 包住 CORS，preflight 回應也帶 X-Request-ID。
    # refresh token 走 httpOnly cookie，所以要 allow_credentials（origin 不可用 *）。
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", REQUEST_ID_HEADER],
        expose_headers=[REQUEST_ID_HEADER, "Retry-After"],
        max_age=600,
    )
    app.add_middleware(RequestContextMiddleware)

    app.include_router(health.router)
    app.include_router(metrics.router)
    app.include_router(v1_router)
    return app
