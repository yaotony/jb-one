"""`/runtime/{prod,test}/apps/{code}/entities/{entity}/records`：實體記錄的列表、明細、新增、修改、刪除與異動紀錄。

共同前置流程（驗證 token、應用、應用角色）見 `records.context.load_request_context`。
這組路由也接受 API 金鑰（`Authorization: Bearer jbk_...`，P6-d2 #67），其他路由不接受。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from jb_one_runtime.records import service
from jb_one_runtime.records.context import load_request_context
from jb_one_runtime.responses import ErrorResponse, SuccessResponse

# 前綴由 main 掛載（`api.environment.APP_PREFIXES`）
router = APIRouter(tags=["records"])

_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    429: {"model": ErrorResponse},
}
_PREFIX = "/{code}/entities/{entity}/records"
_INVALID_JSON = object()


async def _json_body(request: Request) -> Any:
    """body 不是合法 JSON 時回傳非 dict 的哨兵值，讓驗證階段（錯誤順序的最後一步）回 422。"""
    try:
        return await request.json()
    except ValueError:
        return _INVALID_JSON


@router.get(_PREFIX, response_model=SuccessResponse[list[dict[str, Any]]], responses=_ERRORS)
async def list_records(
    code: str, entity: str, request: Request
) -> SuccessResponse[list[dict[str, Any]]]:
    ctx = await load_request_context(request, code, allow_api_key=True)
    records, meta = await service.list_records(ctx, entity, request.query_params.multi_items())
    return SuccessResponse(data=records, meta=meta)


@router.post(
    _PREFIX,
    status_code=201,
    response_model=SuccessResponse[dict[str, Any]],
    responses=_ERRORS,
)
async def create_record(
    code: str, entity: str, request: Request
) -> SuccessResponse[dict[str, Any]]:
    ctx = await load_request_context(request, code, allow_api_key=True)
    record = await service.create_record(ctx, entity, await _json_body(request))
    return SuccessResponse(data=record)


@router.get(
    _PREFIX + "/{record_id}", response_model=SuccessResponse[dict[str, Any]], responses=_ERRORS
)
async def get_record(
    code: str, entity: str, record_id: str, request: Request
) -> SuccessResponse[dict[str, Any]]:
    # 核准人即使沒有應用角色，也看得到被指派簽核的記錄（#84）
    ctx = await load_request_context(request, code, allow_no_roles=True, allow_api_key=True)
    return SuccessResponse(data=await service.get_record(ctx, entity, record_id))


@router.patch(
    _PREFIX + "/{record_id}", response_model=SuccessResponse[dict[str, Any]], responses=_ERRORS
)
async def update_record(
    code: str, entity: str, record_id: str, request: Request
) -> SuccessResponse[dict[str, Any]]:
    ctx = await load_request_context(request, code, allow_api_key=True)
    body = await _json_body(request)
    return SuccessResponse(data=await service.update_record(ctx, entity, record_id, body))


@router.delete(
    _PREFIX + "/{record_id}", response_model=SuccessResponse[dict[str, Any]], responses=_ERRORS
)
async def delete_record(
    code: str, entity: str, record_id: str, request: Request
) -> SuccessResponse[dict[str, Any]]:
    ctx = await load_request_context(request, code, allow_api_key=True)
    return SuccessResponse(data=await service.delete_record(ctx, entity, record_id))


@router.get(
    _PREFIX + "/{record_id}/history",
    response_model=SuccessResponse[list[dict[str, Any]]],
    responses=_ERRORS,
)
async def get_history(
    code: str, entity: str, record_id: str, request: Request
) -> SuccessResponse[list[dict[str, Any]]]:
    ctx = await load_request_context(request, code, allow_no_roles=True, allow_api_key=True)
    return SuccessResponse(data=await service.record_history(ctx, entity, record_id))
