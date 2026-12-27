"""`/runtime/{prod,test}/apps/{code}/reports/{report}`：報表查詢與匯出（P6-e #66）。

要使用者的 Bearer access token（**不接受 API 金鑰**：金鑰沒有應用角色，無法判斷報表的 `roles`；
外部系統請用資料 API）。權限、參數與限制見 `reports.query`、`reports.params`，回應格式見
docs/API_SPEC.md「報表」。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response

from jb_one_runtime.records.context import load_request_context
from jb_one_runtime.reports.service import export_report, export_response, report_data
from jb_one_runtime.responses import ErrorResponse, SuccessResponse
from jb_one_runtime.settings import RuntimeSettings

# 前綴由 main 掛載（`api.environment.APP_PREFIXES`）
router = APIRouter(tags=["reports"])

_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
    413: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    504: {"model": ErrorResponse},
}


@router.get(
    "/{code}/reports/{report}",
    response_model=SuccessResponse[dict[str, Any]],
    responses=_ERRORS,
)
async def get_report(code: str, report: str, request: Request) -> SuccessResponse[dict[str, Any]]:
    """`?from=&to=&range=&department_id=&page=&page_size=`；`meta` 是筆數、是否截斷與分頁。"""
    ctx = await load_request_context(request, code)
    settings: RuntimeSettings = request.app.state.settings
    data, meta = await report_data(ctx, report, request.query_params.multi_items(), settings)
    return SuccessResponse(data=data, meta=meta)


@router.get(
    "/{code}/reports/{report}/export",
    responses={
        200: {
            "content": {
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {},
                "application/pdf": {},
            },
            "description": "匯出檔（Content-Disposition 帶檔名）",
        },
        **_ERRORS,
    },
)
async def export(code: str, report: str, request: Request) -> Response:
    """`?format=xlsx|pdf` 加上和查詢相同的篩選參數（沒有分頁）。"""
    ctx = await load_request_context(request, code)
    settings: RuntimeSettings = request.app.state.settings
    exported, result = await export_report(
        ctx, report, request.query_params.multi_items(), settings
    )
    return export_response(exported, result)
