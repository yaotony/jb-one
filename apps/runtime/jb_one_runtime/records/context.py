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
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine

from jb_one_dsl import ApplicationDsl
from jb_one_runtime.api.apps import authenticate, load_application
from jb_one_runtime.app_events import AppSource
from jb_one_runtime.cache import AppEntry
from jb_one_runtime.db import AppTarget
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.identities import IdentitySource
from jb_one_runtime.qa.state import identity_source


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

    @property
    def app_code(self) -> str:
        return self.entry.code

    @property
    def target(self) -> AppTarget:
        """這個請求的應用 schema 與請求角色（環境由路由前綴決定）。"""
        return AppTarget(self.entry.code, self.entry.environment)

    @property
    def has_roles(self) -> bool:
        return bool(self.role_codes)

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


async def load_request_context(
    request: Request, code: str, *, allow_no_roles: bool = False
) -> RequestContext:
    user_id = authenticate(request)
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
