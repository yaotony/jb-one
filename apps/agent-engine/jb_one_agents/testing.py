"""測試用的記憶體版 `AgentRuntime`（不需要資料庫）。

模型呼叫仍經真的 AIGateway（注入 FakeProvider）：

gateway = make_test_gateway(providers=[FakeProvider([...])])
runtime = InMemoryAgentRuntime(gateway, messages=[ConversationMessage("user", "幫我建…")])
result = await run_requirement_agent(runtime)
runtime.documents, runtime.posted, runtime.logs
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from typing import Any

from jb_one_agents.agents.base import (
    REQUIREMENT_DOCUMENTS,
    AttachmentInput,
    ContractInputs,
    ConversationMessage,
    DocumentRef,
    DocumentType,
    ProjectContext,
)
from jb_one_agents.agents.requirement import SUBMIT_TOOL_NAME
from jb_one_llm import (
    AIGateway,
    GatewayRequest,
    GatewayResponse,
    MaskResult,
    RequestMetadata,
    StreamDone,
)
from jb_one_llm.testing import FakeProvider, FakeStep


@dataclass
class StoredDocument:
    id: uuid.UUID
    document_type: str
    version: int
    content: str | None
    structured: dict[str, Any] | None


@dataclass
class InMemoryAgentRuntime:
    gateway: AIGateway
    messages: list[ConversationMessage] = field(default_factory=list)
    attachments: list[AttachmentInput] = field(default_factory=list)
    files: dict[uuid.UUID, bytes] = field(default_factory=dict)
    task_id: uuid.UUID = field(default_factory=uuid.uuid4)
    project_id: uuid.UUID = field(default_factory=uuid.uuid4)
    agent_code: str = "A02"
    budget_tokens: int = 300_000
    existing_version: int = 0
    used_tokens: int = 0
    documents: list[StoredDocument] = field(default_factory=list)
    posted: list[str] = field(default_factory=list)
    saved_texts: dict[uuid.UUID, str] = field(default_factory=dict)
    logs: list[dict[str, Any]] = field(default_factory=list)
    calls: list[tuple[str, GatewayResponse]] = field(default_factory=list)
    # #28：專案上下文、摘要、checkpoint
    project_context: ProjectContext = field(default_factory=ProjectContext)
    summaries: list[tuple[str, int]] = field(default_factory=list)
    checkpoint: dict[str, Any] | None = None
    # #52：服務合約
    contract_inputs: ContractInputs = field(default_factory=ContractInputs)
    retries: int = 2

    def _prepare(self, request: GatewayRequest) -> GatewayRequest:
        remaining = self.budget_tokens - self.used_tokens
        return request.model_copy(
            update={
                "max_tokens": min(request.max_tokens, max(remaining, 1)),
                "metadata": RequestMetadata(
                    task_id=self.task_id,
                    agent_code=self.agent_code,
                    project_id=self.project_id,
                    task_budget_remaining_tokens=max(remaining, 0),
                ),
            }
        )

    def _track(self, step: str, response: GatewayResponse) -> GatewayResponse:
        self.used_tokens += response.usage.input_tokens + response.usage.output_tokens
        self.calls.append((step, response))
        return response

    async def complete(self, request: GatewayRequest, *, step: str) -> GatewayResponse:
        return self._track(step, await self.gateway.complete(self._prepare(request)))

    async def stream_complete(self, request: GatewayRequest, *, step: str) -> GatewayResponse:
        final: GatewayResponse | None = None
        async for event in self.gateway.stream(self._prepare(request)):
            if isinstance(event, StreamDone):
                final = event.response
        assert final is not None  # noqa: S101
        return self._track(step, final)

    def mask(self, text: str) -> MaskResult:
        return self.gateway.mask_text(text)

    async def load_messages(self) -> list[ConversationMessage]:
        return list(self.messages)

    async def load_attachments(self) -> list[AttachmentInput]:
        return list(self.attachments)

    async def read_attachment_bytes(self, attachment_id: uuid.UUID) -> bytes:
        return self.files[attachment_id]

    async def save_attachment_text(self, attachment_id: uuid.UUID, text: str) -> None:
        self.saved_texts[attachment_id] = text

    async def next_document_version(self, document_type: DocumentType | None = None) -> int:
        types = REQUIREMENT_DOCUMENTS if document_type is None else (document_type,)
        stored = [d.version for d in self.documents if d.document_type in types]
        base = self.existing_version if document_type is None else 0
        return max([base, *stored]) + 1

    @property
    def max_retries(self) -> int:
        return self.retries

    async def load_contract_inputs(self) -> ContractInputs:
        return self.contract_inputs

    async def write_document(
        self,
        document_type: DocumentType,
        *,
        content: str | None = None,
        structured: dict[str, Any] | None = None,
        version: int,
    ) -> DocumentRef:
        stored = StoredDocument(uuid.uuid4(), document_type, version, content, structured)
        self.documents.append(stored)
        return DocumentRef(stored.id, document_type, version)

    async def post_message(self, content: str) -> None:
        self.posted.append(content)
        self.messages.append(ConversationMessage("agent", content))

    async def log(self, entry_type: str, **data: Any) -> None:
        self.logs.append({"type": entry_type, **data})

    async def load_project_context(self) -> ProjectContext:
        if self.summaries:
            return replace(self.project_context, summary=self.summaries[-1][0])
        return self.project_context

    async def save_project_summary(self, summary: str, token_estimate: int) -> None:
        self.summaries.append((summary, token_estimate))

    async def load_checkpoint(self) -> dict[str, Any] | None:
        return self.checkpoint

    async def post_user_message(self, content: str) -> None:
        """測試用：模擬使用者在對話中回覆（接續執行前呼叫）。"""
        self.messages.append(ConversationMessage("user", content))


def sample_contract(*services: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    """一份合格的 `submit_service_contract` 輸入（#52）；不給服務＝全部由 DSL 涵蓋。"""
    value: dict[str, Any] = {
        "mode": "new",
        "summary": "設備登錄與借用流程由 DSL 涵蓋；每週工時統計 Excel 需要程式碼服務。",
        "dsl_scope": ["設備登錄、借用申請與主管核准（實體、表單、簽核流程）"],
        "services": list(services),
        "change_summary": "",
        "open_questions": [],
    }
    value.update(overrides)
    return value


