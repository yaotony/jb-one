"""報表的對外操作：查詢（JSON）與匯出（檔案），給對外路由與內部介面（排程寄送）共用。"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from fastapi import Response

from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.logging import get_logger
from jb_one_runtime.records.context import RequestContext
from jb_one_runtime.records.validation import FieldError, validation_error
from jb_one_runtime.reports.export import FORMATS, ExportFile, render
from jb_one_runtime.reports.params import parse_report_params
from jb_one_runtime.reports.query import ReportResult, find_report, run_report
from jb_one_runtime.settings import RuntimeSettings

logger = get_logger(__name__)

Params = list[tuple[str, str]] | Mapping[str, str | None]


async def report_data(
    ctx: RequestContext, code: str, items: Params, settings: RuntimeSettings
) -> tuple[dict[str, Any], dict[str, Any]]:
    """`GET …/reports/{code}`：回 (data, meta)。"""
    report = find_report(ctx, code)
    params = parse_report_params(items, report, datetime.now(UTC))
    result = await run_report(
        ctx,
        report,
        params,
        timeout_ms=settings.runtime_report_statement_timeout_ms,
        max_rows_cap=settings.runtime_report_max_rows,
    )
    return result.as_dict(), result.meta()


def _format(items: Params) -> str:
    if isinstance(items, Mapping):
        values = [items["format"]] if items.get("format") is not None else []
    else:
        values = [value for key, value in items if key == "format"]
    if len(values) != 1 or values[0] not in FORMATS:
        raise validation_error(
            [FieldError("format", "invalid_value", f"format 必須是 {'、'.join(FORMATS)} 其中之一")]
        )
    return str(values[0])


async def export_report(
    ctx: RequestContext, code: str, items: Params, settings: RuntimeSettings
) -> tuple[ExportFile, ReportResult]:
    """`GET …/reports/{code}/export?format=`：同樣的權限與參數，回傳全部列（受筆數上限限制）。"""
    report = find_report(ctx, code)
    export_format = _format(items)
    params = parse_report_params(items, report, datetime.now(UTC), paged=False)
    result = await run_report(
        ctx,
        report,
        params,
        timeout_ms=settings.runtime_report_statement_timeout_ms,
        max_rows_cap=settings.runtime_report_max_rows,
        paged=False,
    )
    exported = await asyncio.to_thread(
        render, result, export_format, font_path=settings.runtime_report_pdf_font_path
    )
    limit = settings.runtime_report_export_max_bytes
    if len(exported.content) > limit:
        raise RuntimeAppError(
            413,
            ErrorCode.REPORT_TOO_LARGE,
            f"匯出檔超過 {limit // (1024 * 1024) or 1} MB 的上限，請縮小日期區間或加上篩選條件",
        )
    logger.info(
        "runtime_report_exported",
        app=ctx.app_code,
        environment=ctx.entry.environment,
        report=report.code,
        user_id=str(ctx.user_id),
        format=export_format,
        rows=len(result.rows),
        truncated=result.truncated,
        bytes=len(exported.content),
    )
    return exported, result


def export_response(exported: ExportFile, result: ReportResult) -> Response:
    return Response(
        content=exported.content,
        media_type=exported.content_type,
        headers={
            "Content-Disposition": exported.content_disposition,
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Report-Rows": str(len(result.rows)),
            "X-Report-Truncated": "true" if result.truncated else "false",
        },
    )
