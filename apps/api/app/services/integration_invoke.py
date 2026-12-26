"""平台代 n8n 呼叫 HTTP 外部連線（P6-c，#63）：`POST /integrations/connections/{id}/invoke`。

n8n 的「呼叫外部連線」節點只給連線 ID、方法、路徑、query、body；**憑證在平台解密、由平台發出請求**，
不經過 n8n（n8n 的 credential、流程定義、執行紀錄都看不到）。和 resolve 端點（把明文交給 n8n）相比，
這是建議的用法。

- 只支援 `http` 類型；`database`、`smtp`、`teams_webhook` 回 422（寄信、送 Teams 用通知端點）。
- 連線必須允許這個 Project（簽章綁住 body 裡的 `project_id`）、必須是 active。
- URL＝`base_url` 去掉結尾 `/` ＋ `/` ＋ path（path 不能含主機、`..`、`?`、`#`）；主機先過
  `ensure_allowed`（SSRF），不跟隨轉址，逾時 `INTEGRATIONS_INVOKE_TIMEOUT_SECONDS`。
- 回應最多讀 `INTEGRATIONS_INVOKE_MAX_RESPONSE_BYTES`（超過截斷、`truncated=true`、不解析 JSON）。
- 每次呼叫寫稽核 `integration.connection_invoked`（方法、路徑、狀態碼；不含 body 與憑證）。
"""

from __future__ import annotations

import json
import uuid
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import IntegrationsSettings
from app.core.errors import AppError
from app.models import ExternalConnection, ExternalConnectionProject
from app.schemas.common import ErrorCode
from app.schemas.integrations import InvokeRequest, InvokeResult
from app.services.audit import AuditRecorder
from app.services.integration_crypto import CredentialCipher, CredentialDecryptError
from app.services.integration_probe import BlockedTargetError, ConnectionProber
from app.services.integrations import RESOURCE

INVOKED = "integration.connection_invoked"
INVOKE_DENIED = "integration.connection_invoke_denied"
_ALLOWED_TYPES = ("http",)


def _failed(message: str) -> AppError:
    return AppError(502, ErrorCode.INTEGRATION_INVOKE_FAILED, message)


