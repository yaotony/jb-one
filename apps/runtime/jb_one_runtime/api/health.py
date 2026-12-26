"""健康檢查：`/runtime/health/live`、`/runtime/health/ready`。

ready 檢查三項：`database`（runtime 角色，且不可是 superuser）、`database_admin`
（runtime_admin 能連線）、`redis`。任何一項失敗回 503，並在 details 列出每一項。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from jb_one_runtime.errors import ErrorCode
from jb_one_runtime.logging import get_logger
from jb_one_runtime.responses import ErrorResponse, SuccessResponse, error_response
from jb_one_runtime.settings import RuntimeSettings

logger = get_logger(__name__)

router = APIRouter(prefix="/runtime/health", tags=["health"])

_UNAVAILABLE: dict[int | str, dict[str, Any]] = {
    503: {"model": ErrorResponse, "description": "有依賴服務不可用"}
}

CheckName = Literal["database", "database_admin", "redis"]


class DependencyCheck(BaseModel):
    name: CheckName
    status: Literal["ok", "error"]
    latency_ms: float | None = None
    error: str | None = None


class LiveStatus(BaseModel):
    status: Literal["ok"] = "ok"


class ReadyStatus(BaseModel):
    status: Literal["ready"] = "ready"
    checks: list[DependencyCheck]


class _SuperuserConnectionError(Exception):
    """runtime 角色不可用 superuser 連線。"""


async def _check_runtime_role(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT current_user AS name, rolsuper FROM pg_roles "
                    "WHERE rolname = current_user"
                )
            )
        ).one()
    if row.rolsuper:
        raise _SuperuserConnectionError("runtime 不可用 superuser 連線")


async def _check_admin(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))


async def _run_check(
    name: CheckName, probe: Callable[[], Awaitable[object]], timeout_seconds: float
) -> DependencyCheck:
    started = time.perf_counter()
    try:
        async with asyncio.timeout(timeout_seconds):
            await probe()
    except _SuperuserConnectionError as exc:
        return DependencyCheck(name=name, status="error", error=str(exc))
    except Exception as exc:
        # 只回報例外類別，不回傳例外訊息：訊息可能含主機位址或連線字串。
        logger.warning("dependency_check_failed", check=name, error_type=type(exc).__name__)
        return DependencyCheck(name=name, status="error", error=type(exc).__name__)
    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    return DependencyCheck(name=name, status="ok", latency_ms=latency_ms)


@router.get("/live", response_model=SuccessResponse[LiveStatus])
async def live() -> SuccessResponse[LiveStatus]:
    """程序存活檢查：不碰任何外部依賴，永遠 200。"""
    return SuccessResponse(data=LiveStatus())


@router.get("/ready", response_model=SuccessResponse[ReadyStatus], responses=_UNAVAILABLE)
async def ready(request: Request) -> SuccessResponse[ReadyStatus] | JSONResponse:
    """就緒檢查：兩個資料庫連線與 Redis 都可用才 200，否則 503 並列出每一項結果。"""
    settings: RuntimeSettings = request.app.state.settings
    runtime_engine: AsyncEngine = request.app.state.runtime_engine
    admin_engine: AsyncEngine = request.app.state.admin_engine
    redis: Redis = request.app.state.redis
    timeout = settings.health_check_timeout_seconds
    checks = list(
        await asyncio.gather(
            _run_check("database", lambda: _check_runtime_role(runtime_engine), timeout),
            _run_check("database_admin", lambda: _check_admin(admin_engine), timeout),
            _run_check("redis", redis.ping, timeout),
        )
    )
    failed = [check for check in checks if check.status != "ok"]
    if failed:
        return error_response(
            503,
            ErrorCode.SERVICE_UNAVAILABLE,
            "依賴服務不可用：" + ", ".join(check.name for check in failed),
            details=[check.model_dump(mode="json") for check in checks],
        )
    return SuccessResponse(data=ReadyStatus(checks=checks))
