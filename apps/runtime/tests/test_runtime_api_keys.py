"""API 金鑰（P6-d2 #67）的單元測試：金鑰格式與雜湊、權限碼、金鑰的動作範圍、QA 不接受金鑰、
呼叫紀錄 middleware 與佇列（不需要資料庫；認證、速率限制與寫入在 api 的整合測試
`test_app_api_keys.py`）。"""

from __future__ import annotations

import asyncio
import hashlib
import re
import uuid
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from fastapi import FastAPI, Request
from records_dsl import unit_dsl
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.testclient import TestClient

from jb_one_runtime.api_keys.call_log import (
    STATE_KEY,
    ApiCallEntry,
    ApiCallLog,
    ApiCallLogMiddleware,
    ApiCallMark,
)
from jb_one_runtime.api_keys.codes import (
    available_permissions,
    generate_key,
    hash_key,
    is_well_formed_key,
    key_action_scopes,
    looks_like_api_key,
    parse_permission,
    permission_errors,
)
from jb_one_runtime.errors import ErrorCode, RuntimeAppError, register_exception_handlers
from jb_one_runtime.qa.state import QA_STATE_KEY, QaRequestState
from jb_one_runtime.records.context import api_key_token

DSL = unit_dsl()


# ---- 金鑰格式與雜湊 ----


@pytest.mark.parametrize(("environment", "tag"), [("test", "test"), ("production", "prod")])
def test_generate_key_format_prefix_and_hash(environment: Any, tag: str) -> None:
    key = generate_key(environment)

    assert re.fullmatch(rf"jbk_{tag}_[A-Za-z0-9_-]{{43}}", key.plaintext)
    assert key.prefix == key.plaintext[:17]
    assert key.prefix.startswith(f"jbk_{tag}_")
    assert key.hash == hashlib.sha256(key.plaintext.encode()).hexdigest() == hash_key(key.plaintext)
    assert is_well_formed_key(key.plaintext)
    assert looks_like_api_key(key.plaintext)
    assert generate_key(environment).plaintext != key.plaintext


def test_well_formed_rejects_other_tokens() -> None:
    assert not is_well_formed_key("jbk_test_short")
    assert not is_well_formed_key("jbk_qa_" + "a" * 43)
    assert not is_well_formed_key("eyJhbGciOiJIUzI1NiJ9.x.y")
    assert not looks_like_api_key("eyJhbGciOiJIUzI1NiJ9.x.y")


# ---- 權限碼 ----


def test_parse_permission() -> None:
    assert parse_permission("item:read") == ("item", "read")
    assert parse_permission("work_request:delete") == ("work_request", "delete")
    for bad in ("item", "item:write", "Item:read", "item:read:x", ":read", "item:"):
        assert parse_permission(bad) is None


def test_available_permissions_follow_dsl_union_and_order() -> None:
    # item：applicant create/read/update、it_staff read/update/delete；plain 沒有任何角色有權限
    assert available_permissions(DSL) == ["item:read", "item:create", "item:update", "item:delete"]


def test_permission_errors() -> None:
    errors = permission_errors(
        ["item:read", "item:write", "item:read", "plain:read", "item:update", "bogus:read"], DSL
    )
    assert errors == [
        (1, "invalid_format", "權限碼格式必須是「實體代碼:動作」"),
        (2, "duplicate", "權限碼重複"),
        (3, "not_available", "這個環境的應用沒有這個實體或動作"),
        (5, "not_available", "這個環境的應用沒有這個實體或動作"),
    ]
    [(index, code, _)] = permission_errors(["item:delete"], DSL)
    assert (index, code) == (0, "requires_read")
    assert permission_errors(["item:read", "item:update", "item:delete", "item:create"], DSL) == []


def test_key_action_scopes_are_all_and_limited_to_dsl() -> None:
    granted = {"item:read", "item:delete", "plain:read"}

    assert key_action_scopes(DSL, granted, "item") == {
        "read": frozenset({"all"}),
        "delete": frozenset({"all"}),
    }
    assert key_action_scopes(DSL, granted, "plain") == {}  # DSL 沒有任何角色能讀 plain


# ---- QA 模式不接受金鑰 ----


def _request(headers: dict[str, str], state: dict[str, Any] | None = None) -> Request:
    scope: dict[str, Any] = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "state": state or {},
    }
    return Request(scope)


def test_api_key_token_only_for_keys_and_never_in_qa() -> None:
    key = generate_key("test").plaintext

    assert api_key_token(_request({"Authorization": f"Bearer {key}"})) == key
    assert api_key_token(_request({"Authorization": "Bearer eyJ.jwt.token"})) is None
    assert api_key_token(_request({})) is None

    qa = object.__new__(QaRequestState)
    request = _request({"Authorization": f"Bearer {key}"}, {QA_STATE_KEY: qa})
    assert api_key_token(request) is None


# ---- 呼叫紀錄 ----


def _mark() -> ApiCallMark:
    return ApiCallMark(uuid.uuid4(), uuid.uuid4(), "test", authenticated=True)


def _entry(mark: ApiCallMark) -> ApiCallEntry:
    return ApiCallEntry(mark, datetime.now(UTC), "GET", "/x", 200, 1, None, None)


def _log(queue_size: int = 10) -> ApiCallLog:
    return ApiCallLog(cast(AsyncEngine, object()), queue_size=queue_size)


def test_call_log_drops_when_queue_full() -> None:
    log = _log(queue_size=2)
    mark = _mark()
    for _ in range(5):
        log.record(_entry(mark))

    assert log.pending == 2
    assert log.dropped == 3


def test_middleware_records_only_marked_requests() -> None:
    app = FastAPI()
    log = _log()
    app.state.api_call_log = log
    app.add_middleware(ApiCallLogMiddleware)
    mark = _mark()

    @app.get("/keyed")
    async def keyed(request: Request) -> dict[str, str]:
        setattr(request.state, STATE_KEY, mark)
        request.state.request_id = "req-1"
        return {"ok": "1"}

    @app.get("/plain")
    async def plain() -> dict[str, str]:
        return {"ok": "1"}

    @app.get("/denied")
    async def denied(request: Request) -> None:
        setattr(request.state, STATE_KEY, mark)
        raise RuntimeAppError(401, ErrorCode.UNAUTHORIZED, "x")

    register_exception_handlers(app)
    with TestClient(app) as client:
        assert client.get("/keyed").status_code == 200
        assert client.get("/plain").status_code == 200
        assert client.get("/denied", params={"secret": "1"}).status_code == 401

    entries: list[ApiCallEntry] = []
    while log.pending:
        entries.append(log._queue.get_nowait())
    assert [(e.path, e.status, e.method) for e in entries] == [
        ("/keyed", 200, "GET"),
        ("/denied", 401, "GET"),  # path 不含 query string
    ]
    assert entries[0].mark == mark
    assert entries[0].request_id == "req-1"
    assert entries[0].duration_ms >= 0


async def test_call_log_run_flushes_on_stop() -> None:
    written: list[int] = []

    class _Log(ApiCallLog):
        async def flush(self) -> int:
            written.append(self.pending)
            while self.pending:
                self._queue.get_nowait()
            return written[-1]

    log = _Log(cast(AsyncEngine, object()))
    stop = asyncio.Event()
    task = asyncio.create_task(log.run(stop, interval=0.01))
    log.record(_entry(_mark()))
    await asyncio.sleep(0.05)
    log.record(_entry(_mark()))
    stop.set()
    await task

    assert sum(written) == 2
    assert log.pending == 0
