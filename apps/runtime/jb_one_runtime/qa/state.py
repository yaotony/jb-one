"""QA 模式的請求狀態（P5-b1 #75）。

`execute` 內部介面把 `QaRequestState` 放進子請求的 ASGI scope（`scope["state"]`），QA 子應用的
路由（和對外 API 是同一組 handler）由這裡判斷：有狀態就是 QA 模式——身分來自夾具、資料庫用
`app_<code>_qa`。HTTP 用戶端無法設定 scope 的 state，所以外部請求永遠不會進入 QA 模式。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine

from jb_one_runtime.contracts import QaFixtures
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.identities import FixtureIdentity, IdentitySource, PlatformIdentity

QA_STATE_KEY = "jb_one_qa"


@dataclass(frozen=True)
class QaSession:
    """`prepare` 登記的一次 QA 執行（存在 Redis，見 `qa.registry`）。"""

    run_id: uuid.UUID
    application_id: uuid.UUID
    code: str
    name: str
    version_id: uuid.UUID
    version: int
    dsl_version: str
    fixtures: QaFixtures
    prepared_at: datetime

    def to_json(self) -> dict[str, Any]:
        return {
            "run_id": str(self.run_id),
            "application_id": str(self.application_id),
            "code": self.code,
            "name": self.name,
            "version_id": str(self.version_id),
            "version": self.version,
            "dsl_version": self.dsl_version,
            "fixtures": self.fixtures.model_dump(mode="json"),
            "prepared_at": self.prepared_at.isoformat(),
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> QaSession:
        return cls(
            run_id=uuid.UUID(data["run_id"]),
            application_id=uuid.UUID(data["application_id"]),
            code=str(data["code"]),
            name=str(data["name"]),
            version_id=uuid.UUID(data["version_id"]),
            version=int(data["version"]),
            dsl_version=str(data["dsl_version"]),
            fixtures=QaFixtures.model_validate(data["fixtures"]),
            prepared_at=datetime.fromisoformat(data["prepared_at"]),
        )


@dataclass(frozen=True)
class QaRequestState:
    session: QaSession
    identity: FixtureIdentity
    user_id: uuid.UUID


def qa_state(request: Request) -> QaRequestState | None:
    value = getattr(request.state, QA_STATE_KEY, None)
    return value if isinstance(value, QaRequestState) else None


def identity_source(request: Request) -> IdentitySource:
    """這個請求的身分來源：QA 模式是身分夾具，其他一律是平台資料。"""
    qa = qa_state(request)
    if qa is not None:
        return qa.identity
    engine: AsyncEngine = request.app.state.runtime_engine
    return PlatformIdentity(engine)


async def qa_environment(request: Request) -> None:
    """QA 子應用每個路由的依賴：沒有 QA 狀態（不是 execute 發出的子請求）一律 404。"""
    if qa_state(request) is None:
        raise RuntimeAppError(404, ErrorCode.NOT_FOUND, "找不到請求的資源")
    request.state.environment = "qa"
