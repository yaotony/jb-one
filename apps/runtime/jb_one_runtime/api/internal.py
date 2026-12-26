"""內部介面 `/runtime/internal/*`：只給平台後端呼叫（部署由 worker、重設測試資料由 api）。

所有端點都檢查 `Authorization: Bearer <RUNTIME_INTERNAL_SECRET>`（`hmac.compare_digest` 比對）：
沒帶、不符、或 runtime 沒有設定密鑰一律 401（使用者的登入 token 也是 401）。
**反向代理不可轉送 `/runtime/internal/*` 到公網**（docs/SECURITY.md）。
"""

from __future__ import annotations

import hmac
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncEngine

from jb_one_runtime.approvals import inbox
from jb_one_runtime.contracts import DeployRequest, DeployResult, ResetResult
from jb_one_runtime.ddl.deployer import deploy
from jb_one_runtime.ddl.reset import reset_test_data
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.logging import get_logger
from jb_one_runtime.responses import ErrorResponse, SuccessResponse
from jb_one_runtime.settings import RuntimeSettings

logger = get_logger(__name__)


def require_internal_secret(request: Request) -> None:
    settings: RuntimeSettings = request.app.state.settings
    expected = settings.internal_secret_value
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    provided = token.strip() if scheme.lower() == "bearer" else ""
    if (
        expected is None
        or not provided
        or not hmac.compare_digest(provided.encode(), expected.encode())
    ):
        raise RuntimeAppError(
            401,
            ErrorCode.UNAUTHORIZED,
            "內部介面需要有效的內部密鑰",
            headers={"WWW-Authenticate": "Bearer"},
        )


router = APIRouter(
    prefix="/runtime/internal",
    tags=["internal"],
    dependencies=[Depends(require_internal_secret)],
)

_ERRORS: dict[int | str, dict[str, Any]] = {401: {"model": ErrorResponse}}


@router.post(
    "/deployments",
    response_model=SuccessResponse[DeployResult],
    responses={**_ERRORS, 404: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
)
async def create_deployment(
    payload: DeployRequest, request: Request
) -> SuccessResponse[DeployResult]:
    """把某個應用版本部署到測試環境（建立或更新 `app_<code>_test` schema）。"""
    result = await deploy(
        admin_engine=request.app.state.admin_engine,
        runtime_engine=request.app.state.runtime_engine,
        settings=request.app.state.settings,
        request=payload,
    )
    logger.info(
        "runtime_deployment_finished",
        application_id=str(payload.application_id),
        app_version_id=str(payload.app_version_id),
        status=result.status,
        dry_run=payload.dry_run,
        operations=len(result.operations),
        destructive=len(result.destructive),
    )
    return SuccessResponse(data=result)


@router.post(
    "/apps/{code}/test-data/reset",
    response_model=SuccessResponse[ResetResult],
    responses={**_ERRORS, 404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)
async def reset_test_data_endpoint(code: str, request: Request) -> SuccessResponse[ResetResult]:
    """清空測試環境的資料（保留資料表結構與 schema_meta）。"""
    engine: AsyncEngine = request.app.state.runtime_engine
    result = await reset_test_data(engine, code)
    logger.info("runtime_test_data_reset", code=code, rows_deleted_total=result.rows_deleted_total)
    return SuccessResponse(data=result)


@router.get(
    "/users/{user_id}/inbox",
    response_model=SuccessResponse[dict[str, Any]],
    responses={**_ERRORS, 422: {"model": ErrorResponse}},
)
async def user_inbox(
    user_id: uuid.UUID,
    request: Request,
    limit: Annotated[int, Query(ge=0, le=inbox.MAX_LIMIT)] = inbox.DEFAULT_LIMIT,
) -> SuccessResponse[dict[str, Any]]:
    """使用者在所有已部署應用的待簽數與清單（api 的 `GET /api/v1/me/inbox` 與 Dashboard 數字用）。

    `limit=0` 只算數字、不組清單。api 自己不連應用 schema，一律經這裡取得。
    """
    summary = await inbox.user_summary(
        request.app.state.runtime_engine, request.app.state.dsl_cache, user_id, limit
    )
    return SuccessResponse(data=summary.as_dict(user_id))