class ConnectionInvoker:
    def __init__(
        self,
        session: AsyncSession,
        audit: AuditRecorder,
        cipher: CredentialCipher,
        prober: ConnectionProber,
        settings: IntegrationsSettings,
    ) -> None:
        self._session = session
        self._audit = audit
        self._cipher = cipher
        self._prober = prober
        self._settings = settings

    async def _load(
        self, connection_id: uuid.UUID, request: InvokeRequest
    ) -> tuple[ExternalConnection, str | None]:
        row = await self._session.get(ExternalConnection, connection_id)
        if row is None:
            raise AppError(404, ErrorCode.NOT_FOUND, "找不到請求的資源")
        base = {
            "project_id": str(request.project_id),
            "connection_id": str(row.id),
            "name": row.name,
            "type": row.type,
        }
        allowed = await self._session.scalar(
            select(ExternalConnectionProject.project_id).where(
                ExternalConnectionProject.connection_id == row.id,
                ExternalConnectionProject.project_id == request.project_id,
            )
        )
        if allowed is None:
            await self._audit.record(
                INVOKE_DENIED,
                RESOURCE,
                row.id,
                {**base, "reason": "project_not_allowed"},
                user_id=None,
            )
            raise AppError(
                403, ErrorCode.INTEGRATION_PROJECT_NOT_ALLOWED, "這個 Project 不在連線的允許清單內"
            )
        if row.type not in _ALLOWED_TYPES:
            raise AppError(
                422,
                ErrorCode.INTEGRATION_TYPE_NOT_SUPPORTED,
                f"不支援代呼叫 {row.type} 類型的連線（只支援 http；寄信、送 Teams 請用通知節點）",
            )
        if row.status != "active":
            raise AppError(409, ErrorCode.INTEGRATION_DISABLED, "這條連線已停用")
        try:
            payload = (
                {}
                if row.encrypted_credentials is None
                else self._cipher.decrypt(row.encrypted_credentials, connection_id=row.id)
            )
        except CredentialDecryptError:
            raise AppError(
                503,
                ErrorCode.INTEGRATIONS_KEY_MISMATCH,
                "憑證無法解密：加密金鑰與儲存時不符，請 IT Admin 確認 INTEGRATIONS_ENCRYPTION_KEY",
            ) from None
        return row, payload.get("secret")

    @staticmethod
    def _auth(
        config: dict[str, Any], secret: str | None
    ) -> tuple[dict[str, str], httpx.Auth | None]:
        headers: dict[str, str] = {}
        auth: httpx.Auth | None = None
        mode = config.get("auth_mode", "none")
        if mode == "api_key_header" and secret:
            headers[str(config["header_name"])] = secret
        elif mode == "bearer" and secret:
            headers["Authorization"] = f"Bearer {secret}"
        elif mode == "basic" and secret is not None:
            auth = httpx.BasicAuth(str(config.get("username", "")), secret)
        return headers, auth

    async def invoke(self, connection_id: uuid.UUID, request: InvokeRequest) -> InvokeResult:
        row, secret = await self._load(connection_id, request)
        config = row.config
        base_url = str(config["base_url"]).rstrip("/")
        url = f"{base_url}/{request.path.lstrip('/')}"
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = parts.port or (443 if parts.scheme == "https" else 80)
        audit_details: dict[str, Any] = {
            "project_id": str(request.project_id),
            "flow_id": None if request.flow_id is None else str(request.flow_id),
            "event_id": None if request.event_id is None else str(request.event_id),
            "method": request.method,
            "path": request.path,
        }
        try:
            await self._prober.ensure_allowed(host, port)
        except BlockedTargetError as exc:
            await self._audit.record(
                INVOKED, RESOURCE, row.id, {**audit_details, "error": str(exc)}, user_id=None
            )
            raise _failed(str(exc)) from None

        headers, auth = self._auth(config, secret)
        headers["Accept"] = "application/json, text/plain;q=0.9, */*;q=0.5"
        limit = self._settings.integrations_invoke_max_response_bytes
        content: bytes | None = None
        if request.body is not None and request.method != "GET":
            content = json.dumps(request.body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        params = (
            None
            if request.query is None
            else {
                key: str(value).lower() if isinstance(value, bool) else str(value)
                for key, value in request.query.items()
            }
        )
        chunks: list[bytes] = []
        size = 0
        truncated = False
        try:
            async with (
                httpx.AsyncClient(
                    transport=self._prober.http_transport,
                    timeout=self._settings.integrations_invoke_timeout_seconds,
                    follow_redirects=False,
                    verify=bool(config.get("verify_tls", True)),
                ) as client,
                client.stream(
                    request.method, url, params=params, content=content, headers=headers, auth=auth
                ) as response,
            ):
                async for chunk in response.aiter_bytes():
                    remaining = limit - size
                    if len(chunk) > remaining:
                        chunks.append(chunk[:remaining])
                        truncated = True
                        break
                    chunks.append(chunk)
                    size += len(chunk)
                status_code = response.status_code
                content_type = response.headers.get("content-type")
                encoding = response.encoding or "utf-8"
        except httpx.TimeoutException:
            await self._audit.record(
                INVOKED, RESOURCE, row.id, {**audit_details, "error": "timeout"}, user_id=None
            )
            raise _failed("外部系統逾時") from None
        except httpx.HTTPError as exc:
            await self._audit.record(
                INVOKED,
                RESOURCE,
                row.id,
                {**audit_details, "error": type(exc).__name__},
                user_id=None,
            )
            raise _failed("無法連線到外部系統") from None

        raw = b"".join(chunks)
        body: Any
        text = raw.decode(encoding, errors="replace")
        if not truncated and content_type and "json" in content_type.lower() and raw:
            try:
                body = json.loads(text)
            except ValueError:
                body = text
        else:
            body = text
        await self._audit.record(
            INVOKED,
            RESOURCE,
            row.id,
            {**audit_details, "status_code": status_code, "truncated": truncated},
            user_id=None,
        )
        return InvokeResult(
            status_code=status_code,
            ok=200 <= status_code < 300,
            content_type=content_type,
            body=body,
            truncated=truncated,
        )
