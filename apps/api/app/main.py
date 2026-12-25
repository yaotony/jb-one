"""FastAPI 應用程式。啟動方式：uvicorn --factory app.main:create_app"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import __version__
from app.api.health import router as health_router
from app.core.config import Settings
from app.core.database import Database
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging
from app.core.redis import RedisManager
from app.middleware.request_context import RequestContextMiddleware


def create_app(settings: Settings | None = None) -> FastAPI:
    """組裝應用程式。設定不合法時直接拋錯，不會啟動。

    這裡刻意不執行 migration；migration 只由獨立指令執行。
    """
    settings = settings or Settings()
    configure_logging(settings.log_level)

    database = Database(settings)
    redis = RedisManager(settings.redis_url.get_secret_value())

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await redis.close()
            await database.close()

    app = FastAPI(title="AI Enterprise Builder API", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.database = database
    app.state.redis = redis

    register_error_handlers(app)
    app.add_middleware(RequestContextMiddleware)
    app.include_router(health_router)
    return app
