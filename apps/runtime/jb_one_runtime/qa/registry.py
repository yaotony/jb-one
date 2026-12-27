"""`prepare` 登記的 QA session（身分夾具、版本）存在 Redis（P5-b1 #75）。

key `jb-one:runtime:qa:<應用代碼>`，TTL＝`QA_SESSION_TTL_SECONDS`。放 Redis 而不是程序記憶體：
runtime 有多個實例時，`prepare` 與 `execute` 可能落在不同實例。同一個應用同時只有一個 session
（平台保證同一個應用只有一筆進行中的 QA 執行）。
"""

from __future__ import annotations

import json

from redis.asyncio import Redis
from redis.exceptions import RedisError

from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.logging import get_logger
from jb_one_runtime.qa.state import QaSession

logger = get_logger(__name__)

KEY_PREFIX = "jb-one:runtime:qa:"


def _key(code: str) -> str:
    return f"{KEY_PREFIX}{code}"


def _unavailable() -> RuntimeAppError:
    return RuntimeAppError(
        503, ErrorCode.SERVICE_UNAVAILABLE, "QA 環境的登記資料暫時無法存取（Redis），請稍後重試"
    )


async def save(redis: Redis, session: QaSession, ttl_seconds: int) -> None:
    try:
        await redis.set(
            _key(session.code), json.dumps(session.to_json(), ensure_ascii=False), ex=ttl_seconds
        )
    except RedisError as exc:
        logger.warning("runtime_qa_registry_save_failed", error_type=type(exc).__name__)
        raise _unavailable() from None


async def load(redis: Redis, code: str) -> QaSession | None:
    try:
        raw = await redis.get(_key(code))
    except RedisError as exc:
        logger.warning("runtime_qa_registry_load_failed", error_type=type(exc).__name__)
        raise _unavailable() from None
    if raw is None:
        return None
    try:
        return QaSession.from_json(json.loads(raw))
    except (ValueError, KeyError, TypeError):
        logger.warning("runtime_qa_registry_corrupted", code=code)
        return None


async def delete(redis: Redis, code: str) -> None:
    try:
        await redis.delete(_key(code))
    except RedisError as exc:
        logger.warning("runtime_qa_registry_delete_failed", error_type=type(exc).__name__)
        raise _unavailable() from None
