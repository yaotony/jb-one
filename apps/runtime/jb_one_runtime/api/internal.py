"""內部介面 `/runtime/internal/*`：只給平台後端呼叫（部署、應用健康與 QA 執行環境由 worker、
重設測試資料、使用者待簽彙總與目前簽核人（通知的收件人解析，#68）由 api）。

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
from jb_one_runtime.approvals.current import lookup_current_approvers
from jb_one_runtime.contracts import (
    AppHealth,
    DeployRequest,
    DeployResult,
    Environment,
    QaExecuteRequest,
    QaExecuteResult,
    QaPrepareRequest,
    QaPrepareResult,
    QaTeardownResult,
    ResetResult,
)
from jb_one_runtime.ddl.app_health import app_health
from jb_one_runtime.ddl.deployer import deploy
from jb_one_runtime.ddl.reset import reset_test_data
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.logging import get_logger
from jb_one_runtime.qa.dispatch import execute_qa
from jb_one_runtime.qa.environment import prepare_qa, teardown_qa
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
    """把某個應用版本部署到測試環境（`app_<code>_test`）或正式環境（`app_<code>`，ADR-0020）。

    `environment` 預設 `test`。正式環境只由 worker 的正式部署流程呼叫（沒有公開端點）。
    """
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
        environment=payload.environment,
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
    environment: Annotated[Environment, Query()] = "test",
) -> SuccessResponse[dict[str, Any]]:
    """使用者在某個環境所有已部署應用的待簽數與清單（api 的 `GET /api/v1/me/inbox` 與 Dashboard
    數字用）。

    `limit=0` 只算數字、不組清單。`environment` 預設 `test`（相容 P5-e1 之前的呼叫）。
    api 自己不連應用 schema，一律經這裡取得。
    """
    summary = await inbox.user_summary(
        request.app.state.runtime_engine,
        request.app.state.dsl_cache,
        user_id,
        limit,
        environment,
    )
    return SuccessResponse(data=summary.as_dict(user_id))


@router.get(
    "/apps/{code}/records/{entity}/{record_id}/current-approvers",
    response_model=SuccessResponse[dict[str, Any]],
    responses={**_ERRORS, 404: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
)
async def current_approvers_endpoint(
    code: str,
    entity: str,
    record_id: uuid.UUID,
    request: Request,
    environment: Annotated[Environment, Query()] = "test",
) -> SuccessResponse[dict[str, Any]]:
    """這筆記錄進行中的單、目前這一關還在等的核准人（api 的收件人解析 `current_approver` 用，#68）。

    沒有進行中的單時 `approver_ids` 是空的；只回使用者 id，姓名與 email 由 api 查。
    """
    result = await lookup_current_approvers(
        request.app.state.runtime_engine, code, environment, entity, record_id
    )
    return SuccessResponse(data=result)


@router.get(
    "/apps/{code}/health",
    response_model=SuccessResponse[AppHealth],
    responses={**_ERRORS, 404: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
)
async def app_health_endpoint(
    code: str,
    request: Request,
    environment: Annotated[Environment, Query()] = "test",
) -> SuccessResponse[AppHealth]:
    """應用層健康：DSL 版本、schema 是否就緒、能否以請求角色執行唯讀查詢。

    正式部署在切換版本指標之前用它做健康檢查（P5-e1 #139）。
    """
    result = await app_health(request.app.state.runtime_engine, code, environment)
    return SuccessResponse(data=result)


# ---- QA 執行環境（P5-b1 #75）----


@router.post(
    "/qa/{code}/prepare",
    response_model=SuccessResponse[QaPrepareResult],
    responses={**_ERRORS, 404: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
)
async def qa_prepare(
    code: str, payload: QaPrepareRequest, request: Request
) -> SuccessResponse[QaPrepareResult]:
    """DROP 舊的 `app_<code>_qa` 與角色（CASCADE）、重建並套用這一版 DSL、登記身分夾具。"""
    result = await prepare_qa(
        admin_engine=request.app.state.admin_engine,
        runtime_engine=request.app.state.runtime_engine,
        redis=request.app.state.redis,
        settings=request.app.state.settings,
        code=code,
        payload=payload,
    )
    return SuccessResponse(data=result)


@router.post(
    "/qa/{code}/execute",
    response_model=SuccessResponse[QaExecuteResult],
    responses={**_ERRORS, 404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)
async def qa_execute(
    code: str, payload: QaExecuteRequest, request: Request
) -> SuccessResponse[QaExecuteResult]:
    """以夾具中的合成使用者呼叫應用 API（和一般請求同一套處理管線），回傳狀態碼與回應本文。"""
    return SuccessResponse(data=await execute_qa(request, code, payload))


@router.post(
    "/qa/{code}/teardown",
    response_model=SuccessResponse[QaTeardownResult],
    responses={**_ERRORS, 404: {"model": ErrorResponse}},
)
async def qa_teardown(code: str, request: Request) -> SuccessResponse[QaTeardownResult]:
    """刪除 QA schema、角色與登記（`QA_KEEP_SCHEMA=true` 時保留到下一次 prepare）。"""
    result = await teardown_qa(
        admin_engine=request.app.state.admin_engine,
        runtime_engine=request.app.state.runtime_engine,
        redis=request.app.state.redis,
        settings=request.app.state.settings,
        code=code,
    )
    return SuccessResponse(data=result)
