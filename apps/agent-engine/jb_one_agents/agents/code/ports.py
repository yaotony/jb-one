"""程式碼階段（#53）的執行環境介面：A05／A06／A07 與建置與檢查階段只依賴這裡的 `CodeRuntime`。

`CodeRuntime` 是 `AgentRuntime` 再加上程式碼階段需要的能力，worker 的實作是
`jb_one_worker.code_runtime.DbCodeRuntime`，測試用 `jb_one_agents.testing.InMemoryCodeRuntime`：

- `git_client()`：只限這個應用 repo 的 Gitea client（Agent token；ADR-0006）。Agent 不直接用它，
  一律經 `jb_one_agents.tools.code.CodeTools`（分支與路徑限制、每次呼叫寫執行日誌）。
- `run_build()`：建立 `code_service_builds`（trigger=agent、帶 task_id）、交給 sandbox-worker、
  等到 passed／failed（受建置總時限限制）。Agent 拿不到 Docker 或 Sandbox runner 本身。
- 服務進度（feature branch、PR）存在父任務的 `input.code_services`，重新執行與 PR 意見都從這裡接續。

沒有任何資料庫、shell、網路的能力交給模型（ADR-0004／0005）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from jb_one_agents.agents.architect.contract.schema import ContractService, ServiceContractOutput
from jb_one_agents.agents.base import AgentRuntime
from jb_one_git import GitClient

BuildStatus = Literal["passed", "failed"]

# 平台這一端的問題（不是服務程式碼的錯）：不交給 Agent 修正，任務直接失敗。
# 來源：SANDBOX_UNAVAILABLE（jb_one_sandbox）、REPO_NOT_READY／INTERNAL_ERROR（worker builds.py）、
# QUEUE_UNAVAILABLE（佇列不可用）、STALE_BUILD（api 的重試把卡住的建置標失敗）、
# SECURITY_DB_STALE（P5-c #74：弱點資料庫過期或不存在，要等 ops-worker 更新）。
# 資安掃描沒過（semgrep／trivy_image／gitleaks 有達門檻的 finding）是 CHECKS_FAILED，交給 Agent 修。
# SANDBOX_BUILD_FAILED、SANDBOX_SOURCE_INVALID、CHECKS_FAILED 是程式碼本身的問題，交給 Agent 修。
PLATFORM_BUILD_ERRORS: frozenset[str] = frozenset(
    {
        "SANDBOX_UNAVAILABLE",
        "QUEUE_UNAVAILABLE",
        "REPO_NOT_READY",
        "INTERNAL_ERROR",
        "STALE_BUILD",
        "SECURITY_DB_STALE",
    }
)


@dataclass(frozen=True)
class ServiceState:
    """一個服務在這次生成的進度（父任務 `input.code_services[<name>]`）。"""

    branch: str | None = None
    pr_number: int | None = None
    pr_url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"branch": self.branch, "pr_number": self.pr_number, "pr_url": self.pr_url}

    @classmethod
    def of(cls, data: Mapping[str, Any] | None) -> ServiceState:
        data = data or {}
        number = data.get("pr_number")
        return cls(
            branch=data.get("branch") if isinstance(data.get("branch"), str) else None,
            pr_number=number if isinstance(number, int) else None,
            pr_url=data.get("pr_url") if isinstance(data.get("pr_url"), str) else None,
        )


@dataclass(frozen=True)
class CheckSummary:
    name: str
    status: str
    summary: str
    details: tuple[str, ...] = ()


@dataclass(frozen=True)
class BuildOutcome:
    """一次建置與檢查的結果（`code_service_builds` 的摘要）。"""

    build_id: str
    service: str
    status: BuildStatus
    attempt: int
    commit: str
    checks: tuple[CheckSummary, ...] = ()
    error_code: str | None = None
    error_message: str | None = None

    @property
    def passed(self) -> bool:
        return self.status == "passed"

    @property
    def failed_checks(self) -> tuple[CheckSummary, ...]:
        return tuple(c for c in self.checks if c.status == "failed")

    @property
    def platform_error(self) -> bool:
        """Sandbox、佇列、repo 這些平台問題：修程式碼沒有用。"""
        return self.status == "failed" and (self.error_code or "") in PLATFORM_BUILD_ERRORS

    def to_dict(self) -> dict[str, Any]:
        return {
            "build_id": self.build_id,
            "service": self.service,
            "status": self.status,
            "attempt": self.attempt,
            "commit": self.commit,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "checks": [
                {
                    "name": c.name,
                    "status": c.status,
                    "summary": c.summary,
                    "details": list(c.details),
                }
                for c in self.checks
            ],
        }


@dataclass(frozen=True)
class Revision:
    """Owner 在平台對 PR 留的意見（`POST /services/{id}/pull-requests/{n}/comments`）。"""

    id: str
    service: str
    body: str
    author: str | None = None


@dataclass(frozen=True)
class CodeContext:
    """程式碼階段的輸入（唯讀）。

    - `contract`：已確認的服務合約（`parse_service_contract`）
    - `task_ref`：父任務 id（feature branch 名稱用）
    - `repo`：應用 repo（`owner/name`）；`app_code`：應用代碼
    - `dsl`：已確認的 Application DSL（測試版或正式版），沒有就 None
    - `states`：各服務目前的 branch／PR（重新執行或 PR 意見時接續）
    """

    contract: ServiceContractOutput
    contract_version: int
    task_ref: str
    repo: str
    app_code: str
    dsl: dict[str, Any] | None = None
    states: Mapping[str, ServiceState] = field(default_factory=dict)

    def service(self, name: str) -> ContractService:
        for service in self.contract.services:
            if service.name == name:
                return service
        raise KeyError(name)

    def state(self, name: str) -> ServiceState:
        return self.states.get(name) or ServiceState()


def require_agent_enabled(runtime: CodeRuntime, agent_name: str, services: list[str]) -> None:
    """有工作才要求 Agent 已啟用；停用 → `AgentError("AI_AGENT_DISABLED")`。"""
    from jb_one_agents.agents.base import AgentError

    if services and not runtime.agent_enabled:
        raise AgentError(
            "AI_AGENT_DISABLED",
            f"{agent_name} 目前停用（要處理 {'、'.join(services)}），請聯絡資訊中心啟用後重新執行",
        )


class CodeRuntime(AgentRuntime, Protocol):
    """程式碼階段的執行環境（AgentRuntime＋下列能力）。"""

    @property
    def max_turns(self) -> int:
        """一次「寫程式」的工具迴圈最多幾輪模型呼叫（worker 設定 `CODE_AGENT_MAX_TURNS`）。"""
        ...

    @property
    def agent_enabled(self) -> bool:
        """這個階段的 Agent 在 `agents` 表是否啟用。合約裡有它要處理的服務時才檢查
        （`require_agent_enabled`）：沒有工作的階段就算 Agent 停用也直接 succeeded。"""
        ...

    async def load_code_context(self) -> CodeContext: ...

    async def git_client(self) -> GitClient:
        """只限這個應用 repo 的 Gitea client（Agent token）。"""
        ...

    async def run_build(
        self, service: ContractService, *, branch: str, commit: str, pr_number: int | None
    ) -> BuildOutcome:
        """建立建置（trigger=agent、帶 task_id；attempt 由 runtime 依同任務同服務遞增）、交給
        sandbox-worker 並等到結束。超過建置總時限丟 `AgentError("CODE_BUILD_TIMEOUT")`；
        任務被取消丟 `TaskCancelledError`（不會再觸發新的建置）。"""
        ...

    async def latest_build(self, service: str) -> BuildOutcome | None:
        """這次生成裡這個服務最近一次建置（沒有就 None）。"""
        ...

    async def save_service_state(self, service: str, state: ServiceState) -> None: ...

    async def pull_request_opened(self, service: str, state: ServiceState) -> None:
        """存服務進度並推 `pr.opened` 事件。"""
        ...

    async def pending_revisions(self, service: str) -> list[Revision]: ...

    async def complete_revisions(self, service: str, ids: list[str]) -> None: ...
