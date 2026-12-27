"""`GET /runtime/{prod,test}/apps/{code}/manifest`：使用者在某個應用的畫面描述。

內容包含選單、頁面、實體與權限；環境由路由前綴決定（見 `api.environment`；舊的
`/runtime/apps/{code}/manifest?env=test` 是測試環境的別名）。

處理順序：
1. 驗證 Bearer access token（api 簽發的 JWT）→ 401。
2. 取得應用與這個環境的版本（正式 `current_version_id`、測試 `test_version_id`；`AppCache`，
   沒命中用 runtime 角色查）→ 404 `APP_NOT_FOUND`／`APP_NOT_DEPLOYED`。
3. 解析使用者的應用角色（一定在 `SET ROLE` 之前）：使用者不存在或停用 → 401；沒有任何角色 →
   403 `APP_ACCESS_DENIED`。
4. `build_manifest` 只回這位使用者看得到的內容。

QA 模式（P5-b1 #75，`qa.state`）：同一組 handler 掛在內部的 QA 子應用；身分來自夾具（不驗 token、
不讀平台的 users、departments、app_role_assignments），應用與版本來自 `prepare` 登記的 session，
資料庫用 `app_<code>_qa`。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from jb_one_dsl import ApplicationDsl, load_dsl
from jb_one_runtime.api.environment import request_environment
from jb_one_runtime.api_keys.codes import looks_like_api_key
from jb_one_runtime.cache import AppCache, AppEntry, DslCache
from jb_one_runtime.contracts import Environment
from jb_one_runtime.db import AppTarget
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.manifest import build_manifest
from jb_one_runtime.qa.state import QaRequestState, identity_source, qa_state
from jb_one_runtime.responses import ErrorResponse, SuccessResponse
from jb_one_runtime.security import InvalidAccessTokenError, decode_access_token
from jb_one_runtime.settings import RuntimeSettings

# 前綴由 main 掛載（`api.environment.APP_PREFIXES`）
router = APIRouter(tags=["apps"])

_APP_SQL = {
    "test": text(
        """
        SELECT a.id, a.code, a.name, a.test_version_id AS version_id,
               v.version, v.dsl, v.dsl_version
        FROM applications a LEFT JOIN app_versions v ON v.id = a.test_version_id
        WHERE a.code = :code
        """
    ),
    "production": text(
        """
        SELECT a.id, a.code, a.name, a.current_version_id AS version_id,
               v.version, v.dsl, v.dsl_version
        FROM applications a LEFT JOIN app_versions v ON v.id = a.current_version_id
        WHERE a.code = :code
        """
    ),
}
_DSL_SQL = text("SELECT dsl FROM app_versions WHERE id = :vid")
_NOT_DEPLOYED: dict[Environment, str] = {
    "test": "這個應用還沒有部署到測試環境",
    "production": "這個應用還沒有發布到正式環境",
}


def _unauthorized(message: str) -> RuntimeAppError:
    return RuntimeAppError(
        401, ErrorCode.UNAUTHORIZED, message, headers={"WWW-Authenticate": "Bearer"}
    )


def bearer_token(request: Request) -> str | None:
    """`Authorization: Bearer <token>` 的 token；沒有或格式不對回 None。"""
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def authenticate(request: Request) -> uuid.UUID:
    """從 `Authorization: Bearer` 取出並驗證 access token，回傳使用者 id。

    QA 模式回傳 `execute` 指定的合成使用者（子請求沒有 token）。API 金鑰（`jbk_`）只能呼叫資料 API
    的 records 路由（`records.context.load_request_context(allow_api_key=True)`），到這裡一律 401。
    """
    qa = qa_state(request)
    if qa is not None:
        return qa.user_id
    token = bearer_token(request)
    if token is None:
        raise _unauthorized("請先登入")
    if looks_like_api_key(token):
        raise _unauthorized("API 金鑰只能呼叫資料 API（entities/{entity}/records）")
    settings: RuntimeSettings = request.app.state.settings
    try:
        return decode_access_token(
            token,
            secret=settings.jwt_secret_value,
            algorithm=settings.jwt_algorithm,
            issuer=settings.jwt_issuer,
        )
    except InvalidAccessTokenError:
        raise _unauthorized("登入已失效，請重新登入") from None


async def _qa_application(
    request: Request, qa: QaRequestState, code: str
) -> tuple[AppEntry, ApplicationDsl]:
    """QA 模式：應用與版本是 `prepare` 登記的那一版（`app_versions` 由 runtime 角色讀取）。"""
    session = qa.session
    if code != session.code:
        raise RuntimeAppError(404, ErrorCode.APP_NOT_FOUND, "找不到這個應用")
    dsl_cache: DslCache = request.app.state.dsl_cache
    dsl = dsl_cache.get(session.version_id, "qa")
    if dsl is None:
        engine: AsyncEngine = request.app.state.runtime_engine
        async with engine.connect() as conn:
            raw = await conn.scalar(_DSL_SQL, {"vid": session.version_id})
        if raw is None:
            raise RuntimeAppError(404, ErrorCode.APP_NOT_DEPLOYED, "找不到 QA 執行的版本")
        dsl = load_dsl(raw)
        dsl_cache.set(session.version_id, dsl, "qa")
    entry = AppEntry(
        application_id=session.application_id,
        code=session.code,
        name=session.name,
        description=dsl.app.description,
        environment="qa",
        version_id=session.version_id,
        version=session.version,
        dsl_version=session.dsl_version,
    )
    return entry, dsl


async def load_application(request: Request, code: str) -> tuple[AppEntry, ApplicationDsl]:
    """取得應用與這個環境目前版本的 DSL；快取沒命中時用 runtime 角色查資料庫。"""
    qa = qa_state(request)
    if qa is not None:
        return await _qa_application(request, qa, code)
    environment = request_environment(request)
    app_cache: AppCache = request.app.state.app_cache
    dsl_cache: DslCache = request.app.state.dsl_cache
    engine: AsyncEngine = request.app.state.runtime_engine
    try:
        AppTarget(code, environment)
    except ValueError:
        raise RuntimeAppError(404, ErrorCode.APP_NOT_FOUND, "找不到這個應用") from None

    entry = app_cache.get(code, environment)
    if entry is not None:
        dsl = dsl_cache.get(entry.version_id, environment)
        if dsl is None:
            async with engine.connect() as conn:
                raw = await conn.scalar(_DSL_SQL, {"vid": entry.version_id})
            dsl = load_dsl(raw)
            dsl_cache.set(entry.version_id, dsl, environment)
        return entry, dsl

    # 先記下世代：查詢期間若收到失效通知，查到的（可能較舊的）結果不寫回快取
    generation = app_cache.generation(code)
    async with engine.connect() as conn:
        row = (await conn.execute(_APP_SQL[environment], {"code": code})).first()
    if row is None:
        raise RuntimeAppError(404, ErrorCode.APP_NOT_FOUND, "找不到這個應用")
    if row.version_id is None:
        raise RuntimeAppError(404, ErrorCode.APP_NOT_DEPLOYED, _NOT_DEPLOYED[environment])
    dsl = dsl_cache.get(row.version_id, environment)
    if dsl is None:
        dsl = load_dsl(row.dsl)
        dsl_cache.set(row.version_id, dsl, environment)
    entry = AppEntry(
        application_id=row.id,
        code=row.code,
        name=row.name,
        description=dsl.app.description,
        environment=environment,
        version_id=row.version_id,
        version=row.version,
        dsl_version=row.dsl_version,
    )
    app_cache.set(entry, generation=generation)
    return entry, dsl


@router.get(
    "/{code}/manifest",
    response_model=SuccessResponse[dict[str, Any]],
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
    },
)
async def get_manifest(code: str, request: Request) -> SuccessResponse[dict[str, Any]]:
    user_id = authenticate(request)
    entry, dsl = await load_application(request, code)
    async with identity_source(request).session() as ident:
        roles = await ident.resolve_app_roles(
            application_id=entry.application_id, user_id=user_id, dsl=dsl
        )
        profile = await ident.user_profile(user_id) if roles else None
    if roles is None:
        raise _unauthorized("登入已失效，請重新登入")
    if not roles:
        raise RuntimeAppError(403, ErrorCode.APP_ACCESS_DENIED, "你沒有這個應用的使用權限")
    if profile is None:
        raise _unauthorized("登入已失效，請重新登入")
    manifest = build_manifest(
        code=entry.code,
        name=entry.name,
        environment=entry.environment,
        version_id=entry.version_id,
        version=entry.version,
        dsl_version=entry.dsl_version,
        dsl=dsl,
        user_id=user_id,
        user_name=profile.username,
        department=profile.department,
        roles=roles,
    )
    return SuccessResponse(data=manifest)
