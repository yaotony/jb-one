"""FastAPI 應用程式工廠。

啟動方式：`uvicorn app.main:create_app --factory`。
啟動流程只讀取設定、建立連線物件，不執行任何 migration。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import health
from app.api.v1 import router as v1_router
from app.core.config import Settings, load_settings
from app.core.database import create_engine, create_session_factory
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.redis import RedisManager
from app.middleware.request_context import REQUEST_ID_HEADER, RequestContextMiddleware
from app.services.oidc import EntraProvider, OidcProvider

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    logger.info("app_startup", environment=settings.app_env, version=settings.app_version)
    try:
        yield
    finally:
        await app.state.redis.close()
        await app.state.db_engine.dispose()
        logger.info("app_shutdown")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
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
        settings.database_url, connect_timeout=settings.health_check_timeout_seconds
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
    app.include_router(v1_router)
    return app
