"""經 runtime 內部介面查「目前簽核人」（P6-a2 #68）：收件人解析的 `current_approver` 規則用。

api 不連應用 schema（ADR-0016），一律呼叫
`GET /runtime/internal/apps/{code}/records/{entity}/{record_id}/current-approvers?environment=`，
帶 `RUNTIME_INTERNAL_SECRET`。回傳的是**呼叫當下**目前這一關還在等的核准人（事件 payload 的
`current_approver_ids` 是事件發生當下的快照）；沒有進行中的單或應用在該環境已不存在時是空清單。

runtime 沒設定密鑰 503 `RUNTIME_NOT_CONFIGURED`；連不上或回其他錯誤 503 `RUNTIME_UNAVAILABLE`
（n8n 的流程會失敗並可重跑，不會寄錯人）。
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.schemas.common import ErrorCode

logger = get_logger(__name__)

ApproverLookup = Callable[[str, str, str, uuid.UUID], Awaitable[list[uuid.UUID]]]
_NOT_DEPLOYED = frozenset({"APP_NOT_FOUND", "APP_NOT_DEPLOYED", "NOT_FOUND"})
_UNAVAILABLE = "暫時無法向 runtime 取得目前簽核人，請稍後再試"


def runtime_approver_lookup(
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None,
    *,
    request_id: str | None = None,
) -> ApproverLookup:
    """回傳 `lookup(code, environment, entity, record_id) -> [user_id]`。"""

    async def lookup(
        code: str, environment: str, entity: str, record_id: uuid.UUID
    ) -> list[uuid.UUID]:
        secret = settings.runtime_internal_secret_value
        if secret is None:
            raise AppError(
                503,
                ErrorCode.RUNTIME_NOT_CONFIGURED,
                "尚未設定 RUNTIME_INTERNAL_SECRET，無法解析目前簽核人",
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
                    f"/runtime/internal/apps/{code}/records/{entity}/{record_id}/current-approvers",
                    params={"environment": environment},
                    headers=headers,
                )
            if response.status_code == 200:
                data: dict[str, Any] = response.json()["data"]
                return [uuid.UUID(str(value)) for value in data["approver_ids"]]
            code_of = _error_code(response)
            if response.status_code == 404 and code_of in _NOT_DEPLOYED:
                return []
            logger.warning(
                "runtime_current_approvers_failed",
                status_code=response.status_code,
                error_code=code_of,
            )
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            # 只記例外類別，不記 URL 或密鑰
            logger.warning("runtime_current_approvers_unreachable", error_type=type(exc).__name__)
        raise AppError(503, ErrorCode.RUNTIME_UNAVAILABLE, _UNAVAILABLE)

    return lookup


def _error_code(response: httpx.Response) -> str | None:
    try:
        code = response.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return None
    return code if isinstance(code, str) else None
