"""`/api/v1/ops/reports`：維運報告（維運中心，#59）。

| 端點 | 權限 |
|---|---|
| `GET /ops/reports` | `ops.reports.read`（IT Admin、System Admin、Auditor） |
| `GET /ops/reports/{id}` | `ops.reports.read`（含 Markdown 內容與 metrics） |
| `GET /ops/reports/{id}/pdf` | `ops.reports.read`（下載 PDF） |
| `POST /ops/reports/generate` | `ops.reports.manage`（IT Admin、System Admin；指定期間） |

每週一與每月 1 日由 ops-worker 自動產生；手動產生每次都是一份新報告（不覆蓋排程那份），
寫稽核 `ops.report.generated`。數字全部來自查詢，AI 只寫「摘要與建議」，可關閉
（`ops_settings.report_ai_summary_enabled` 或 `OPS_REPORT_AI_SUMMARY_ENABLED`）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, require_permissions
from app.core.backup_config import load_backup_config
from app.core.database import get_session
from app.core.errors import AppError
from app.models import OpsReport
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.ops_reports import (
    GenerateReportRequest,
    OpsReportDetail,
    OpsReportItem,
    ReportHeadline,
    ReportPeriodType,
)
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.ops_reports.pdf import markdown_to_pdf
from app.services.ops_reports.periods import PeriodError, custom_period
from app.services.ops_reports.service import generate_report

router = APIRouter(prefix="/ops/reports", tags=["ops-reports"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]
ReadUser = Annotated[CurrentUser, Depends(require_permissions("ops.reports.read"))]
ManageUser = Annotated[CurrentUser, Depends(require_permissions("ops.reports.manage"))]

_NOT_FOUND = "找不到這份維運報告"


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _headline(report: OpsReport) -> ReportHeadline:
    m = report.metrics or {}
    return ReportHeadline(
        availability_percent=(m.get("availability") or {}).get("percent"),
        incident_total=(m.get("incidents") or {}).get("total"),
        cost_twd=(m.get("llm") or {}).get("cost_twd"),
        ai_summary=(m.get("ai_summary") or {}).get("status"),
    )


def _item(report: OpsReport) -> dict[str, Any]:
    return {
        "id": report.id,
        "period_type": report.period_type,
        "period_start": report.period_start,
        "period_end": report.period_end,
        "title": report.title,
        "generated_at": report.generated_at,
        "generated_by": report.generated_by,
        "generated_by_user_id": report.generated_by_user_id,
        "headline": _headline(report),
    }


def _detail(report: OpsReport) -> OpsReportDetail:
    return OpsReportDetail(**_item(report), content=report.content, metrics=report.metrics)


async def _get(session: AsyncSession, report_id: uuid.UUID) -> OpsReport:
    report = await session.get(OpsReport, report_id)
    if report is None:
        raise AppError(404, ErrorCode.NOT_FOUND, _NOT_FOUND)
    return report


@router.get(
    "", response_model=SuccessResponse[list[OpsReportItem]], responses=_errors(401, 403, 422)
)
async def list_reports(
    _: ReadUser,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    period_type: Annotated[ReportPeriodType | None, Query()] = None,
) -> SuccessResponse[list[OpsReportItem]]:
    """報告列表（不含內容），期間新的在前。"""
    conditions = [] if period_type is None else [OpsReport.period_type == period_type]
    total = await session.scalar(select(func.count()).select_from(OpsReport).where(*conditions))
    rows = await session.scalars(
        select(OpsReport)
        .where(*conditions)
        .order_by(OpsReport.period_start.desc(), OpsReport.generated_at.desc(), OpsReport.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    )
    return SuccessResponse(
        data=[OpsReportItem(**_item(r)) for r in rows],
        meta={"page": page, "page_size": page_size, "total": total or 0},
    )


@router.post(
    "/generate",
    status_code=201,
    response_model=SuccessResponse[OpsReportDetail],
    responses=_errors(401, 403, 422),
)
async def generate(
    body: GenerateReportRequest,
    request: Request,
    current: ManageUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[OpsReportDetail]:
    """產生指定期間的報告（同步，通常幾秒；有 AI 摘要時要再等模型回應）。"""
    tz = ZoneInfo(load_backup_config().backup_timezone)
    try:
        period = custom_period(
            body.period_type, body.period_start, body.period_end, now=datetime.now(UTC), tz=tz
        )
    except PeriodError as exc:
        raise AppError(422, ErrorCode.VALIDATION_ERROR, str(exc)) from None
    app = request.app
    report = await generate_report(
        app.state.session_factory,
        period=period,
        tz=tz,
        generated_by="user",
        user_id=current.user.id,
        clients=app.state.ops_clients,
        gateway=app.state.ai_gateway,
        config=app.state.ops_config,
        ai_summary=body.ai_summary,
    )
    if report is None:  # 手動產生一定會建立；只是讓型別收斂
        raise AppError(500, ErrorCode.INTERNAL_ERROR, "報告產生失敗")
    await audit.record(
        "ops.report.generated",
        "ops_report",
        report.id,
        {
            "period_type": report.period_type,
            "period_start": report.period_start.isoformat(),
            "period_end": report.period_end.isoformat(),
        },
    )
    return SuccessResponse(data=_detail(report))


@router.get(
    "/{report_id}",
    response_model=SuccessResponse[OpsReportDetail],
    responses=_errors(401, 403, 404, 422),
)
async def get_report(
    report_id: uuid.UUID, _: ReadUser, session: SessionDep
) -> SuccessResponse[OpsReportDetail]:
    return SuccessResponse(data=_detail(await _get(session, report_id)))


@router.get(
    "/{report_id}/pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}, **_errors(401, 403, 404, 422)},
)
async def download_pdf(
    report_id: uuid.UUID, request: Request, _: ReadUser, session: SessionDep
) -> Response:
    report = await _get(session, report_id)
    font_path = request.app.state.ops_config.ops_report_pdf_font_path
    pdf = markdown_to_pdf(report.content, title=report.title, font_path=font_path)
    start = report.period_start.astimezone(ZoneInfo(load_backup_config().backup_timezone))
    name = f"ops-report-{report.period_type}-{start.date().isoformat()}-{str(report.id)[:8]}.pdf"
    disposition = f"attachment; filename=\"{name}\"; filename*=UTF-8''{quote(name)}"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": disposition,
            "Cache-Control": "no-store",
        },
    )
