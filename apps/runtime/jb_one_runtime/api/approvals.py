"""簽核引擎的端點（#84）：執行 transition、核准、退回、簽核鏈、我的待簽、應用 Dashboard。

前綴 `/runtime/apps/{code}`，全部帶 `?env=test`、要 Bearer access token；錯誤順序見各 service 的說明
與 docs/API_SPEC.md。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request

from jb_one_runtime import dashboards
from jb_one_runtime.approvals import engine, inbox
from jb_one_runtime.db import app_role_connection
from jb_one_runtime.records.context import load_request_context
from jb_one_runtime.responses import ErrorResponse, SuccessResponse

router = APIRouter(prefix="/runtime/apps", tags=["approvals"])

_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
}
_RECORD = "/{code}/entities/{entity}/records/{record_id}"
Env = Annotated[Literal["test"], Query()]
_INVALID_JSON = object()


async def _optional_json(request: Request) -> Any:
    """沒有 body 視為 `{}`（例如不需要意見的「開始處理」）。

    不是合法 JSON 時回哨兵值，之後由驗證回 422。
    """
    raw = await request.body()
    if not raw.strip():
        return {}
    try:
        return await request.json()
    except ValueError:
        return _INVALID_JSON


@router.post(
    _RECORD + "/transitions/{transition}",
    response_model=SuccessResponse[dict[str, Any]],
    responses=_ERRORS,
)
async def run_transition(
    code: str, entity: str, record_id: str, transition: str, request: Request, env: Env = "test"
) -> SuccessResponse[dict[str, Any]]:
    """執行 transition；body `{comment?, values?}`。回 `{record, approvals}`。"""
    ctx = await load_request_context(request, code)
    body = await _optional_json(request)
    return SuccessResponse(
        data=await engine.run_transition(ctx, entity, record_id, transition, body)
    )


@router.post(
    _RECORD + "/approval/{decision}",
    response_model=SuccessResponse[dict[str, Any]],
    responses=_ERRORS,
)
async def decide(
    code: str,
    entity: str,
    record_id: str,
    decision: Literal["approve", "reject"],
    request: Request,
    env: Env = "test",
) -> SuccessResponse[dict[str, Any]]:
    """核准或退回目前這一關；body `{comment?}`（退回必填）。回 `{record, approvals}`。"""
    ctx = await load_request_context(request, code, allow_no_roles=True)
    body = await _optional_json(request)
    return SuccessResponse(data=await engine.decide(ctx, entity, record_id, decision, body))


@router.get(
    _RECORD + "/approvals", response_model=SuccessResponse[dict[str, Any]], responses=_ERRORS
)
async def get_approvals(
    code: str, entity: str, record_id: str, request: Request, env: Env = "test"
) -> SuccessResponse[dict[str, Any]]:
    """目前狀態、我可以執行的 transition、我在目前這一關能不能核准／退回、整條簽核鏈。"""
    ctx = await load_request_context(request, code, allow_no_roles=True)
    return SuccessResponse(data=await engine.approval_view(ctx, entity, record_id))


@router.get(
    "/{code}/inbox", response_model=SuccessResponse[list[dict[str, Any]]], responses=_ERRORS
)
async def get_inbox(
    code: str, request: Request, env: Env = "test"
) -> SuccessResponse[list[dict[str, Any]]]:
    """等我處理的簽核（這個應用）；`meta.total` 是筆數。"""
    ctx = await load_request_context(request, code, allow_no_roles=True)
    async with app_role_connection(ctx.engine, ctx.app_code) as conn:
        raw = await inbox.collect(conn, ctx.app_code, ctx.dsl, ctx.user_id)
    async with ctx.engine.connect() as conn:
        items = await inbox.render(conn, [(None, ctx.dsl, item) for item in raw])
    return SuccessResponse(data=items, meta={"total": len(items)})


@router.get(
    "/{code}/dashboards/{dashboard}",
    response_model=SuccessResponse[dict[str, Any]],
    responses=_ERRORS,
)
async def get_dashboard(
    code: str, dashboard: str, request: Request, env: Env = "test"
) -> SuccessResponse[dict[str, Any]]:
    ctx = await load_request_context(request, code)
    return SuccessResponse(data=await dashboards.dashboard_data(ctx, dashboard))
