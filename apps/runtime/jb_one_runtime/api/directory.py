"""`/runtime/apps/{code}/directory/*`：名錄（使用者、部門），給 user／department 欄位的選擇器用。

只有「有任何應用角色」的使用者能查（共同前置流程已保證）。使用者名錄只回 id、name（username）、
employee_no 與部門，排除停用的使用者，不回 email 與狀態。查詢在平台連線（還沒進入應用角色）進行。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request

from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.records import directory
from jb_one_runtime.records.context import load_request_context
from jb_one_runtime.responses import ErrorResponse, SuccessResponse

router = APIRouter(prefix="/runtime/apps", tags=["directory"])

_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
}
MAX_QUERY_LENGTH = 100


def _invalid(field: str, message: str) -> RuntimeAppError:
    return RuntimeAppError(
        422,
        ErrorCode.VALIDATION_ERROR,
        "資料驗證失敗",
        [{"field": field, "code": "invalid_value", "message": message}],
    )


@router.get(
    "/{code}/directory/users",
    response_model=SuccessResponse[list[dict[str, Any]]],
    responses=_ERRORS,
)
async def search_users(
    code: str,
    request: Request,
    env: Annotated[Literal["test"], Query()] = "test",
    q: str | None = None,
    department_id: str | None = None,
    limit: int = directory.DEFAULT_USER_LIMIT,
) -> SuccessResponse[list[dict[str, Any]]]:
    ctx = await load_request_context(request, code)
    keyword = (q or "").strip()
    if len(keyword) > MAX_QUERY_LENGTH or "\x00" in keyword:
        raise _invalid("q", "搜尋字串不合法")
    department: uuid.UUID | None = None
    if department_id:
        try:
            department = uuid.UUID(department_id)
        except ValueError:
            raise _invalid("department_id", "必須是 UUID") from None
    if not 1 <= limit <= directory.MAX_USER_LIMIT:
        raise _invalid("limit", f"必須是 1 到 {directory.MAX_USER_LIMIT} 的整數")
    async with ctx.engine.connect() as conn:
        users = await directory.search_users(
            conn, q=keyword or None, department_id=department, limit=limit
        )
    return SuccessResponse(data=users)


@router.get(
    "/{code}/directory/departments",
    response_model=SuccessResponse[list[dict[str, Any]]],
    responses=_ERRORS,
)
async def list_departments(
    code: str, request: Request, env: Annotated[Literal["test"], Query()] = "test"
) -> SuccessResponse[list[dict[str, Any]]]:
    ctx = await load_request_context(request, code)
    async with ctx.engine.connect() as conn:
        departments = await directory.list_departments(conn)
    return SuccessResponse(data=departments)
