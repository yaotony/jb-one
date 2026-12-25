"""內部服務（n8n 等）呼叫 resolve 端點的 HMAC 簽章驗證（P6-d，#61）。

標頭：
- `X-JB-Internal-Timestamp`：unix 秒
- `X-JB-Project-Id`：這次呼叫代表哪個 Project
- `X-JB-Internal-Signature`：小寫 hex 的 `HMAC_SHA256(INTERNAL_SERVICE_SECRET,
  f"{timestamp}.{connection_id}.{project_id}")`（UUID 小寫、帶連字號）

簽章把連線與 Project 綁進去，所以拿到一組簽章也不能換去讀別條連線。
任何驗證失敗一律回同一個 401（不告訴呼叫端是哪一步錯），原因只記在 warning 日誌（不含簽章值）。
重放防護：簽章驗過之後才用 Redis `SET NX EX` 記下，同一個簽章在 `2 × 容許誤差` 秒內只能用一次。

**通用內部 API 簽章**（P6-c，#63；n8n 平台節點呼叫收件人解析、通知渲染／寄送、外部連線代呼叫）：

- `X-JB-Internal-Timestamp`：unix 秒
- `X-JB-Internal-Signature`：小寫 hex 的 `HMAC_SHA256(INTERNAL_SERVICE_SECRET,
  f"{timestamp}.{METHOD}.{path}.{sha256_hex(body)}")`
  （METHOD 大寫、path 不含 query、body 是原始 bytes）

簽章綁住方法、路徑與整個 body（含 body 裡的 `project_id`），拿到一組簽章不能改打別的端點或改內容。
重放防護與 resolve 共用（同一個 Redis key 前綴，簽章值不同）。resolve 端點的簽法維持原樣。
"""

from __future__ import annotations

import hashlib
import hmac
import re
import time
import uuid

from fastapi import Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.schemas.common import ErrorCode

logger = get_logger(__name__)

TIMESTAMP_HEADER = "X-JB-Internal-Timestamp"
PROJECT_HEADER = "X-JB-Project-Id"
SIGNATURE_HEADER = "X-JB-Internal-Signature"
_SIGNATURE_RE = re.compile(r"^[0-9a-f]{64}$")
_TIMESTAMP_RE = re.compile(r"^[0-9]{1,12}$")


def sign(secret: str, timestamp: int | str, connection_id: uuid.UUID, project_id: uuid.UUID) -> str:
    message = f"{timestamp}.{connection_id}.{project_id}"
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def body_digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def sign_request(secret: str, timestamp: int | str, method: str, path: str, body: bytes) -> str:
    """通用內部 API 簽章（n8n 平台節點用同一個算法，見 integrations/n8n/nodes）。"""
    message = f"{timestamp}.{method.upper()}.{path}.{body_digest(body)}"
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def _signature_error() -> AppError:
    return AppError(401, ErrorCode.INTERNAL_SIGNATURE_INVALID, "內部服務簽章無效")


def _reject(reason: str) -> AppError:
    logger.warning("internal_signature_rejected", reason=reason)
    return _signature_error()


async def verify_internal_request(
    request: Request, settings: Settings, redis: Redis, connection_id: uuid.UUID
) -> uuid.UUID:
    """驗證簽章並回傳簽章所代表的 project_id；失敗丟 AppError。"""
    secret = settings.internal_service_secret_value
    if secret is None:
        raise AppError(
            503,
            ErrorCode.INTERNAL_SERVICE_NOT_CONFIGURED,
            "尚未設定 INTERNAL_SERVICE_SECRET，無法提供內部服務呼叫",
        )
    timestamp = request.headers.get(TIMESTAMP_HEADER, "")
    project_raw = request.headers.get(PROJECT_HEADER, "")
    signature = request.headers.get(SIGNATURE_HEADER, "")
    if not timestamp or not project_raw or not signature:
        raise _reject("missing_header")
    if not _TIMESTAMP_RE.fullmatch(timestamp) or not _SIGNATURE_RE.fullmatch(signature):
        raise _reject("malformed_header")
    try:
        project_id = uuid.UUID(project_raw)
    except ValueError:
        raise _reject("malformed_project_id") from None
    if abs(time.time() - int(timestamp)) > settings.internal_signature_max_skew_seconds:
        raise _reject("timestamp_skew")
    expected = sign(secret, timestamp, connection_id, project_id)
    if not hmac.compare_digest(expected, signature):
        raise _reject("signature_mismatch")
    key = f"{settings.integrations_redis_key_prefix}:sig:{signature}"
    try:
        first_use = await redis.set(
            key, "1", nx=True, ex=2 * settings.internal_signature_max_skew_seconds
        )
    except RedisError:
        logger.warning("internal_signature_replay_store_unavailable")
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, "暫時無法驗證請求，請稍後再試") from None
    if not first_use:
        raise _reject("replayed")
    return project_id


def _require_secret(settings: Settings) -> str:
    secret = settings.internal_service_secret_value
    if secret is None:
        raise AppError(
            503,
            ErrorCode.INTERNAL_SERVICE_NOT_CONFIGURED,
            "尚未設定 INTERNAL_SERVICE_SECRET，無法提供內部服務呼叫",
        )
    return secret


async def _consume_signature(settings: Settings, redis: Redis, signature: str) -> None:
    key = f"{settings.integrations_redis_key_prefix}:sig:{signature}"
    try:
        first_use = await redis.set(
            key, "1", nx=True, ex=2 * settings.internal_signature_max_skew_seconds
        )
    except RedisError:
        logger.warning("internal_signature_replay_store_unavailable")
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, "暫時無法驗證請求，請稍後再試") from None
    if not first_use:
        raise _reject("replayed")


async def verify_internal_api_request(request: Request, settings: Settings, redis: Redis) -> bytes:
    """驗證通用內部 API 簽章，回傳原始 body（呼叫端自己解析）；失敗丟 AppError（一律 401）。

    不看 `Authorization`：帶了 Bearer 也一樣要簽章（內部端點不吃使用者登入）。
    """
    secret = _require_secret(settings)
    timestamp = request.headers.get(TIMESTAMP_HEADER, "")
    signature = request.headers.get(SIGNATURE_HEADER, "")
    if not timestamp or not signature:
        raise _reject("missing_header")
    if not _TIMESTAMP_RE.fullmatch(timestamp) or not _SIGNATURE_RE.fullmatch(signature):
        raise _reject("malformed_header")
    if abs(time.time() - int(timestamp)) > settings.internal_signature_max_skew_seconds:
        raise _reject("timestamp_skew")
    body = await request.body()
    expected = sign_request(secret, timestamp, request.method, request.url.path, body)
    if not hmac.compare_digest(expected, signature):
        raise _reject("signature_mismatch")
    await _consume_signature(settings, redis, signature)
    return body
