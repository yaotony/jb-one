"""排程寄送報表（P6-e #66）：平台代 n8n 呼叫 runtime 的報表匯出，並把檔案暫存成 Email 附件。

流程（示範流程 `integrations/n8n/workflows/jb-one-scheduled-report.json`）：

    schedule.tick → 收件人解析（例如 app_role：應用的 manager 角色）
      → 每位收件人：呼叫外部連線節點的「匯出應用報表」→ `POST /automation/reports/export`
          （平台檢查應用屬於這個 Project，經 runtime 內部介面**以收件人本人的身分**匯出：
           應用角色、報表的 roles、資料列範圍都照他自己的權限）
      → 送 Email 節點帶 `attachments: [附件 ID]` → `POST /notifications/send`
          （附件只能寄給匯出時的檢視者本人，收件地址一律用平台帳號的 email）

為什麼以收件人身分匯出：主管群的每個人看得到的資料不同（例如各自的部門），用某一個人（或流程建立者）
的身分匯出再寄給所有人，會讓人收到自己權限外的資料。

附件存在 Redis（`{AUTOMATION_REDIS_KEY_PREFIX}:report-attachment:{id}`，base64），保留
`REPORT_ATTACHMENT_TTL_SECONDS`（預設 1 小時），過期後要重新匯出；資料庫不存檔案內容。每次匯出寫稽核
`report.exported`（應用、報表、格式、檢視者、大小；不含資料）。
"""

from __future__ import annotations

import base64
import json
import secrets
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote

import httpx
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import Application
from app.schemas.common import ErrorCode
from app.schemas.notifications import (
    ReportAttachmentInfo,
    ReportExportRequest,
    ReportExportResult,
)
from app.services.audit import system_entry

logger = get_logger(__name__)

EXPORTED = "report.exported"
_NO_ACCESS_CODES = frozenset({"APP_ACCESS_DENIED", "FORBIDDEN"})
_NOT_FOUND_CODES = frozenset({"APP_NOT_FOUND", "APP_NOT_DEPLOYED", "NOT_FOUND"})
_UNAVAILABLE = "暫時無法向 runtime 匯出報表，請稍後再試"
_FILENAME_STAR = "filename*=UTF-8''"

RoleMemberLookup = Callable[[str, str, str], Awaitable[list[uuid.UUID]]]


@dataclass(frozen=True)
class ReportAttachment:
    id: str
    project_id: uuid.UUID
    user_id: uuid.UUID
    filename: str
    content_type: str
    content: bytes

    @property
    def maintype(self) -> str:
        return self.content_type.split("/", 1)[0]

    @property
    def subtype(self) -> str:
        return self.content_type.split("/", 1)[1]


def _key(settings: Settings, attachment_id: str) -> str:
    return f"{settings.automation_redis_key_prefix}:report-attachment:{attachment_id}"


async def load_attachment(
    redis: Redis, settings: Settings, attachment_id: str
) -> ReportAttachment | None:
    raw = await redis.get(_key(settings, attachment_id))
    if raw is None:
        return None
    try:
        data = json.loads(raw)
        return ReportAttachment(
            id=attachment_id,
            project_id=uuid.UUID(data["project_id"]),
            user_id=uuid.UUID(data["user_id"]),
            filename=str(data["filename"]),
            content_type=str(data["content_type"]),
            content=base64.b64decode(data["content"]),
        )
    except (ValueError, KeyError, TypeError):
        logger.warning("report_attachment_corrupted", attachment_id=attachment_id)
        return None


def _filename(disposition: str, fallback: str) -> str:
    if _FILENAME_STAR in disposition:
        value = disposition.split(_FILENAME_STAR, 1)[1].split(";", 1)[0].strip()
        decoded = unquote(value)
        if decoded and "/" not in decoded and "\\" not in decoded:
            return decoded
    return fallback


def _error(response: httpx.Response) -> tuple[str | None, str | None, list[Any]]:
    try:
        error = response.json()["error"]
    except (ValueError, KeyError, TypeError):
        return None, None, []
    if not isinstance(error, dict):
        return None, None, []
    details = error.get("details")
    return error.get("code"), error.get("message"), details if isinstance(details, list) else []


