"""健康檢查端點。放在根路徑，不屬於 /api/v1。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app import __version__
from app.core.config import Settings
from app.core.errors import error_response
from app.schemas.health import DependencyCheck, HealthData, LiveData, ReadyData
from app.schemas.response import ErrorResponse, SuccessResponse
from app.services.health import check_dependencies

router = APIRouter(prefix="/health", tags=["health"])


async def _run_checks(request: Request) -> list[DependencyCheck]:
    state = request.app.state
    return await check_dependencies(
        state.database, state.redis, state.settings.readiness_timeout_seconds
    )


Checks = Annotated[list[DependencyCheck], Depends(_run_checks)]


def _unavailable(checks: list[DependencyCheck]) -> JSONResponse | None:
    if all(check.status == "ok" for check in checks):
        return None
    return error_response(
        503,
        "SERVICE_UNAVAILABLE",
        "One or more dependencies are unavailable",
        [check.model_dump() for check in checks],
    )


@router.get("/live")
async def live() -> SuccessResponse[LiveData]:
    """只回報程序存活，不碰任何外部依賴。"""
    return SuccessResponse(data=LiveData())


@router.get(
    "/ready",
    response_model=SuccessResponse[ReadyData],
    responses={503: {"model": ErrorResponse}},
)
async def ready(checks: Checks) -> SuccessResponse[ReadyData] | JSONResponse:
    """實際連線 PostgreSQL 與 Redis，任一失敗回 503。"""
    return _unavailable(checks) or SuccessResponse(data=ReadyData(checks=checks))


@router.get(
    "",
    response_model=SuccessResponse[HealthData],
    responses={503: {"model": ErrorResponse}},
)
async def health(request: Request, checks: Checks) -> SuccessResponse[HealthData] | JSONResponse:
    """等同 ready，另附版本與環境名稱。"""
    settings: Settings = request.app.state.settings
    return _unavailable(checks) or SuccessResponse(
        data=HealthData(checks=checks, version=__version__, environment=settings.app_env)
    )
