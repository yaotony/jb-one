"""runtime 的 FastAPI 應用程式工廠。

啟動方式：`uvicorn jb_one_runtime.main:create_app --factory --port 8001`。
engine 與 Redis client 在 `create_app` 建立（不連線），測試可以不跑 lifespan 直接用
`httpx.ASGITransport`；lifespan 才啟動背景任務：訂閱 Redis 失效通知、簽核逾期提醒
（`approvals/overdue.py`，`APPROVAL_OVERDUE_HOURS` 為 0 時不啟動），以及 API 金鑰呼叫紀錄的批次寫入
（`api_keys/call_log.py`；沒跑 lifespan 的測試用 `app.state.api_call_log.flush()` 手動寫入）。
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis

from jb_one_runtime.api import approvals, apps, directory, health, internal, records, reports
from jb_one_runtime.api.environment import APP_PREFIXES, environment_dependency
from jb_one_runtime.api_keys.call_log import ApiCallLog, ApiCallLogMiddleware
from jb_one_runtime.approvals.overdue import run_overdue_loop
from jb_one_runtime.cache import AppCache, DslCache, InvalidationSubscriber
from jb_one_runtime.db import create_admin_engine, create_runtime_engine
from jb_one_runtime.errors import register_exception_handlers
from jb_one_runtime.logging import configure_logging, get_logger
from jb_one_runtime.qa.dispatch import QA_PREFIX
from jb_one_runtime.qa.state import qa_environment
from jb_one_runtime.request_context import REQUEST_ID_HEADER, RequestContextMiddleware
from jb_one_runtime.settings import RuntimeSettings, load_runtime_settings

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: RuntimeSettings = app.state.settings
    logger.info("runtime_startup", environment=settings.app_env, version=settings.app_version)
    if settings.internal_secret_value is None:
        logger.warning(
            "runtime_internal_secret_not_set",
            reason="RUNTIME_INTERNAL_SECRET 未設定，內部介面（部署、重設測試資料）一律 401",
        )
    subscriber = InvalidationSubscriber(settings.redis_url, app.state.app_cache)
    subscriber.start()
    stop = asyncio.Event()
    overdue: asyncio.Task[None] | None = None
    if settings.approval_overdue_hours > 0:
        overdue = asyncio.create_task(
            run_overdue_loop(
                app.state.runtime_engine,
                app.state.dsl_cache,
                overdue_hours=settings.approval_overdue_hours,
                interval_seconds=settings.approval_overdue_scan_interval_seconds,
                stop=stop,
            ),
            name="approval-overdue",
        )
    call_log: ApiCallLog = app.state.api_call_log
    call_writer = asyncio.create_task(call_log.run(stop), name="api-call-log")
    try:
        yield
    finally:
        stop.set()
        with contextlib.suppress(Exception):
            await call_writer  # 結束前把佇列裡的呼叫紀錄寫完
        if overdue is not None:
            overdue.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await overdue
        await subscriber.stop()
        await app.state.redis.aclose()
        await app.state.runtime_engine.dispose()
        await app.state.admin_engine.dispose()
        logger.info("runtime_shutdown")


def create_app(settings: RuntimeSettings | None = None) -> FastAPI:
    settings = settings or load_runtime_settings()
    configure_logging(settings.log_level)

    is_production = settings.app_env == "production"
    app = FastAPI(
        title="AI Enterprise Builder Metadata Runtime",
        version=settings.app_version,
        lifespan=lifespan,
        docs_url=None if is_production else "/docs",
        redoc_url=None,
        openapi_url=None if is_production else "/openapi.json",
    )

    timeout = settings.health_check_timeout_seconds
    app.state.settings = settings
    app.state.runtime_engine = create_runtime_engine(
        settings.runtime_database_url,
        connect_timeout=timeout,
        pool_size=settings.runtime_database_pool_size,
        max_overflow=settings.runtime_database_max_overflow,
    )
    app.state.admin_engine = create_admin_engine(
        settings.runtime_admin_database_url,
        connect_timeout=timeout,
        pool_size=settings.runtime_admin_pool_size,
    )
    app.state.redis = Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=timeout,
        socket_timeout=timeout,
    )
    app.state.app_cache = AppCache(settings.runtime_app_cache_ttl_seconds)
    app.state.dsl_cache = DslCache()
    app.state.api_call_log = ApiCallLog(app.state.runtime_engine)

    register_exception_handlers(app)
    # 後加的 middleware 在外層：RequestContext 包住 CORS，preflight 回應也帶 X-Request-ID。
    # runtime 只用 Authorization header（沒有 cookie），所以不開 allow_credentials。
    # 最內層記 API 金鑰的呼叫紀錄（讀得到 RequestContext 放進 scope 的 request_id）。
    app.add_middleware(ApiCallLogMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", REQUEST_ID_HEADER],
        # 報表匯出（P6-e #66）：前端要讀檔名與筆數
        expose_headers=[
            REQUEST_ID_HEADER,
            "Content-Disposition",
            "X-Report-Rows",
            "X-Report-Truncated",
        ],
        max_age=600,
    )
    app.add_middleware(RequestContextMiddleware)

    app.include_router(health.router)
    # 應用的對外 API：同一組路由掛在正式、測試與（即將移除的）舊前綴底下，環境由前綴決定
    for prefix, environment, deprecated in APP_PREFIXES:
        for router in (
            apps.router,
            records.router,
            approvals.router,
            directory.router,
            reports.router,
        ):
            app.include_router(
                router,
                prefix=prefix,
                dependencies=[Depends(environment_dependency(environment))],
                deprecated=deprecated or None,
            )
    app.include_router(internal.router)
    app.state.qa_app = _create_qa_app(app)
    app.state.qa_identities = OrderedDict()
    return app


def _create_qa_app(app: FastAPI) -> FastAPI:
    """內部的 QA 子應用（P5-b1 #75）：和對外 API 同一組 router，**不掛在任何 HTTP 路徑上**。

    只由 `POST /runtime/internal/qa/{code}/execute` 以 ASGI 子請求呼叫（`qa.dispatch`），
    共用主應用的 state（engine、Redis、快取）。每個路由都要求 scope 裡有 QA 狀態，否則 404。
    """
    qa_app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    qa_app.state = app.state
    register_exception_handlers(qa_app)
    for router in (apps.router, records.router, approvals.router, directory.router):
        qa_app.include_router(router, prefix=QA_PREFIX, dependencies=[Depends(qa_environment)])
    return qa_app