def sample_api_service(name: str = "workhour_report", **overrides: Any) -> dict[str, Any]:
    """合約裡的一個 api 服務（DSL 做不到：排程彙總與 Excel 匯出）。"""
    value: dict[str, Any] = {
        "name": name,
        "kind": "api",
        "change": "new",
        "title": "工時統計",
        "purpose": "每週依規則計算各部門工時並產出可下載的 Excel",
        "rationale": "DSL 沒有排程彙總與 Excel 檔案產生的能力",
        "requirement_refs": ["FR-003"],
        "endpoints": [
            {"method": "GET", "path": "/reports/weekly", "summary": "取得週工時統計"},
            {"method": "GET", "path": "/reports/weekly/{week}/excel", "summary": "下載 Excel"},
        ],
        "tables": [{"name": "weekly_hours", "purpose": "每週各部門工時彙總"}],
        "required_secrets": ["HR_API_KEY"],
    }
    value.update(overrides)
    return value


def sample_page_service(name: str = "workhour_page", **overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "name": name,
        "kind": "page",
        "change": "new",
        "purpose": "工時統計圖表頁",
        "rationale": "DSL 的 Dashboard 沒有可互動的趨勢圖",
        "routes": [{"path": "/reports", "title": "工時趨勢"}],
        "api_service": "workhour_report",
    }
    value.update(overrides)
    return value


def sample_requirements(**overrides: Any) -> dict[str, Any]:
    """一份合格的 `submit_requirements` 輸入（假 Provider 腳本用）。"""
    value: dict[str, Any] = {
        "prd": "# 設備管理系統 PRD\n\n## 目標\n集中管理設備借用。",
        "srs": "# SRS\n\n- FR-001 設備登錄",
        "user_stories": "# 使用者故事\n\n- US-001 身為員工，我想要借用設備",
        "acceptance_criteria": "# 驗收條件\n\n- Given 設備可借 When 申請 Then 送主管核准",
        "business_rules": "# 業務規則\n\n- BR-001 借用超過 7 天需主管核准",
        "structured": {
            "summary": "設備登錄、借用與歸還",
            "modules": [
                {"code": "equipment", "name": "設備管理", "features": ["登錄", "盤點"]},
                {"code": "borrow", "name": "借用管理", "features": ["申請", "核准"]},
            ],
            "roles": [
                {"code": "employee", "name": "員工"},
                {"code": "manager", "name": "主管"},
                {"code": "it_admin", "name": "資訊人員"},
            ],
            "processes": [
                {"code": "borrow_flow", "name": "借用流程", "steps": ["申請", "核准", "領取"]}
            ],
            "entities": [
                {
                    "code": "equipment",
                    "name": "設備",
                    "fields": [{"name": "asset_no", "type": "string", "required": True}],
                }
            ],
            "open_issues": [{"question": "借用上限是幾天？", "reason": "影響核准規則"}],
            "conflicts": [],
        },
    }
    value.update(overrides)
    return value


class DemoProvider(FakeProvider):
    """展示用 Provider（CI 的 E2E 與本機 demo；worker 設 `AI_PROVIDER=demo`，P5-g #71）。

    不連任何模型：請求裡有 `submit_requirements` 工具就交出 `sample_requirements()` 的五份文件，
    否則回一段固定的摘要文字。每次任務都會成功，用來驗證工作區 → 任務 → SSE → 文件的整條路。
    """

    def __init__(self) -> None:
        super().__init__()

    async def _run(
        self,
        request: GatewayRequest,
        timeout: float,  # noqa: ASYNC109  # 與 FakeProvider 介面一致
    ) -> FakeStep:
        names = {tool.name for tool in request.tools}
        if SUBMIT_TOOL_NAME in names:
            step = FakeStep.reply(
                "",
                tool_calls=[("toolu_demo_submit", SUBMIT_TOOL_NAME, sample_requirements())],
                input_tokens=1200,
                output_tokens=3400,
            )
        else:
            step = FakeStep.reply(
                "專案摘要（demo）：設備借用與歸還", input_tokens=300, output_tokens=120
            )
        self.script = [step]
        return await super()._run(request, timeout)
