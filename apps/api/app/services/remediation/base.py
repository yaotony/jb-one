"""白名單修復動作的框架（#57）。

每個動作是 `actions/` 底下的一個模組，宣告：

| 屬性／方法 | 意義 |
|---|---|
| `code`、`name`、`description` | 代碼與人話說明（API、前端、給 Agent 的清單都用它） |
| `target_type`、`target_hint` | 目標類型（agent_task／queue／attachment_temp）與 target 該填什麼 |
| `default_hourly_limit` | 每小時上限預設（None＝沿用 `ops_settings.hourly_limit_default`） |
| `suggest_target(incident)` | 從異常紀錄推導建議的 target（沒有就 None） |
| `precheck(ctx)` | 動作前驗證（不能做或不需要做就回 ok=False，**不會執行**） |
| `execute(ctx)` | 執行；要在 commit 之後才能做的事（例如排入 Celery）放 `after_commit` |
| `verify(ctx)` | 動作後驗證（通過才把異常轉 resolved） |

動作只能透過既有的服務（`task_controls`、Redis、附件儲存）做事，**不直接呼叫 Docker API、
不查正式資料**；註冊表（`registry.ACTIONS`）固定在程式碼，API 只能啟用／停用與調上限。
執行流程（白名單、總開關、上限、時間軸、稽核）在 `service.run_action`，人工與 Agent 共用。
"""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar, Literal

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Incident

TargetType = Literal["agent_task", "queue", "attachment_temp"]


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class RemediationDeps:
    """動作需要的外部資源（api 與 worker 各自組裝；測試可以換掉 `enqueue_agent_task`）。"""

    redis: Redis
    attachment_root: Path
    allowed_queues: tuple[str, ...]
    temp_attachment_max_age: timedelta
    task_key_prefix: str
    enqueue_agent_task: Callable[[uuid.UUID], None]
    now: Callable[[], datetime] = _now


@dataclass
class ActionContext:
    session: AsyncSession
    deps: RemediationDeps
    incident: Incident
    target: str
    # precheck → execute → verify 之間傳遞的暫存（例如執行前的數量）
    state: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    summary: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExecutionResult:
    summary: str
    details: dict[str, Any] = field(default_factory=dict)
    after_commit: tuple[Callable[[], Awaitable[None]], ...] = ()


@dataclass(frozen=True)
class VerificationResult:
    passed: bool
    summary: str
    details: dict[str, Any] = field(default_factory=dict)


class RemediationAction(ABC):
    code: ClassVar[str]
    name: ClassVar[str]
    description: ClassVar[str]
    target_type: ClassVar[TargetType]
    target_hint: ClassVar[str]
    default_hourly_limit: ClassVar[int | None] = None

    def suggest_target(self, incident: Incident) -> str | None:
        return None

    @abstractmethod
    async def precheck(self, ctx: ActionContext) -> CheckResult: ...

    @abstractmethod
    async def execute(self, ctx: ActionContext) -> ExecutionResult: ...

    @abstractmethod
    async def verify(self, ctx: ActionContext) -> VerificationResult: ...
