"""`AgentRuntime`（jb_one_agents 的 port）的資料庫實作。

- 模型呼叫：補上 model（`agents` 設定）、metadata（task_id、agent_code、project_id、user_id、
  task_budget_remaining_tokens），經 AI Gateway；
  Token／成本累加到 `agent_executions` 並推 `usage.updated`。
- 只讀寫本任務的對話、附件與規格文件（ADR-0004：沒有任何讀正式資料的能力）；服務合約（#52）
  另外唯讀本專案 Application 的程式碼服務清單（名稱、種類、用途，不含程式碼與資料）。
- 每次模型呼叫前檢查取消／接管（`TaskCancelledError`）與 Token 預算；呼叫後已用量超過預算也
  停止（`BudgetExceededError`）。Gateway 回報每月上限時改丟 `AgentError(MONTHLY_BUDGET_CODE)`。
- Metadata 階段（#86）：`load_generation_inputs()` 讀已確認的五份需求文件（父任務 `result.documents`
  指到的那一版）、前面階段的 DSL 片段（同父任務、`order_index` 較小的 succeeded 子任務）、
  應用目前測試版本的 DSL（修改時）；不含任何應用資料列。
- 每個操作用獨立的 session 立即 commit，事件 commit 後才 PUBLISH。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from app.models import (
    AgentExecution,
    AgentTask,
    Application,
    AppVersion,
    Attachment,
    CodeService,
    Conversation,
    Message,
    Specification,
)
from app.models import User as UserModel
from app.services import project_context as contexts
from app.services.agent_tasks import money
from app.services.attachment_files import resolve_stored
from app.services.conversation_access import serialize_messages
from app.services.knowledge_search import principal_for_user, search_knowledge
from app.services.task_events import EventType, publish_events, record_event
from jb_one_agents.agents import (
    REQUIREMENT_DOCUMENTS,
    SERVICE_CONTRACT,
    AgentError,
    AttachmentInput,
    ContractInputs,
    ConversationMessage,
    DocumentRef,
    DocumentType,
    ExistingService,
    KnowledgePassage,
    KnowledgeSearchError,
    ProjectContext,
)
from jb_one_agents.agents.base import GenerationInputs
from jb_one_agents.orchestrator import GENERATION_STAGE_KEYS
from jb_one_llm import (
    BudgetExceededError,
    GatewayError,
    GatewayRequest,
    GatewayResponse,
    MaskResult,
    RequestMetadata,
    StreamDone,
)
from jb_one_worker.runtime import WorkerResources

_NOBODY = uuid.UUID(int=0)

KNOWLEDGE_SEARCH_FAILED = "KNOWLEDGE_SEARCH_FAILED"
KNOWLEDGE_USER_UNAVAILABLE = "KNOWLEDGE_USER_UNAVAILABLE"
MONTHLY_BUDGET_CODE = "AI_MONTHLY_BUDGET_EXCEEDED"
ATTACHMENT_UNREADABLE = "AI_ATTACHMENT_UNREADABLE"


class TaskCancelledError(Exception):
    """任務已要求取消或已被接管：在下一個步驟邊界停止，不再呼叫 Provider。"""


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


def log_entry(entry_type: str, **data: Any) -> dict[str, Any]:
    """`agent_executions.log` 的一筆：{at, type, ...}。"""
    entry: dict[str, Any] = {"at": datetime.now(UTC).isoformat(), "type": entry_type}
    entry.update(_jsonable(data))
    return entry


@dataclass(frozen=True)
class TaskSnapshot:
    id: uuid.UUID
    parent_task_id: uuid.UUID
    project_id: uuid.UUID
    conversation_id: uuid.UUID
    created_by: uuid.UUID | None
    agent_code: str
    stage: str
    name: str
    budget_tokens: int
    max_retries: int = 0

    @classmethod
    def of(cls, task: AgentTask) -> TaskSnapshot:
        assert task.parent_task_id is not None  # noqa: S101 - 只有子任務會執行 Agent
        assert task.conversation_id is not None  # noqa: S101
        assert task.project_id is not None  # noqa: S101 - 對話裡的任務一定有專案
        return cls(
            id=task.id,
            parent_task_id=task.parent_task_id,
            project_id=task.project_id,
            conversation_id=task.conversation_id,
            created_by=task.created_by,
            agent_code=task.agent_code,
            stage=task.stage or task.task_type,
            name=task.name,
            budget_tokens=task.budget_tokens,
            max_retries=task.max_retries,
        )


class DbAgentRuntime:
    def __init__(
        self,
        resources: WorkerResources,
        task: TaskSnapshot,
        *,
        execution_id: uuid.UUID,
        model_name: str | None,
        used_tokens: int = 0,
    ) -> None:
        self._res = resources
        self._task = task
        self._execution_id = execution_id
        self._model_name = model_name
        self._used = used_tokens

    @property
    def used_tokens(self) -> int:
        return self._used

    @property
    def max_retries(self) -> int:
        return self._task.max_retries

    # ---- 事件 ----

    async def _emit(self, session: Any, event_type: EventType, payload: dict[str, Any]) -> Any:
        return await record_event(
            session,
            task_id=self._task.id,
            project_id=self._task.project_id,
            event_type=event_type,
            payload=payload,
        )

    # ---- 模型呼叫 ----

    def _check_budget(self) -> int:
        """模型呼叫前：回傳剩餘 Token；用完丟 `BudgetExceededError`（程式碼階段另外檢查總預算）。"""
        remaining = self._task.budget_tokens - self._used
        if remaining <= 0:
            raise BudgetExceededError(
                f"{self._task.name}的 Token 預算（{self._task.budget_tokens}）已用完，任務停止"
            )
        return remaining

    def _check_used(self) -> None:
        """模型呼叫後：已用量超過預算就停止。"""
        if self._used > self._task.budget_tokens:
            raise BudgetExceededError(
                f"{self._task.name}已用 {self._used} Token，超過預算 {self._task.budget_tokens}，"
                "任務停止"
            )

    def _prepare(self, request: GatewayRequest, service: str | None = None) -> GatewayRequest:
        remaining = self._check_budget()
        return request.model_copy(
            update={
                "model": request.model or self._model_name,
                "max_tokens": min(request.max_tokens, remaining),
                "metadata": RequestMetadata(
                    task_id=self._task.id,
                    agent_code=self._task.agent_code,
                    project_id=self._task.project_id,
                    user_id=self._task.created_by,
                    task_budget_remaining_tokens=remaining,
                    stage=self._task.stage,
                    service=service,
                ),
            }
        )

    async def _check_cancelled(self) -> None:
        async with self._res.session_factory() as session:
            row = (
                await session.execute(
                    select(AgentTask.cancel_requested, AgentTask.status).where(
                        AgentTask.id == self._task.parent_task_id
                    )
                )
            ).one_or_none()
        if row is None or row.cancel_requested or row.status not in ("queued", "running"):
            raise TaskCancelledError(str(self._task.id))

    async def _monthly_budget_reached(self) -> bool:
        try:
            summary = await self._res.gateway.monthly_usage(fresh=True)
        except Exception:
            return False
        return summary.usage.cost_twd >= summary.budget_twd

    async def _call(
        self, request: GatewayRequest, step: str, *, stream: bool, service: str | None = None
    ) -> GatewayResponse:
        await self._check_cancelled()
        prepared = self._prepare(request, service)
        try:
            if stream:
                response: GatewayResponse | None = None
                async for event in self._res.gateway.stream(prepared):
                    if isinstance(event, StreamDone):
                        response = event.response
                assert response is not None  # noqa: S101 - Gateway 保證最後是 StreamDone
            else:
                response = await self._res.gateway.complete(prepared)
        except GatewayError as exc:
            await self.log("llm_error", step=step, code=exc.code, message=exc.message)
            if isinstance(exc, BudgetExceededError) and await self._monthly_budget_reached():
                raise AgentError(MONTHLY_BUDGET_CODE, exc.message) from None
            raise
        tokens = response.usage.input_tokens + response.usage.output_tokens
        self._used += tokens
        self._on_tokens(tokens)
        await self._record_usage(response, step, stream=stream, service=service)
        self._check_used()
        return response

    def _on_tokens(self, tokens: int) -> None:
        """子類別（程式碼階段）累計總預算用。"""

    async def complete(
        self, request: GatewayRequest, *, step: str, service: str | None = None
    ) -> GatewayResponse:
        return await self._call(request, step, stream=False, service=service)

    async def stream_complete(
        self, request: GatewayRequest, *, step: str, service: str | None = None
    ) -> GatewayResponse:
        return await self._call(request, step, stream=True, service=service)

    async def _record_usage(
        self, response: GatewayResponse, step: str, *, stream: bool, service: str | None = None
    ) -> None:
        cost = response.cost_twd or Decimal(0)
        async with self._res.session_factory() as session:
            execution = await session.get(AgentExecution, self._execution_id, with_for_update=True)
            assert execution is not None  # noqa: S101
            execution.token_input += response.usage.input_tokens
            execution.token_output += response.usage.output_tokens
            execution.cost_twd = (execution.cost_twd or Decimal(0)) + cost
            execution.log = [
                *execution.log,
                log_entry(
                    "llm_call",
                    step=step,
                    service=service,
                    call_id=response.call_id,
                    provider=response.provider,
                    model=response.model,
                    input_tokens=response.usage.input_tokens,
                    output_tokens=response.usage.output_tokens,
                    cost_twd=None if response.cost_twd is None else str(response.cost_twd),
                    latency_ms=response.latency_ms,
                    stop_reason=response.stop_reason,
                    masked_hits=response.masked_hits,
                    tool_calls=[call.name for call in response.tool_calls],
                    stream=stream,
                ),
            ]
            await session.flush()
            tree = select(AgentTask.id).where(
                (AgentTask.id == self._task.parent_task_id)
                | (AgentTask.parent_task_id == self._task.parent_task_id)
            )
            total_in, total_out, total_cost = (
                await session.execute(
                    select(
                        func.coalesce(func.sum(AgentExecution.token_input), 0),
                        func.coalesce(func.sum(AgentExecution.token_output), 0),
                        func.coalesce(func.sum(AgentExecution.cost_twd), 0),
                    ).where(AgentExecution.task_id.in_(tree))
                )
            ).one()
            event = await self._emit(
                session,
                "usage.updated",
                {
                    "task_id": self._task.id,
                    "parent_task_id": self._task.parent_task_id,
                    "stage": self._task.stage,
                    "step": step,
                    "service": service,
                    "model": response.model,
                    "input_tokens": response.usage.input_tokens,
                    "output_tokens": response.usage.output_tokens,
                    "cost_twd": money(response.cost_twd),
                    "total_input_tokens": int(total_in),
                    "total_output_tokens": int(total_out),
                    "total_cost_twd": money(Decimal(total_cost)),
                    "budget_tokens": self._task.budget_tokens,
                    "used_tokens": self._used,
                },
            )
            await session.commit()
        await publish_events(self._res.redis, [event])

    def mask(self, text: str) -> MaskResult:
        return self._res.gateway.mask_text(text)

    # ---- 對話與附件（只限本任務的對話）----

    async def load_messages(self) -> list[ConversationMessage]:
        async with self._res.session_factory() as session:
            rows = (
                await session.execute(
                    select(Message, UserModel.username)
                    .outerjoin(UserModel, UserModel.id == Message.author_id)
                    .where(Message.conversation_id == self._task.conversation_id)
                    .order_by(Message.created_at, Message.id)
                )
            ).all()
        return [
            ConversationMessage(
                role=message.role,  # type: ignore[arg-type]
                content=message.content,
                author=username,
                attachment_ids=tuple(uuid.UUID(str(i)) for i in (message.attachments or [])),
            )
            for message, username in rows
        ]

    async def load_attachments(self) -> list[AttachmentInput]:
        async with self._res.session_factory() as session:
            rows = await session.scalars(
                select(Attachment)
                .where(
                    Attachment.conversation_id == self._task.conversation_id,
                    Attachment.message_id.is_not(None),
                )
                .order_by(Attachment.created_at, Attachment.id)
            )
            return [
                AttachmentInput(
                    id=row.id,
                    filename=row.filename,
                    mime=row.mime,
                    extracted_text=row.extracted_text,
                )
                for row in rows
            ]

    async def _attachment(self, attachment_id: uuid.UUID) -> Attachment:
        async with self._res.session_factory() as session:
            attachment = await session.scalar(
                select(Attachment).where(
                    Attachment.id == attachment_id,
                    Attachment.conversation_id == self._task.conversation_id,
                )
            )
        if attachment is None:
            raise LookupError("附件不屬於這段對話")
        return attachment

    async def read_attachment_bytes(self, attachment_id: uuid.UUID) -> bytes:
        attachment = await self._attachment(attachment_id)
        try:
            path = resolve_stored(Path(self._res.settings.attachment_root), attachment.storage_path)
            return await asyncio.to_thread(path.read_bytes)
        except (OSError, ValueError):
            raise AgentError(
                ATTACHMENT_UNREADABLE, f"附件「{attachment.filename}」無法讀取"
            ) from None

    async def save_attachment_text(self, attachment_id: uuid.UUID, text: str) -> None:
        async with self._res.session_factory() as session:
            attachment = await session.scalar(
                select(Attachment)
                .where(
                    Attachment.id == attachment_id,
                    Attachment.conversation_id == self._task.conversation_id,
                )
                .with_for_update()
            )
            if attachment is None:
                raise LookupError("附件不屬於這段對話")
            attachment.extracted_text = text
            await session.commit()

    # ---- 文件與訊息 ----

    async def next_document_version(self, document_type: DocumentType | None = None) -> int:
        """None＝需求文件（六份共用版本號）；給 document_type 時只看同對話的那一類（#52）。"""
        types: tuple[str, ...] = (
            REQUIREMENT_DOCUMENTS if document_type is None else (document_type,)
        )
        async with self._res.session_factory() as session:
            current = await session.scalar(
                select(func.max(Specification.version)).where(
                    Specification.conversation_id == self._task.conversation_id,
                    Specification.document_type.in_(types),
                )
            )
        return int(current or 0) + 1

    async def write_document(
        self,
        document_type: DocumentType,
        *,
        content: str | None = None,
        structured: dict[str, Any] | None = None,
        version: int,
    ) -> DocumentRef:
        from app.services.agent_tasks import specification_item

        async with self._res.session_factory() as session:
            spec = Specification(
                project_id=self._task.project_id,
                conversation_id=self._task.conversation_id,
                source_task_id=self._task.id,
                document_type=document_type,
                content=content,
                structured=structured,
                version=version,
                status="draft",
                supersedes_id=await self._previous_spec_id(session, document_type, version),
            )
            session.add(spec)
            await session.flush()
            await session.refresh(spec)
            events = []
            if document_type != "structured":
                events.append(
                    await self._emit(
                        session,
                        "document.created",
                        {
                            "task_id": self._task.id,
                            "parent_task_id": self._task.parent_task_id,
                            "specification": specification_item(spec).model_dump(mode="json"),
                        },
                    )
                )
            await session.commit()
        await publish_events(self._res.redis, events)
        return DocumentRef(id=spec.id, document_type=document_type, version=spec.version)

    async def post_message(self, content: str) -> None:
        async with self._res.session_factory() as session:
            message = Message(
                conversation_id=self._task.conversation_id,
                role="agent",
                agent_code=self._task.agent_code,
                content=content,
                task_id=self._task.parent_task_id,
            )
            session.add(message)
            await session.flush()
            await session.refresh(message)
            conversation = await session.get(
                Conversation, self._task.conversation_id, with_for_update=True
            )
            if conversation is not None:
                conversation.last_message_at = message.created_at
            data = (await serialize_messages(session, [message], _NOBODY))[0]
            event = await self._emit(
                session, "message.created", {"message": data.model_dump(mode="json")}
            )
            await session.commit()
        await publish_events(self._res.redis, [event])

    async def log(self, entry_type: str, **data: Any) -> None:
        async with self._res.session_factory() as session:
            execution = await session.get(AgentExecution, self._execution_id, with_for_update=True)
            if execution is None:
                return
            execution.log = [*execution.log, log_entry(entry_type, **data)]
            await session.commit()

    # ---- 專案上下文與釐清接續（#28）----

    async def _previous_spec_id(
        self, session: Any, document_type: str, version: int
    ) -> uuid.UUID | None:
        """同對話同類型的上一版（新版本的 `supersedes_id`）。"""
        previous: uuid.UUID | None = await session.scalar(
            select(Specification.id)
            .where(
                Specification.conversation_id == self._task.conversation_id,
                Specification.document_type == document_type,
                Specification.version < version,
            )
            .order_by(Specification.version.desc())
            .limit(1)
        )
        return previous

    async def load_project_context(self) -> ProjectContext:
        async with self._res.session_factory() as session:
            record = await contexts.get_project_context(session, self._task.project_id)
            previous = await contexts.latest_conversation_specifications(
                session, self._task.conversation_id
            )
            documents = contexts.exclude(
                await contexts.context_specifications(session, self._task.project_id),
                {spec.id for spec in previous},
            )
        return ProjectContext(
            summary=record.summary if record is not None and record.summary else None,
            documents=tuple(contexts.to_context_document(s) for s in documents),
            previous=tuple(contexts.to_context_document(s) for s in previous),
            limits=contexts.context_limits(self._res.settings),
        )

    async def save_project_summary(self, summary: str, token_estimate: int) -> None:
        async with self._res.session_factory() as session:
            await contexts.save_summary(
                session,
                self._task.project_id,
                summary,
                token_estimate,
                source_task_id=self._task.parent_task_id,
                updated_by=None,
            )
            await session.commit()
        await self.log("tool", tool="save_project_summary", token_estimate=token_estimate)

    async def load_contract_inputs(self) -> ContractInputs:
        """本對話最新一版服務合約，與本專案 Application 已有的程式碼服務（#52，唯讀）。"""
        async with self._res.session_factory() as session:
            previous = await session.scalar(
                select(Specification)
                .where(
                    Specification.conversation_id == self._task.conversation_id,
                    Specification.document_type == SERVICE_CONTRACT,
                )
                .order_by(Specification.version.desc())
                .limit(1)
            )
            rows = (
                await session.execute(
                    select(CodeService.name, CodeService.kind, CodeService.purpose)
                    .join(Application, Application.id == CodeService.application_id)
                    .where(
                        Application.project_id == self._task.project_id,
                        CodeService.status == "active",
                    )
                    .order_by(CodeService.name)
                )
            ).all()
        await self.log(
            "context", step="contract_inputs", existing_services=len(rows), previous=bool(previous)
        )
        return ContractInputs(
            previous_contract=None if previous is None else contexts.to_context_document(previous),
            existing_services=tuple(
                ExistingService(name=name, kind=kind, purpose=purpose)
                for name, kind, purpose in rows
            ),
        )

    async def load_checkpoint(self) -> dict[str, Any] | None:
        async with self._res.session_factory() as session:
            result = await session.scalar(
                select(AgentTask.result).where(AgentTask.id == self._task.id)
            )
        checkpoint = (result or {}).get("checkpoint")
        return checkpoint if isinstance(checkpoint, dict) else None

    # ---- Metadata 階段的輸入（#86）----

    async def _application(self, session: Any) -> Application:
        application: Application | None = await session.scalar(
            select(Application).where(Application.project_id == self._task.project_id).limit(1)
        )
        if application is None:
            raise AgentError("APP_NOT_FOUND", "找不到這個專案的應用")
        return application

    async def _gate_documents(self, session: Any) -> list[Specification]:
        """這次需求分析產出的那一版文件中，已確認的那幾份。

        以需求分析子任務的 `result.documents` 為準（父任務的 `result` 在「重新執行」時會被清掉）；
        沒有時才用父任務 `result.documents`（閘門時寫入）。
        """
        requirement = await session.scalar(
            select(AgentTask).where(
                AgentTask.parent_task_id == self._task.parent_task_id,
                AgentTask.stage == "requirement",
                AgentTask.status == "succeeded",
            )
        )
        refs = ((requirement.result if requirement is not None else None) or {}).get("documents")
        if not refs:
            parent = await session.get(AgentTask, self._task.parent_task_id)
            refs = ((parent.result if parent is not None else None) or {}).get("documents") or []
        ids = [uuid.UUID(str(ref["id"])) for ref in refs if isinstance(ref, dict) and ref.get("id")]
        if not ids:
            return []
        rows = await session.scalars(
            select(Specification).where(
                Specification.id.in_(ids), Specification.status == "confirmed"
            )
        )
        return list(rows)

    async def _stage_results(self, session: Any) -> dict[str, dict[str, Any]]:
        """前面階段（`order_index` 比本階段小）已成功的 DSL 階段結果：stage → result。"""
        current = await session.scalar(
            select(AgentTask.order_index).where(AgentTask.id == self._task.id)
        )
        rows = await session.scalars(
            select(AgentTask)
            .where(
                AgentTask.parent_task_id == self._task.parent_task_id,
                AgentTask.stage.in_(GENERATION_STAGE_KEYS),
                AgentTask.status == "succeeded",
                AgentTask.order_index < (current if current is not None else 0),
            )
            .order_by(AgentTask.order_index)
        )
        return {row.stage: dict(row.result or {}) for row in rows if row.stage and row.result}

    async def load_generation_inputs(self) -> GenerationInputs:
        async with self._res.session_factory() as session:
            application = await self._application(session)
            specs = await self._gate_documents(session)
            results = await self._stage_results(session)
            previous: AppVersion | None = (
                None
                if application.test_version_id is None
                else await session.get(AppVersion, application.test_version_id)
            )
            record = await contexts.get_project_context(session, self._task.project_id)
            structured = next(
                (s.structured for s in specs if s.document_type == "structured"), None
            )
            documents = tuple(
                contexts.to_context_document(s)
                for s in sorted(specs, key=lambda s: s.document_type)
                if s.document_type != "structured"
            )
            inputs = GenerationInputs(
                app_code=application.code,
                app_name=application.name,
                project_summary=record.summary if record is not None and record.summary else None,
                documents=documents,
                structured=structured,
                fragments={
                    stage: dict(result["dsl_fragment"])
                    for stage, result in results.items()
                    if isinstance(result.get("dsl_fragment"), dict)
                },
                previous_dsl=None if previous is None else dict(previous.dsl),
                previous_version=None if previous is None else previous.version,
            )
        await self.log(
            "context",
            step="generation_inputs",
            documents=len(inputs.documents),
            fragments=sorted(inputs.fragments),
            previous_version=inputs.previous_version,
        )
        return inputs

    # ---- 知識庫檢索（#64）----

    async def search_knowledge(self, query: str, *, limit: int) -> list[KnowledgePassage]:
        """以任務發起者（`task.created_by`）的可見範圍與本任務的專案檢索知識庫。

        範圍由 `search_knowledge()` 在 SQL 層過濾（部門、分級、啟用中、可送雲端），Agent 無法
        指定身分或放大範圍；命中統計（`hit_count`、`last_hit_at`）與 `llm_calls`
        （帶 agent_code、task_id）都在那一層處理。低於 `knowledge_agent_min_score` 的段落不算命中。
        """
        await self._check_cancelled()
        user_id = self._task.created_by
        if user_id is None:
            raise KnowledgeSearchError(KNOWLEDGE_USER_UNAVAILABLE, "任務沒有發起者，無法檢索知識庫")
        try:
            async with self._res.session_factory() as session:
                principal = await principal_for_user(session, user_id)
                if principal is None:
                    raise KnowledgeSearchError(
                        KNOWLEDGE_USER_UNAVAILABLE, "任務發起者不存在或已停用，無法檢索知識庫"
                    )
                hits = await search_knowledge(
                    session,
                    gateway=self._res.gateway,
                    settings=self._res.settings,
                    query=query,
                    user=principal,
                    project_id=self._task.project_id,
                    limit=limit,
                    agent_code=self._task.agent_code,
                    task_id=self._task.id,
                    min_score=self._res.settings.knowledge_agent_min_score,
                )
        except SQLAlchemyError:
            raise KnowledgeSearchError(KNOWLEDGE_SEARCH_FAILED, "知識庫檢索失敗") from None
        return [
            KnowledgePassage(
                chunk_id=hit.chunk_id,
                document_id=hit.document_id,
                document_title=hit.document_title,
                ordinal=hit.ordinal,
                content=hit.content,
                score=hit.score,
                classification=hit.classification,
            )
            for hit in hits
        ]
