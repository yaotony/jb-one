"""每個 runtime 資料請求共同的前置流程。

1. `authenticate` → 401。
2. `load_application` → 404 `APP_NOT_FOUND`／`APP_NOT_DEPLOYED`。
3. 用 `runtime_engine.connect()`（**還沒進入應用角色**）解析應用角色（None → 401、空 → 403
   `APP_ACCESS_DENIED`）、讀使用者的部門與名稱；只有範圍用到 `department_tree` 時才查下層部門。

`allow_no_roles=True`（明細、異動紀錄、簽核鏈、核准／退回）：沒有任何應用角色的使用者也建立
context（`role_codes` 是空的），因為核准人（部門主管、指定使用者、記錄上的 user 欄位）不一定有
應用角色。這些端點要自己確認他是這筆記錄的核准人，不是就回 403 `APP_ACCESS_DENIED`（見
`app_access_denied`）。

身分與部門一律經 `RequestContext.identity`（`identities.IdentitySource`）查：一般請求是平台資料，
QA 模式（P5-b1 #75）是身分夾具，兩者走同一套處理管線。

**API 金鑰**（P6-d2 #67，`allow_api_key=True`，只有資料 API 的 records 路由）：`Bearer jbk_...`
是第三種身分來源。認證見 `api_keys.auth`；動作與範圍改由金鑰的權限碼決定
（`RequestContext.action_scopes`，一律 `all` 範圍，沒有應用角色、不是核准人）。寫入時的
`created_by`、異動紀錄的操作人、事件的 actor 是**建立金鑰的人**（建立者停用 → 401），
異動紀錄的 `comment` 註明是哪一把金鑰。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine

from jb_one_dsl import ApplicationDsl
from jb_one_runtime.api.apps import authenticate, bearer_token, load_application
from jb_one_runtime.api_keys.auth import ApiKeyPrincipal, authenticate_api_key, mark_authenticated
from jb_one_runtime.api_keys.codes import available_permissions, looks_like_api_key
from jb_one_runtime.app_events import AppSource
from jb_one_runtime.cache import AppEntry
from jb_one_runtime.db import AppTarget
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.identities import IdentitySource
from jb_one_runtime.qa.state import identity_source, qa_state
from jb_one_runtime.records.access import action_scopes


@dataclass(frozen=True)
class RequestContext:
    engine: AsyncEngine
    entry: AppEntry
    dsl: ApplicationDsl
    user_id: uuid.UUID
    username: str
    department_id: uuid.UUID
    role_codes: frozenset[str]
    identity: IdentitySource
    dept_tree_ids: tuple[uuid.UUID, ...] = field(default_factory=tuple)
    # API 金鑰呼叫時才有值；`key_permissions` 是金鑰權限碼與這個版本 DSL 可核發權限碼的交集
    api_key: ApiKeyPrincipal | None = None
    key_permissions: frozenset[str] = field(default_factory=frozenset)

    @property
    def app_code(self) -> str:
        return self.entry.code

    @property
    def target(self) -> AppTarget:
        """這個請求的應用 schema 與請求角色（環境由路由前綴決定）。"""
        return AppTarget(self.entry.code, self.entry.environment)

    @property
    def has_roles(self) -> bool:
        """有應用角色（或是 API 金鑰）：決定 404 與 `APP_ACCESS_DENIED` 的區別。"""
        return bool(self.role_codes) or self.api_key is not None

    @property
    def via_api_key(self) -> bool:
        return self.api_key is not None

    def action_scopes(self, entity_code: str) -> dict[str, frozenset[str]]:
        """動作 → 範圍。

        使用者依應用角色（`records.access.action_scopes`），金鑰依權限碼（一律 `all`）。
        """
        if self.api_key is None:
            return action_scopes(self.dsl, entity_code, self.role_codes)
        return {
            action: frozenset({"all"})
            for action in ("read", "create", "update", "delete")
            if f"{entity_code}:{action}" in self.key_permissions
        }

    @property
    def event_source(self) -> AppSource:
        """寫應用事件（`app_events.emit`）用的來源資訊。"""
        return AppSource(
            application_id=self.entry.application_id,
            code=self.entry.code,
            name=self.entry.name,
            target=self.target,
            dsl=self.dsl,
        )


def app_access_denied() -> RuntimeAppError:
    return RuntimeAppError(403, ErrorCode.APP_ACCESS_DENIED, "你沒有這個應用的使用權限")


def unauthorized() -> RuntimeAppError:
    return RuntimeAppError(
        401,
        ErrorCode.UNAUTHORIZED,
        "登入已失效，請重新登入",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def _api_key_context(request: Request, token: str, code: str) -> RequestContext:
    principal = await authenticate_api_key(request, token, code)
    entry, dsl = await load_application(request, code)
    if entry.application_id != principal.application_id:  # 保險：代碼不會重複
        raise unauthorized()
    identity = identity_source(request)
    issuer = principal.created_by
    if issuer is None:
        raise _issuer_inactive()
    async with identity.session() as ident:
        if not await ident.is_active_user(issuer):
            raise _issuer_inactive()
        profile = await ident.user_profile(issuer)
    if profile is None:
        raise _issuer_inactive()
    mark_authenticated(request, principal)
    return RequestContext(
        engine=request.app.state.runtime_engine,
        entry=entry,
        dsl=dsl,
        user_id=issuer,
        username=profile.username,
        department_id=profile.department_id,
        role_codes=frozenset(),
        identity=identity,
        api_key=principal,
        key_permissions=principal.permissions & frozenset(available_permissions(dsl)),
    )


def api_key_token(request: Request) -> str | None:
    """`Bearer` 的值是 API 金鑰時回傳它；QA 模式（內部子請求）一律不接受金鑰，回 None。"""
    if qa_state(request) is not None:
        return None
    token = bearer_token(request)
    return token if token is not None and looks_like_api_key(token) else None


def _issuer_inactive() -> RuntimeAppError:
    return RuntimeAppError(
        401,
        ErrorCode.UNAUTHORIZED,
        "建立這把 API 金鑰的使用者已停用，請重新建立金鑰",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def load_request_context(
    request: Request, code: str, *, allow_no_roles: bool = False, allow_api_key: bool = False
) -> RequestContext:
    token = api_key_token(request) if allow_api_key else None
    if token is not None:
        return await _api_key_context(request, token, code)
    user_id = authenticate(request)
    return await user_context(request, code, user_id, allow_no_roles=allow_no_roles)


async def user_context(
    request: Request, code: str, user_id: uuid.UUID, *, allow_no_roles: bool = False
) -> RequestContext:
    """已確認身分的使用者在這個應用的 context（內部介面代使用者執行時也用這個，例如排程寄送報表）。

    環境由 `request.state.environment` 決定（對外路由由前綴設定，內部介面由呼叫端指定）。
    """
    entry, dsl = await load_application(request, code)
    engine: AsyncEngine = request.app.state.runtime_engine
    identity = identity_source(request)
    async with identity.session() as ident:
        roles = await ident.resolve_app_roles(
            application_id=entry.application_id, user_id=user_id, dsl=dsl
        )
        if roles is None:
            raise unauthorized()
        if not roles and not allow_no_roles:
            raise app_access_denied()
        role_codes = frozenset(role.code for role in roles)
        profile = await ident.user_profile(user_id)
        if profile is None:
            raise unauthorized()
        tree_ids: tuple[uuid.UUID, ...] = ()
        if any(p.scope == "department_tree" and p.role in role_codes for p in dsl.permissions):
            tree_ids = tuple(await ident.department_tree_ids(profile.department_id))
    return RequestContext(
        engine=engine,
        entry=entry,
        dsl=dsl,
        user_id=user_id,
        username=profile.username,
        department_id=profile.department_id,
        role_codes=role_codes,
        identity=identity,
        dept_tree_ids=tree_ids,
    )