class ReportExporter:
    def __init__(
        self,
        session: AsyncSession,
        redis: Redis,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None,
        *,
        request_id: str | None = None,
    ) -> None:
        self._session = session
        self._redis = redis
        self._settings = settings
        self._transport = transport
        self._request_id = request_id

    async def _application(self, payload: ReportExportRequest) -> Application:
        application = await self._session.scalar(
            select(Application).where(Application.code == payload.application_code)
        )
        if application is None:
            raise AppError(404, ErrorCode.NOT_FOUND, "找不到這個應用")
        if application.project_id != payload.project_id:
            raise AppError(
                422,
                ErrorCode.VALIDATION_ERROR,
                "請求資料驗證失敗",
                details=[
                    {
                        "loc": ["body", "application_code"],
                        "msg": "應用不屬於這個專案",
                        "type": "value_error",
                    }
                ],
            )
        return application

    async def _call_runtime(self, payload: ReportExportRequest) -> httpx.Response:
        secret = self._settings.runtime_internal_secret_value
        if secret is None:
            raise AppError(
                503,
                ErrorCode.RUNTIME_NOT_CONFIGURED,
                "尚未設定 RUNTIME_INTERNAL_SECRET，無法匯出報表",
            )
        headers = {"Authorization": f"Bearer {secret}"}
        if self._request_id:
            headers["X-Request-ID"] = self._request_id
        body: dict[str, Any] = {
            "environment": payload.environment,
            "user_id": str(payload.user_id),
            "format": payload.format,
            "from": payload.from_,
            "to": payload.to,
            "range": payload.range,
            "department_id": None if payload.department_id is None else str(payload.department_id),
        }
        path = f"/runtime/internal/apps/{payload.application_code}/reports/{payload.report}/export"
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                base_url=self._settings.runtime_internal_url,
                timeout=self._settings.runtime_request_timeout_seconds,
            ) as client:
                return await client.post(
                    path, json={k: v for k, v in body.items() if v is not None}, headers=headers
                )
        except httpx.HTTPError as exc:
            logger.warning("runtime_report_export_unreachable", error_type=type(exc).__name__)
            raise AppError(503, ErrorCode.RUNTIME_UNAVAILABLE, _UNAVAILABLE) from None

    def _map_error(self, response: httpx.Response) -> ReportExportResult:
        code, message, details = _error(response)
        status = response.status_code
        if status == 403 and code in _NO_ACCESS_CODES:
            return ReportExportResult(skipped=True, reason="no_access")
        if status == 404 and code in _NOT_FOUND_CODES:
            raise AppError(404, ErrorCode.NOT_FOUND, message or "找不到這份報表或應用沒有部署")
        if status == 422:
            raise AppError(
                422, ErrorCode.VALIDATION_ERROR, message or "請求資料驗證失敗", details=details
            )
        if status == 413:
            raise AppError(413, ErrorCode.REPORT_TOO_LARGE, message or "匯出檔超過大小上限")
        if status == 504:
            raise AppError(504, ErrorCode.REPORT_TIMEOUT, message or "報表查詢逾時")
        logger.warning("runtime_report_export_failed", status_code=status, error_code=code)
        raise AppError(503, ErrorCode.RUNTIME_UNAVAILABLE, _UNAVAILABLE)

    async def export(self, payload: ReportExportRequest) -> ReportExportResult:
        application = await self._application(payload)
        response = await self._call_runtime(payload)
        if response.status_code != 200:
            result = self._map_error(response)
            self._audit(application, payload, skipped=True)
            await self._session.commit()
            return result
        content = response.content
        if len(content) > self._settings.report_attachment_max_bytes:
            raise AppError(413, ErrorCode.REPORT_TOO_LARGE, "匯出檔超過平台的附件大小上限")
        content_type = response.headers.get("content-type", "application/octet-stream").split(
            ";", 1
        )[0]
        extension = "pdf" if payload.format == "pdf" else "xlsx"
        filename = _filename(
            response.headers.get("content-disposition", ""), f"{payload.report}.{extension}"
        )
        attachment_id = secrets.token_urlsafe(24)
        ttl = self._settings.report_attachment_ttl_seconds
        record = {
            "project_id": str(payload.project_id),
            "user_id": str(payload.user_id),
            "application_code": payload.application_code,
            "report": payload.report,
            "filename": filename,
            "content_type": content_type,
            "content": base64.b64encode(content).decode("ascii"),
        }
        await self._redis.set(_key(self._settings, attachment_id), json.dumps(record), ex=ttl)
        rows_header = response.headers.get("x-report-rows")
        rows = int(rows_header) if rows_header and rows_header.isdigit() else None
        truncated = response.headers.get("x-report-truncated") == "true"
        self._audit(application, payload, skipped=False, size=len(content), rows=rows)
        await self._session.commit()
        return ReportExportResult(
            skipped=False,
            attachment=ReportAttachmentInfo(
                id=attachment_id,
                filename=filename,
                content_type=content_type,
                size=len(content),
                expires_at=datetime.now(UTC) + timedelta(seconds=ttl),
            ),
            rows=rows,
            truncated=truncated,
        )

    def _audit(
        self,
        application: Application,
        payload: ReportExportRequest,
        *,
        skipped: bool,
        size: int | None = None,
        rows: int | None = None,
    ) -> None:
        self._session.add(
            system_entry(
                EXPORTED,
                "application",
                application.id,
                {
                    "project_id": payload.project_id,
                    "application_code": payload.application_code,
                    "environment": payload.environment,
                    "report": payload.report,
                    "format": payload.format,
                    "viewer_user_id": payload.user_id,
                    "flow_id": payload.flow_id,
                    "event_id": payload.event_id,
                    "skipped": skipped,
                    "size": size,
                    "rows": rows,
                },
            )
        )


