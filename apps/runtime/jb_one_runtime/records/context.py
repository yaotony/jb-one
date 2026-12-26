"""每個 runtime 資料請求共同的前置流程。

1. `authenticate` → 401。
2. `load_application` → 404 `APP_NOT_FOUND`／`APP_NOT_DEPLOYED`。
3. 用 `runtime_engine.connect()`（**還沒進入應用角色**）解析應用角色（None → 401、空 → 403
   `APP_ACCESS_DENIED`）、讀使用者的部門與名稱；只有範圍用到 `department_tree` 時才查下層部門。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine

from jb_one_dsl import ApplicationDsl
from jb_one_runtime.api.apps import authenticate, load_application
from jb_one_runtime.cache import AppEntry
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.identity import resolve_app_roles
from jb_one_runtime.records import directory


@dataclass(frozen=True)
class RequestContext:
    engine: AsyncEngine
    entry: AppEntry
    dsl: ApplicationDsl
    user_id: uuid.UUID
    username: str
    department_id: uuid.UUID
    role_codes: frozenset[str]
    dept_tree_ids: tuple[uuid.UUID, ...] = field(default_factory=tuple)

    @property
    def app_code(self) -> str:
        return self.entry.code


def unauthorized() -> RuntimeAppError:
    return RuntimeAppError(
        401,
        ErrorCode.UNAUTHORIZED,
        "登入已失效，請重新登入",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def load_request_context(request: Request, code: str) -> RequestContext:
    user_id = authenticate(request)
    entry, dsl = await load_application(request, code)
    engine: AsyncEngine = request.app.state.runtime_engine
    async with engine.connect() as conn:
        roles = await resolve_app_roles(
            conn, application_id=entry.application_id, user_id=user_id, dsl=dsl
        )
        if roles is None:
            raise unauthorized()
        if not roles:
            raise RuntimeAppError(403, ErrorCode.APP_ACCESS_DENIED, "你沒有這個應用的使用權限")
        role_codes = frozenset(role.code for role in roles)
        profile = await directory.user_profile(conn, user_id)
        if profile is None:
            raise unauthorized()
        tree_ids: tuple[uuid.UUID, ...] = ()
        if any(p.scope == "department_tree" and p.role in role_codes for p in dsl.permissions):
            tree_ids = tuple(await directory.department_tree_ids(conn, profile.department_id))
    return RequestContext(
        engine=engine,
        entry=entry,
        dsl=dsl,
        user_id=user_id,
        username=profile.username,
        department_id=profile.department_id,
        role_codes=role_codes,
        dept_tree_ids=tree_ids,
    )
