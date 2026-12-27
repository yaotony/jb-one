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

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from jb_one_runtime.api.apps import load_application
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
    ReportExportRequest,
    ResetResult,
)
from jb_one_runtime.ddl.app_health import app_health
from jb_one_runtime.ddl.deployer import deploy
from jb_one_runtime.ddl.reset import reset_test_data
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.logging import get_logger
from jb_one_runtime.qa.dispatch import execute_qa
from jb_one_runtime.qa.environment import prepare_qa, teardown_qa
from jb_one_runtime.qa.state import identity_source
from jb_one_runtime.records.context import user_context
from jb_one_runtime.reports.service import export_report, export_response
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


# ---- 報表與應用角色（P6-e #66：排程寄送報表）----

MAX_ROLE_MEMBERS = 500


@router.post(
    "/apps/{code}/reports/{report}/export",
    responses={
        **_ERRORS,
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        413: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
        504: {"model": ErrorResponse},
    },
)
async def internal_report_export(
    code: str, report: str, payload: ReportExportRequest, request: Request
) -> Response:
    """以 `user_id` 的身分匯出報表（api 的 `POST /api/v1/automation/reports/export` 用）。

    和使用者自己按匯出完全相同：應用角色、報表的 `roles`、資料列範圍、逾時與大小上限。使用者
    不存在或停用 422；沒有應用角色 403 `APP_ACCESS_DENIED`；看不到報表或沒有實體的 read 403。
    """
    request.state.environment = payload.environment
    async with identity_source(request).session() as ident:
        active = await ident.is_active_user(payload.user_id)
    if not active:
        raise RuntimeAppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "資料驗證失敗",
            [{"field": "user_id", "code": "user_inactive", "message": "使用者不存在或已停用"}],
        )
    ctx = await user_context(request, code, payload.user_id)
    exported, result = await export_report(
        ctx, report, payload.query_items(), request.app.state.settings
    )
    return export_response(exported, result)


@router.get(
    "/apps/{code}/roles/{role}/members",
    response_model=SuccessResponse[dict[str, Any]],
    responses={**_ERRORS, 404: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
)
async def app_role_members(
    code: str,
    role: str,
    request: Request,
    environment: Annotated[Environment, Query()] = "production",
) -> SuccessResponse[dict[str, Any]]:
    """擁有這個應用角色的啟用中使用者（收件人解析的 `app_role` 規則用）。

    指派方式和簽核的 `role` 核准人相同（本人、部門含下層、平台角色；`default` 角色＝全部啟用中的
    使用者）。最多 500 人，超過時 `truncated=true`。角色不在這個環境的 DSL 裡 404。
    """
    request.state.environment = environment
    entry, dsl = await load_application(request, code)
    if role not in {r.code for r in dsl.roles}:
        raise RuntimeAppError(404, ErrorCode.NOT_FOUND, "這個應用沒有這個角色")
    async with identity_source(request).session() as ident:
        members = await ident.role_member_ids(
            dsl=dsl,
            application_id=entry.application_id,
            role=role,
            limit=MAX_ROLE_MEMBERS + 1,
        )
    return SuccessResponse(
        data={
            "user_ids": [str(user_id) for user_id in members[:MAX_ROLE_MEMBERS]],
            "truncated": len(members) > MAX_ROLE_MEMBERS,
        }
    )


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
