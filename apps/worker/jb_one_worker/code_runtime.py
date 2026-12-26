"""程式碼階段的 `CodeRuntime`（jb_one_agents 的 port）資料庫實作（#53）。

在 `DbAgentRuntime`（模型呼叫、日誌、對話訊息）之上加：

- **合約與應用**：已確認的服務合約（架構設計子任務 `result.contract_id`，必須是 confirmed）、
  本專案的 Application（`gitea_repo`、`code`）、已確認的 DSL（測試版，否則正式版）。
- **Gitea**：只用該應用 repo 的 Agent token（`load_repo_token` 解密），沒有管理 token。
- **建置**：`upsert_service` → `create_build(trigger="agent", task_id=本階段子任務)` → 交給 sandbox
  佇列（`enqueue_build`）→ 輪詢 `code_service_builds` 到 passed／failed。等待受**建置總時限**
  （`CODE_BUILD_TOTAL_TIMEOUT_SECONDS`，同一個父任務所有建置合計）限制；每次輪詢都檢查取消，
  取消後不再觸發新的建置、也不再呼叫模型。
- **Token 總預算**：同一次生成所有程式碼階段合計不超過 `CODE_GENERATION_TOKEN_BUDGET`
  （另外還有各階段自己的 `agents.token_budget`）。「一次生成」＝worker 這次接手父任務起算
  （父任務 `input.code_run_started_at`：合約確認、重新執行、PR 意見各是一次），建置總時限同理，
  所以預算用完後重新執行或留 PR 意見還能再跑。
- **服務進度**：父任務 `input.code_services[<服務>] = {branch, pr_number, pr_url}`；
  PR 意見在本階段子任務 `input.revisions`。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from jb_one_git import GitClient
from sqlalchemy import func, select

from app.core.crypto import SecretCipher
from app.models import (
    AgentExecution,
    AgentTask,
    Application,
    AppVersion,
    CodeService,
    CodeServiceBuild,
    Specification,
)
from app.models.code_service import TERMINAL_BUILD_STATUSES
from app.services.applications import load_repo_token
from app.services.code_service_builds import emit_build_event, transition
from app.services.code_services import create_build, upsert_service
from app.services.task_events import publish_events
from jb_one_agents.agents import AgentError
from jb_one_agents.agents.architect.contract import parse_service_contract
from jb_one_agents.agents.architect.contract.schema import ContractService, ValidationError
from jb_one_agents.agents.code import (
    BuildOutcome,
    CheckSummary,
    CodeContext,
    Revision,
    ServiceState,
)
from jb_one_agents.orchestrator import CODE_STAGE_KEYS
from jb_one_llm import BudgetExceededError
from jb_one_worker.agent_runtime import DbAgentRuntime, TaskSnapshot
from jb_one_worker.runtime import WorkerResources

CODE_SERVICES_KEY = "code_services"
RUN_STARTED_KEY = "code_run_started_at"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def run_started_at(parent_input: dict[str, Any] | None) -> datetime:
    """這次生成的起點（父任務 `input.code_run_started_at`）；沒有就從頭算。"""
    value = (parent_input or {}).get(RUN_STARTED_KEY)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return _EPOCH
    return _EPOCH


REVISIONS_KEY = "revisions"
ARCHITECTURE_STAGE = "architecture"


def outcome_of(build: CodeServiceBuild, service: str) -> BuildOutcome:
    return BuildOutcome(
        build_id=str(build.id),
        service=service,
        status="passed" if build.status == "passed" else "failed",
        attempt=build.attempt,
        commit=build.git_commit,
        checks=tuple(
            CheckSummary(
                name=str(c.get("name")),
                status=str(c.get("status")),
                summary=str(c.get("summary") or ""),
                details=tuple(str(line) for line in (c.get("details") or [])),
            )
            for c in build.checks
        ),
        error_code=build.error_code,
        error_message=build.error_message,
    )


class DbCodeRuntime(DbAgentRuntime):
    def __init__(
        self,
        resources: WorkerResources,
        task: TaskSnapshot,
        *,
        execution_id: uuid.UUID,
        model_name: str | None,
        used_tokens: int = 0,
        code_used_tokens: int = 0,
        build_seconds_used: float = 0.0,
        agent_enabled: bool = True,
    ) -> None:
        super().__init__(
            resources,
            task,
            execution_id=execution_id,
            model_name=model_name,
            used_tokens=used_tokens,
        )
        self._agent_enabled = agent_enabled
        self._code_used = code_used_tokens
        self._build_seconds = build_seconds_used
        self._git: GitClient | None = None
        self._application_id: uuid.UUID | None = None

    @classmethod
    async def create(
        cls,
        resources: WorkerResources,
        task: TaskSnapshot,
        *,
        execution_id: uuid.UUID,
        model_name: str | None,
        used_tokens: int = 0,
        agent_enabled: bool = True,
    ) -> DbCodeRuntime:
        """建立時算好這次生成已用的程式碼階段 Token 與建置時間（總預算、總時限用）。"""
        async with resources.session_factory() as session:
            parent_input = await session.scalar(
                select(AgentTask.input).where(AgentTask.id == task.parent_task_id)
            )
            since = run_started_at(parent_input)
            code_children = select(AgentTask.id).where(
                AgentTask.parent_task_id == task.parent_task_id,
                AgentTask.stage.in_(sorted(CODE_STAGE_KEYS)),
            )
            tokens = await session.scalar(
                select(
                    func.coalesce(
                        func.sum(AgentExecution.token_input + AgentExecution.token_output), 0
                    )
                ).where(
                    AgentExecution.task_id.in_(code_children),
                    AgentExecution.started_at >= since,
                )
            )
            seconds = await session.scalar(
                select(
                    func.coalesce(
                        func.sum(
                            func.extract(
                                "epoch",
                                func.coalesce(CodeServiceBuild.finished_at, func.now())
                                - CodeServiceBuild.created_at,
                            )
                        ),
                        0,
                    )
                ).where(
                    CodeServiceBuild.task_id.in_(code_children),
                    CodeServiceBuild.created_at >= since,
                )
            )
        return cls(
            resources,
            task,
            execution_id=execution_id,
            model_name=model_name,
            used_tokens=used_tokens,
            code_used_tokens=int(tokens or 0),
            build_seconds_used=float(seconds or 0),
            agent_enabled=agent_enabled,
        )

    # ---- 預算 ----

    @property
    def max_turns(self) -> int:
        return self._res.settings.code_agent_max_turns

    @property
    def agent_enabled(self) -> bool:
        return self._agent_enabled

    def _code_budget(self) -> int:
        return self._res.settings.code_generation_token_budget

    def _check_budget(self) -> int:
        remaining = super()._check_budget()
        total_remaining = self._code_budget() - self._code_used
        if total_remaining <= 0:
            raise BudgetExceededError(
                f"這次生成的程式碼階段已用 {self._code_used} Token，"
                f"達到總預算 {self._code_budget()}，任務停止（PR 保留）"
            )
        return min(remaining, total_remaining)

    def _check_used(self) -> None:
        super()._check_used()
        if self._code_used > self._code_budget():
            raise BudgetExceededError(
                f"這次生成的程式碼階段已用 {self._code_used} Token，"
                f"超過總預算 {self._code_budget()}，任務停止（PR 保留）"
            )

    def _on_tokens(self, tokens: int) -> None:
        self._code_used += tokens

    # ---- 合約、應用、DSL ----

    async def _application(self, session: Any) -> Application:
        application = await session.scalar(
            select(Application).where(Application.project_id == self._task.project_id)
        )
        if application is None:
            raise AgentError(
                "CODE_NO_APPLICATION", "這個專案還沒有 Application，無法產生程式碼服務"
            )
        return application  # type: ignore[no-any-return]

    async def load_code_context(self) -> CodeContext:
        async with self._res.session_factory() as session:
            parent = await session.get(AgentTask, self._task.parent_task_id)
            architecture = await session.scalar(
                select(AgentTask).where(
                    AgentTask.parent_task_id == self._task.parent_task_id,
                    AgentTask.stage == ARCHITECTURE_STAGE,
                )
            )
            contract_id = (architecture.result or {}).get("contract_id") if architecture else None
            spec = None
            if isinstance(contract_id, str):
                spec = await session.get(Specification, uuid.UUID(contract_id))
            if (
                spec is None
                or spec.project_id != self._task.project_id
                or spec.document_type != "service_contract"
                or spec.status != "confirmed"
                or not spec.structured
            ):
                raise AgentError(
                    "CODE_CONTRACT_NOT_CONFIRMED", "找不到已確認的服務合約，無法進入程式碼階段"
                )
            try:
                contract = parse_service_contract(spec.structured)
            except ValidationError:
                raise AgentError(
                    "CODE_CONTRACT_INVALID", "服務合約格式不符，無法進入程式碼階段"
                ) from None
            application = await self._application(session)
            if application.gitea_repo is None:
                raise AgentError(
                    "CODE_REPO_NOT_READY", "應用 repo 還沒建立完成，請先到應用頁重新建立"
                )
            self._application_id = application.id
            dsl: dict[str, Any] | None = None
            for version_id in (application.test_version_id, application.current_version_id):
                if version_id is None:
                    continue
                version = await session.get(AppVersion, version_id)
                if version is not None:
                    dsl = dict(version.dsl)
                    break
            states_raw = ((parent.input or {}) if parent else {}).get(CODE_SERVICES_KEY) or {}
        await self.log(
            "context",
            step="code_context",
            contract_version=spec.version,
            services=[s.name for s in contract.services],
            repo=application.gitea_repo,
            dsl=dsl is not None,
        )
        return CodeContext(
            contract=contract,
            contract_version=spec.version,
            task_ref=str(self._task.parent_task_id),
            repo=application.gitea_repo,
            app_code=application.code,
            dsl=dsl,
            states={name: ServiceState.of(value) for name, value in states_raw.items()},
        )

    # ---- Gitea ----

    async def git_client(self) -> GitClient:
        if self._git is not None:
            return self._git
        key = self._res.settings.secrets_encryption_key
        factory = self._res.git_factory
        if key is None or factory is None:
            raise AgentError(
                "CODE_NOT_CONFIGURED", "worker 尚未設定 SECRETS_ENCRYPTION_KEY，無法讀寫應用 repo"
            )
        async with self._res.session_factory() as session:
            application = await self._application(session)
            token = await load_repo_token(
                session, SecretCipher(key.get_secret_value()), application.id
            )
        if token is None:
            raise AgentError(
                "CODE_REPO_NOT_READY", "應用 repo 的 Agent token 還沒建立，無法讀寫程式碼"
            )
        try:
            self._git = factory(token)
        except Exception as exc:  # 設定錯誤（例如沒有 GITEA_URL）
            raise AgentError("CODE_NOT_CONFIGURED", str(exc)) from None
        return self._git

    async def aclose(self) -> None:
        if self._git is not None:
            try:
                await self._git.aclose()
            finally:
                self._git = None

    # ---- 建置 ----

    def _tree_children(self) -> Any:
        return select(AgentTask.id).where(AgentTask.parent_task_id == self._task.parent_task_id)

    async def run_build(
        self, service: ContractService, *, branch: str, commit: str, pr_number: int | None
    ) -> BuildOutcome:
        await self._check_cancelled()
        limit = self._res.settings.code_build_total_timeout_seconds
        remaining = limit - self._build_seconds
        if remaining <= 0:
            raise AgentError(
                "CODE_BUILD_TIMEOUT",
                f"這次生成的建置總時間已達上限 {limit} 秒，任務停止（PR 保留）",
            )
        async with self._res.session_factory() as session:
            application = await self._application(session)
            row, _ = await upsert_service(
                session, application.id, service.name, service.kind, service.purpose
            )
            previous = await session.scalar(
                select(func.max(CodeServiceBuild.attempt)).where(
                    CodeServiceBuild.service_id == row.id,
                    CodeServiceBuild.task_id.in_(self._tree_children()),
                )
            )
            build = await create_build(
                session,
                row,
                trigger="agent",
                branch=branch,
                commit=commit,
                pr_number=pr_number,
                task_id=self._task.id,
                attempt=int(previous or 0) + 1,
            )
            build_id, service_id = build.id, row.id
            await session.commit()
        try:
            self._res.enqueue_build(build_id)
        except Exception:
            await self._queue_unavailable(build_id, service_id)
        started = time.monotonic()
        try:
            while True:
                async with self._res.session_factory() as session:
                    current = await session.get(CodeServiceBuild, build_id)
                    if current is not None and current.status in TERMINAL_BUILD_STATUSES:
                        return outcome_of(current, service.name)
                await self._check_cancelled()
                if time.monotonic() - started > remaining:
                    raise AgentError(
                        "CODE_BUILD_TIMEOUT",
                        f"等待 {service.name} 的建置超過建置總時限（{limit} 秒），"
                        "任務停止（PR 保留）",
                    )
                await asyncio.sleep(self._res.settings.code_build_poll_seconds)
        finally:
            self._build_seconds += time.monotonic() - started

    async def _queue_unavailable(self, build_id: uuid.UUID, service_id: uuid.UUID) -> None:
        """sandbox 佇列不可用：建置標成 failed（平台問題，不交給 Agent 修）。"""
        async with self._res.session_factory() as session:
            build = await session.get(CodeServiceBuild, build_id, with_for_update=True)
            service = await session.get(CodeService, service_id)
            if build is None or service is None or build.status != "queued":
                return
            application = await session.get(Application, service.application_id)
            assert application is not None  # noqa: S101 - FK CASCADE
            transition(build, "failed")
            build.error_code = "QUEUE_UNAVAILABLE"
            build.error_message = "建置佇列暫時無法使用，建置沒有開始"
            build.finished_at = datetime.now(UTC)
            event = await emit_build_event(session, build, service, application, "build.failed")
            await session.commit()
        await publish_events(self._res.redis, [event])

    async def latest_build(self, service: str) -> BuildOutcome | None:
        async with self._res.session_factory() as session:
            build = await session.scalar(
                select(CodeServiceBuild)
                .join(CodeService, CodeService.id == CodeServiceBuild.service_id)
                .where(
                    CodeService.name == service,
                    CodeServiceBuild.task_id.in_(self._tree_children()),
                )
                .order_by(CodeServiceBuild.created_at.desc(), CodeServiceBuild.attempt.desc())
                .limit(1)
            )
        return None if build is None else outcome_of(build, service)

    # ---- 服務進度與 PR ----

    async def save_service_state(self, service: str, state: ServiceState) -> None:
        async with self._res.session_factory() as session:
            parent = await session.get(AgentTask, self._task.parent_task_id, with_for_update=True)
            if parent is None:
                return
            data = dict(parent.input or {})
            services = dict(data.get(CODE_SERVICES_KEY) or {})
            services[service] = state.to_dict()
            data[CODE_SERVICES_KEY] = services
            parent.input = data
            await session.commit()

    async def pull_request_opened(self, service: str, state: ServiceState) -> None:
        await self.save_service_state(service, state)
        async with self._res.session_factory() as session:
            event = await self._emit(
                session,
                "pr.opened",
                {
                    "task_id": self._task.id,
                    "parent_task_id": self._task.parent_task_id,
                    "stage": self._task.stage,
                    "service": service,
                    "pr_number": state.pr_number,
                    "pr_url": state.pr_url,
                    "branch": state.branch,
                },
            )
            await session.commit()
        await publish_events(self._res.redis, [event])

    async def pending_revisions(self, service: str) -> list[Revision]:
        async with self._res.session_factory() as session:
            task_input = await session.scalar(
                select(AgentTask.input).where(AgentTask.id == self._task.id)
            )
        return [
            Revision(
                id=str(item.get("id")),
                service=service,
                body=str(item.get("body") or ""),
                author=item.get("author"),
            )
            for item in (task_input or {}).get(REVISIONS_KEY) or []
            if item.get("service") == service and item.get("status") == "pending"
        ]

    async def complete_revisions(self, service: str, ids: list[str]) -> None:
        async with self._res.session_factory() as session:
            task = await session.get(AgentTask, self._task.id, with_for_update=True)
            if task is None:
                return
            data = dict(task.input or {})
            data[REVISIONS_KEY] = [
                {**item, "status": "done"}
                if item.get("service") == service and str(item.get("id")) in ids
                else item
                for item in data.get(REVISIONS_KEY) or []
            ]
            task.input = data
            await session.commit()
        await self.log("revision", service=service, completed=ids)
