"""`execute`：以夾具中的合成使用者，走和一般請求完全相同的處理管線（P5-b1 #75）。

做法：組一個 ASGI 子請求（`/runtime/qa/apps/{code}{path}`），`scope["state"]` 放
`QaRequestState`，交給 `main` 建立的 **內部 QA 子應用**——它掛的是和對外 API 同一組 router
（apps、records、approvals、directory），只多一個依賴檢查 QA 狀態。差別只有兩點：身分來自夾具
（不驗 token、不讀平台的 users、departments、app_role_assignments）、資料庫是 `app_<code>_qa`。

QA 子應用沒有掛在任何 HTTP 路徑上，外部請求碰不到；子請求沒有 Authorization header，所以使用者
token 也不會被讀到。
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections import OrderedDict
from typing import Any

from fastapi import FastAPI, Request
from starlette.types import Message

from jb_one_runtime.contracts import QaExecuteRequest, QaExecuteResult
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.identities import FixtureIdentity
from jb_one_runtime.logging import get_logger
from jb_one_runtime.qa import registry
from jb_one_runtime.qa.environment import qa_target
from jb_one_runtime.qa.state import QA_STATE_KEY, QaRequestState, QaSession
from jb_one_runtime.request_context import REQUEST_ID_HEADER

logger = get_logger(__name__)

QA_PREFIX = "/runtime/qa/apps"
_PATH_RE = re.compile(r"^(/[A-Za-z0-9_\-.]+)+/?$")
_QUERY_RE = re.compile(r"^[A-Za-z0-9_\-.~%=&\[\]+,:]*$")
_IDENTITY_CACHE_SIZE = 16


def _invalid(field: str, message: str) -> RuntimeAppError:
    return RuntimeAppError(
        422,
        ErrorCode.VALIDATION_ERROR,
        "資料驗證失敗",
        [{"field": field, "code": "invalid_value", "message": message}],
    )


def split_path(raw: str) -> tuple[str, str]:
    """`/entities/x/records?page_size=100` → (`/entities/x/records`, `page_size=100`)。

    格式不合法 422。
    """
    path, _, query = raw.partition("?")
    if not _PATH_RE.fullmatch(path) or ".." in path.split("/") or "//" in path:
        raise _invalid("path", "路徑格式不合法")
    if not _QUERY_RE.fullmatch(query):
        raise _invalid("path", "查詢字串格式不合法")
    return path, query


def fixture_identity(request: Request, session: QaSession) -> FixtureIdentity:
    """同一次執行（code, run_id）的夾具只解析一次（程序內 LRU）。"""
    cache: OrderedDict[tuple[str, uuid.UUID], FixtureIdentity] = request.app.state.qa_identities
    key = (session.code, session.run_id)
    identity = cache.get(key)
    if identity is None:
        identity = FixtureIdentity(session.run_id, session.fixtures)
        cache[key] = identity
        while len(cache) > _IDENTITY_CACHE_SIZE:
            cache.popitem(last=False)
    else:
        cache.move_to_end(key)
    return identity


async def _call(
    app: FastAPI,
    *,
    method: str,
    path: str,
    query: str,
    body: Any,
    state: QaRequestState,
    request_id: str,
) -> tuple[int, bytes]:
    raw = b"" if body is None else json.dumps(body, ensure_ascii=False).encode()
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(raw)).encode()),
        (REQUEST_ID_HEADER.lower().encode(), request_id.encode()),
    ]
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": query.encode(),
        "headers": headers,
        "client": ("qa", 0),
        "server": ("runtime-qa", 80),
        "state": {QA_STATE_KEY: state},
    }
    body_sent = False
    complete = asyncio.Event()
    status = 500
    chunks: list[bytes] = []
    started = False

    async def receive() -> Message:
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": raw, "more_body": False}
        await complete.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        nonlocal status, started
        if message["type"] == "http.response.start":
            started = True
            status = int(message["status"])
        elif message["type"] == "http.response.body":
            chunks.append(bytes(message.get("body", b"")))
            if not message.get("more_body", False):
                complete.set()

    try:
        await app(scope, receive, send)
    except Exception:
        # 例外 handler 已回 500（ServerErrorMiddleware 送出回應後會再丟出）；沒送出就自己補
        logger.exception("runtime_qa_execute_crashed", path=path)
        if not started:
            status, chunks = 500, []
    finally:
        complete.set()
    return status, b"".join(chunks)


async def execute_qa(request: Request, code: str, payload: QaExecuteRequest) -> QaExecuteResult:
    qa_target(code)
    session = await registry.load(request.app.state.redis, code)
    if session is None:
        raise RuntimeAppError(
            409, ErrorCode.QA_NOT_PREPARED, "這個應用的 QA 環境還沒有準備好（或已經過期、已刪除）"
        )
    identity = fixture_identity(request, session)
    user_id = identity.user_id(payload.user_key)
    if user_id is None:
        raise _invalid("user_key", "身分夾具裡沒有這位使用者")
    path, query = split_path(payload.path)
    state = QaRequestState(session=session, identity=identity, user_id=user_id)
    request_id = str(getattr(request.state, "request_id", "") or uuid.uuid4())
    status, raw = await _call(
        request.app.state.qa_app,
        method=payload.method,
        path=f"{QA_PREFIX}/{code}{path}",
        query=query,
        body=payload.body,
        state=state,
        request_id=request_id,
    )
    try:
        parsed: Any = json.loads(raw) if raw else None
    except ValueError:
        parsed = raw.decode("utf-8", errors="replace")[:2000]
    return QaExecuteResult(status_code=status, body=parsed)
