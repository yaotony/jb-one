"""健康檢查端點：/health、/health/live、/health/ready。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.core.config import Settings
from app.core.responses import error_response
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.health import DependencyCheck, HealthStatus, LiveStatus, ReadyStatus
from app.services.health import check_dependencies

router = APIRouter(prefix="/health", tags=["health"])

_UNAVAILABLE: dict[int | str, dict[str, Any]] = {
    503: {"model": ErrorResponse, "description": "有依賴服務不可用"}
}


async def _checks(request: Request) -> list[DependencyCheck]:
    settings: Settings = request.app.state.settings
    return await check_dependencies(
        request.app.state.db_engine,
        request.app.state.redis,
        settings.health_check_timeout_seconds,
    )


def _not_ready(checks: list[DependencyCheck]) -> JSONResponse | None:
    failed = [check.name for check in checks if check.status != "ok"]
    if not failed:
        return None
    return error_response(
        503,
        ErrorCode.SERVICE_UNAVAILABLE,
        "依賴服務不可用：" + ", ".join(failed),
        details=[check.model_dump(mode="json") for check in checks],
    )


@router.get("/live", response_model=SuccessResponse[LiveStatus])
async def live() -> SuccessResponse[LiveStatus]:
    """程序存活檢查：不碰任何外部依賴，永遠 200。"""
    return SuccessResponse(data=LiveStatus())


@router.get("/ready", response_model=SuccessResponse[ReadyStatus], responses=_UNAVAILABLE)
async def ready(request: Request) -> SuccessResponse[ReadyStatus] | JSONResponse:
    """就緒檢查：PostgreSQL 與 Redis 都可用才 200，否則 503 並列出每一項結果。"""
    checks = await _checks(request)
    failure = _not_ready(checks)
    if failure is not None:
        return failure
    return SuccessResponse(data=ReadyStatus(checks=checks))


@router.get("", response_model=SuccessResponse[HealthStatus], responses=_UNAVAILABLE)
async def health(request: Request) -> SuccessResponse[HealthStatus] | JSONResponse:
    """整體狀態：等同 /health/ready，另附版本與環境名稱。"""
    settings: Settings = request.app.state.settings
    checks = await _checks(request)
    failure = _not_ready(checks)
    if failure is not None:
        return failure
    return SuccessResponse(
        data=HealthStatus(
            checks=checks,
            version=settings.app_version,
            environment=settings.app_env,
        )
    )