def runtime_role_members(
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None,
    *,
    request_id: str | None = None,
) -> RoleMemberLookup:
    """回傳 `lookup(application_code, environment, role) -> [user_id]`（收件人規則 `app_role` 用）。

    runtime 沒設定密鑰 503 `RUNTIME_NOT_CONFIGURED`；應用沒部署或沒有這個角色 422；連不上 503。
    """

    async def lookup(code: str, environment: str, role: str) -> list[uuid.UUID]:
        secret = settings.runtime_internal_secret_value
        if secret is None:
            raise AppError(
                503,
                ErrorCode.RUNTIME_NOT_CONFIGURED,
                "尚未設定 RUNTIME_INTERNAL_SECRET，無法解析應用角色",
            )
        headers = {"Authorization": f"Bearer {secret}"}
        if request_id:
            headers["X-Request-ID"] = request_id
        try:
            async with httpx.AsyncClient(
                transport=transport,
                base_url=settings.runtime_internal_url,
                timeout=settings.runtime_request_timeout_seconds,
            ) as client:
                response = await client.get(
                    f"/runtime/internal/apps/{code}/roles/{role}/members",
                    params={"environment": environment},
                    headers=headers,
                )
            if response.status_code == 200:
                data: dict[str, Any] = response.json()["data"]
                return [uuid.UUID(str(value)) for value in data["user_ids"]]
            error_code, message, _ = _error(response)
            if response.status_code == 404 and error_code in _NOT_FOUND_CODES:
                raise AppError(
                    422,
                    ErrorCode.VALIDATION_ERROR,
                    "請求資料驗證失敗",
                    details=[
                        {
                            "loc": ["body", "rules"],
                            "msg": message or "應用沒有部署到這個環境，或沒有這個角色",
                            "type": "value_error",
                        }
                    ],
                )
            logger.warning(
                "runtime_role_members_failed",
                status_code=response.status_code,
                error_code=error_code,
            )
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            logger.warning("runtime_role_members_unreachable", error_type=type(exc).__name__)
        raise AppError(503, ErrorCode.RUNTIME_UNAVAILABLE, "暫時無法向 runtime 解析應用角色")

    return lookup
