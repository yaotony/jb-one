"""測試用的記憶體版 `AgentRuntime`（不需要資料庫）。

模型呼叫仍經真的 AIGateway（注入 FakeProvider）：

gateway = make_test_gateway(providers=[FakeProvider([...])])
runtime = InMemoryAgentRuntime(gateway, messages=[ConversationMessage("user", "幫我建…")])
result = await run_requirement_agent(runtime)
runtime.documents, runtime.posted, runtime.logs

四個 DSL Agent（#86）：`sample_fragments()` 是從 `jb_one_dsl.mvp_example()` 拆出的四個階段提交內容
（組起來通過 `validate`），`InMemoryAgentRuntime.generation_inputs` 設定它們的輸入
（`sample_generation_inputs(stage)` 一次備好），`sample_submit_step(stage)` 是假 Provider 的
提交腳本；
`app_release` 用 `InMemoryAppReleaseRuntime`（dry-run、部署結果可設定）。

自動化流程（A08，P6-g2 #72）用 `InMemoryAutomationRuntime`：`automation_inputs` 預設是 MVP 範例的
DSL 與一份提到「通知、逾期提醒」的需求文件（`sample_automation_inputs()`），`save_flow_drafts`
照平台的規則在記憶體裡建草稿與新版本（`flows`）；`sample_automation_fragment()` 是合格的提交內容。

Maintenance Agent（A12）用 `InMemoryMaintenanceRuntime`：日誌、指標、任務、部署與白名單動作的
結果都可以設定（`action_outcomes`），`reports`／`executed` 記錄 Agent 寫了什麼、要求執行了什麼。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from jb_one_agents.agents.architect.contract import SUBMIT_CONTRACT_TOOL_NAME
from jb_one_agents.agents.architect.dsl import SUBMIT_APP_SKELETON_TOOL_NAME
from jb_one_agents.agents.base import (
    REQUIREMENT_DOCUMENTS,
    AttachmentInput,
    ContextDocument,
    ContractInputs,
    ConversationMessage,
    DocumentRef,
    DocumentType,
    GenerationInputs,
    KnowledgePassage,
    ProjectContext,
)
from jb_one_agents.agents.database.dsl import SUBMIT_DATA_MODEL_TOOL_NAME
from jb_one_agents.agents.generation.fragments import derive_skeleton, example_dsl
from jb_one_agents.agents.generation.release import (
    AppReleaseInputs,
    DeployOutcome,
    DryRunOutcome,
)
from jb_one_agents.agents.maintenance.base import (
    ActionInfo,
    ActionOutcome,
    DeploymentRecord,
    IncidentContext,
    LogLine,
    MetricPoint,
    SourceUnavailableError,
    TaskRecord,
)
from jb_one_agents.agents.requirement import SUBMIT_TOOL_NAME
from jb_one_agents.agents.ui import SUBMIT_PAGES_TOOL_NAME
from jb_one_agents.agents.workflow import SUBMIT_APPROVALS_TOOL_NAME
from jb_one_agents.agents.workflow.automation import (
    SUBMIT_AUTOMATION_TOOL_NAME,
    AutomationInputs,
    ExistingAgentFlow,
    FlowDraft,
    SavedFlow,
    sample_automation_fragment,
)
from jb_one_llm import (
    AIGateway,
    BudgetExceededError,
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
    # #86：DSL Agent 的輸入（沒設定時用 `default_generation_inputs()`）
    generation_inputs: GenerationInputs | None = None
    # #64：知識庫（`knowledge` 是「這位發起者可見」的檢索結果；`knowledge_error` 模擬檢索失敗）
    knowledge: list[KnowledgePassage] = field(default_factory=list)
    knowledge_error: Exception | None = None
    knowledge_queries: list[str] = field(default_factory=list)

    stage: str | None = None

    def _prepare(self, request: GatewayRequest, service: str | None = None) -> GatewayRequest:
        remaining = self.budget_tokens - self.used_tokens
        if remaining <= 0:
            raise BudgetExceededError(f"Token 預算（{self.budget_tokens}）已用完")
        return request.model_copy(
            update={
                "max_tokens": min(request.max_tokens, max(remaining, 1)),
                "metadata": RequestMetadata(
                    task_id=self.task_id,
                    agent_code=self.agent_code,
                    project_id=self.project_id,
                    task_budget_remaining_tokens=max(remaining, 0),
                    stage=self.stage,
                    service=service,
                ),
            }
        )

    def _track(self, step: str, response: GatewayResponse) -> GatewayResponse:
        self.used_tokens += response.usage.input_tokens + response.usage.output_tokens
        self.calls.append((step, response))
        return response

    async def complete(
        self, request: GatewayRequest, *, step: str, service: str | None = None
    ) -> GatewayResponse:
        return self._track(step, await self.gateway.complete(self._prepare(request, service)))

    async def stream_complete(
        self, request: GatewayRequest, *, step: str, service: str | None = None
    ) -> GatewayResponse:
        final: GatewayResponse | None = None
        async for event in self.gateway.stream(self._prepare(request, service)):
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

    async def load_generation_inputs(self) -> GenerationInputs:
        return self.generation_inputs or default_generation_inputs()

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

    async def search_knowledge(self, query: str, *, limit: int) -> list[KnowledgePassage]:
        self.knowledge_queries.append(query)
        if self.knowledge_error is not None:
            raise self.knowledge_error
        return list(self.knowledge[:limit])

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


# ---- Maintenance Agent（A12，#57）----


def sample_incident(**overrides: Any) -> IncidentContext:
    moment = datetime(2026, 12, 25, 1, 0, tzinfo=UTC)
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "rule_code": "task_stuck",
        "target": str(uuid.uuid4()),
        "severity": "high",
        "status": "diagnosing",
        "source": "internal",
        "service": "worker",
        "application_id": None,
        "title": "Agent 任務卡住：AI 生成",
        "summary": "需求分析（A02）已執行 25 分鐘，超過逾時設定 600 秒的 2 倍",
        "first_seen": moment,
        "last_seen": moment,
        "occurrence_count": 1,
        "details": {},
    }
    values.update(overrides)
    return IncidentContext(**values)


def sample_actions(*, suggested_target: str | None = None) -> list[ActionInfo]:
    return [
        ActionInfo(
            "rerun_task",
            "重跑卡住或逾時的任務",
            "把卡住或逾時失敗的 Agent 任務重新排入佇列（同一個任務最多一次）",
            "agent_task",
            "父任務 id",
            True,
            suggested_target,
        ),
        ActionInfo(
            "purge_expired_queue",
            "清除過期的佇列訊息",
            "刪掉佇列裡已過期（expires 已過）的 Celery 訊息",
            "queue",
            "佇列名稱（agents、ops）",
            True,
        ),
        ActionInfo(
            "release_temp_attachments",
            "釋放過期的附件暫存檔",
            "刪掉上傳後沒有送出、超過保留時間的附件暫存檔",
            "attachment_temp",
            "固定為 attachments",
            True,
            "attachments",
        ),
    ]


def sample_diagnosis(**overrides: Any) -> dict[str, Any]:
    """一份合格的 `submit_diagnosis` 輸入（假 Provider 腳本用）。"""
    value: dict[str, Any] = {
        "diagnosis": {
            "category": "platform",
            "root_cause": "worker 在模型呼叫中途失去回應，任務停在 running 沒有結束",
            "evidence": [
                {"source": "logs", "detail": "01:00 起 worker 沒有任何 agent_stage_finished 日誌"},
                {"source": "tasks", "detail": "任務 running 已 25 分鐘，逾時設定 600 秒"},
            ],
            "impact": "一個 AI 生成任務停住，使用者等不到需求文件",
            "confidence": 0.8,
            "summary": "worker 中途失去回應導致任務卡住，重跑一次即可",
        },
        "decision": "remediate",
        "needs_data_reason": None,
        "recommended_actions": [
            {"action_code": "rerun_task", "target": None, "reason": "卡住的任務可以安全重跑一次"}
        ],
    }
    value.update(overrides)
    return value


@dataclass
class InMemoryMaintenanceRuntime:
    gateway: AIGateway
    incident: IncidentContext = field(default_factory=sample_incident)
    actions: list[ActionInfo] = field(default_factory=sample_actions)
    auto_enabled: bool = True
    logs_by_service: dict[str, list[LogLine]] = field(default_factory=dict)
    metrics: dict[str, list[MetricPoint]] = field(default_factory=dict)
    task_records: list[TaskRecord] = field(default_factory=list)
    deployments: list[DeploymentRecord] = field(default_factory=list)
    unavailable: set[str] = field(default_factory=set)
    """設定 `{"logs", "metrics", "tasks", "deployments"}` 中的來源查詢失敗。"""
    action_outcomes: dict[str, ActionOutcome] = field(default_factory=dict)
    task_id: uuid.UUID = field(default_factory=uuid.uuid4)
    budget_tokens: int = 200_000
    used_tokens: int = 0
    reports: list[dict[str, Any]] = field(default_factory=list)
    executed: list[tuple[str, str, str]] = field(default_factory=list)
    queries: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    logs: list[dict[str, Any]] = field(default_factory=list)
    calls: list[tuple[str, GatewayResponse]] = field(default_factory=list)

    async def complete(self, request: GatewayRequest, *, step: str) -> GatewayResponse:
        remaining = self.budget_tokens - self.used_tokens
        if remaining <= 0:
            raise BudgetExceededError(f"Token 預算（{self.budget_tokens}）已用完，任務停止")
        prepared = request.model_copy(
            update={
                "max_tokens": min(request.max_tokens, remaining),
                "metadata": RequestMetadata(
                    task_id=self.task_id,
                    agent_code="A12",
                    task_budget_remaining_tokens=remaining,
                ),
            }
        )
        response = await self.gateway.complete(prepared)
        self.used_tokens += response.usage.input_tokens + response.usage.output_tokens
        self.calls.append((step, response))
        if self.used_tokens > self.budget_tokens:
            raise BudgetExceededError(
                f"已用 {self.used_tokens} Token，超過預算 {self.budget_tokens}，任務停止"
            )
        return response

    async def log(self, entry_type: str, **data: Any) -> None:
        self.logs.append({"type": entry_type, **data})

    async def load_incident(self) -> IncidentContext:
        return self.incident

    async def available_actions(self) -> list[ActionInfo]:
        return list(self.actions)

    async def auto_remediation_enabled(self) -> bool:
        return self.auto_enabled

    def _check(self, source: str) -> None:
        if source in self.unavailable:
            raise SourceUnavailableError(f"{source} 暫時無法連線（FakeError）")

    async def query_logs(
        self,
        *,
        service: str,
        contains: str | None,
        level: str | None,
        start: datetime,
        end: datetime,
        limit: int,
    ) -> list[LogLine]:
        self.queries.append(("logs", {"service": service, "contains": contains, "level": level}))
        self._check("logs")
        lines = self.logs_by_service.get(service, [])
        if contains:
            lines = [line for line in lines if contains in line.line]
        if level:
            lines = [line for line in lines if line.level == level]
        return lines[:limit]

    async def query_metrics(self, promql: str) -> list[MetricPoint]:
        self.queries.append(("metrics", {"promql": promql}))
        self._check("metrics")
        return list(self.metrics.get(promql, []))

    async def query_task_records(
        self, *, task_id: uuid.UUID | None, agent_code: str | None, limit: int
    ) -> list[TaskRecord]:
        self.queries.append(("tasks", {"task_id": task_id, "agent_code": agent_code}))
        self._check("tasks")
        rows = [
            r
            for r in self.task_records
            if (task_id is None or task_id in (r.id, r.parent_task_id))
            and (agent_code is None or r.agent_code == agent_code)
        ]
        return rows[:limit]

    async def query_deployments(
        self, *, service: str | None, application_id: str | None, limit: int
    ) -> list[DeploymentRecord]:
        self.queries.append(("deployments", {"service": service}))
        self._check("deployments")
        return self.deployments[:limit]

    async def report_diagnosis(self, report: dict[str, Any]) -> None:
        self.reports.append(report)

    async def execute_action(self, code: str, target: str, reason: str) -> ActionOutcome:
        self.executed.append((code, target, reason))
        outcome = self.action_outcomes.get(code)
        if outcome is not None:
            return outcome
        return ActionOutcome(
            remediation_id=uuid.uuid4(),
            action_code=code,
            target=target,
            status="succeeded",
            summary="已執行並通過驗證",
            incident_status="resolved",
        )


# ---- Metadata 階段（#86）----

# 提交工具 → 階段 key
_FRAGMENT_TOOLS: dict[str, str] = {
    SUBMIT_APP_SKELETON_TOOL_NAME: "app_skeleton",
    SUBMIT_DATA_MODEL_TOOL_NAME: "data_model",
    SUBMIT_PAGES_TOOL_NAME: "ui",
    SUBMIT_APPROVALS_TOOL_NAME: "workflow",
}
_STAGE_TOOLS = {stage: tool for tool, stage in _FRAGMENT_TOOLS.items()}
SAMPLE_GENERATION_STAGES: tuple[str, ...] = ("app_skeleton", "data_model", "ui", "workflow")


def sample_fragments(app_code: str = "demo_app") -> dict[str, dict[str, Any]]:
    """四個 DSL 階段的合格提交內容（stage → `submit_xxx` 的輸入，含 `summary`）。

    從 `jb_one_dsl.mvp_example()` 拆出：skeleton 由範例推導（選單群組→模組、approvals 的 states→
    approval_states、permissions 最寬的 scope→row_scopes）。四段 `assemble_dsl()` 後通過
    `validate()`（A2、B 與 compose 煙霧測試共用的假資料）。`app_code` 只用在摘要文字
    （片段沒有 app code，組裝時才填）。每次呼叫都回新的 dict，可以自由修改。
    """
    dsl = example_dsl()  # MVP 範例（含報表：A04 產生 reports，P6-g2 #72）
    name = dsl["app"]["name"]
    return {
        "app_skeleton": {
            "app": {"name": name, "description": dsl["app"]["description"]},
            "roles": dsl["roles"],
            "menu": dsl["menu"],
            "skeleton": derive_skeleton(dsl),
            "summary": f"規劃「{name}」（{app_code}）：1 個實體、3 個角色、7 個頁面與選單",
        },
        "data_model": {
            "entities": dsl["entities"],
            "permissions": dsl["permissions"],
            "summary": "需求單實體 11 個欄位，申請人看本人、主管看本部門、資訊部看全部",
        },
        "ui": {
            "pages": dsl["pages"],
            "dashboards": dsl["dashboards"],
            "reports": dsl["reports"],
            "summary": "需求單列表、提出需求表單、需求單明細、需求總覽儀表板與三份報表",
        },
        "workflow": {
            "approvals": dsl["approvals"],
            "summary": "需求單流程：主管核准（工時超過 40 小時再由資訊部評估）→ 指派 → 處理 → 結案",
        },
    }


def _without_summary(fragment: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in fragment.items() if k != "summary"}


def sample_stored_fragments(
    app_code: str = "demo_app", *, upto: str | None = None
) -> dict[str, dict[str, Any]]:
    """子任務 `result.dsl_fragment` 的樣子（不含 summary）；只有 `upto` 之前的階段。"""
    stored: dict[str, dict[str, Any]] = {}
    for stage, fragment in sample_fragments(app_code).items():
        if stage == upto:
            break
        stored[stage] = _without_summary(fragment)
    return stored


def default_generation_inputs() -> GenerationInputs:
    return sample_generation_inputs(None)


def sample_generation_inputs(
    stage: str | None,
    app_code: str = "demo_app",
    *,
    previous_dsl: dict[str, Any] | None = None,
    previous_version: int | None = None,
) -> GenerationInputs:
    """DSL Agent 的輸入：已確認的需求文件，加上 `stage` 之前各階段的片段（`stage=None`＝沒有）。"""
    documents = (
        ContextDocument(
            uuid.uuid4(),
            "prd",
            1,
            "confirmed",
            content="# IT 工作需求管理系統 PRD\n\n員工提出資訊需求，主管核准後由資訊部處理並結案。",
        ),
        ContextDocument(
            uuid.uuid4(),
            "business_rules",
            1,
            "confirmed",
            content="- 預估工時超過 40 小時需資訊部評估",
        ),
    )
    return GenerationInputs(
        app_code=app_code,
        app_name="IT 工作需求管理系統",
        project_summary="IT 工作需求管理：提出、核准、指派、處理、結案",
        documents=documents,
        structured={"summary": "需求單流程", "modules": [{"code": "request", "name": "需求管理"}]},
        fragments={} if stage is None else sample_stored_fragments(app_code, upto=stage),
        previous_dsl=previous_dsl,
        previous_version=previous_version,
    )


def sample_submit_step(
    stage: str, fragment: Mapping[str, Any] | None = None, *, call_id: str | None = None
) -> FakeStep:
    """假 Provider 的一步：呼叫階段的提交工具（預設交出 `sample_fragments()` 的內容）。"""
    tool = _STAGE_TOOLS[stage]
    payload = dict(fragment) if fragment is not None else sample_fragments()[stage]
    return FakeStep.reply(
        "",
        tool_calls=[(call_id or f"toolu_{stage}", tool, payload)],
        input_tokens=2500,
        output_tokens=1500,
    )


@dataclass
class InMemoryAppReleaseRuntime(InMemoryAgentRuntime):
    """`app_release` 階段的記憶體版 `AppReleaseRuntime`；dry-run、部署結果可設定。

    `versions`／`rejected`／`deployed` 記錄 Agent 做了什麼。
    """

    agent_code: str = "A11"
    release_inputs: AppReleaseInputs | None = None
    dry_run_outcome: DryRunOutcome = field(default_factory=lambda: DryRunOutcome("planned"))
    deploy_outcome: DeployOutcome | None = None
    base_version: int = 0
    versions: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[uuid.UUID] = field(default_factory=list)
    deployed: list[uuid.UUID] = field(default_factory=list)

    async def load_release_inputs(self) -> AppReleaseInputs:
        if self.release_inputs is not None:
            return self.release_inputs
        fragments = sample_stored_fragments()
        return AppReleaseInputs(
            application_id=uuid.uuid4(),
            app_code="demo_app",
            first_generation=True,
            fragments=fragments,
            summaries={
                stage: str(fragment["summary"]) for stage, fragment in sample_fragments().items()
            },
            previous_dsl=None,
            source_specification_id=None,
            documents_version=1,
        )

    async def create_version(
        self, dsl: dict[str, Any], *, change_summary: str, app_name: str | None
    ) -> tuple[uuid.UUID, int]:
        version_id = uuid.uuid4()
        version = self.base_version + len(self.versions) + 1
        self.versions.append(
            {
                "id": version_id,
                "version": version,
                "dsl": dsl,
                "change_summary": change_summary,
                "app_name": app_name,
            }
        )
        return version_id, version

    async def dry_run(self, app_version_id: uuid.UUID) -> DryRunOutcome:
        return self.dry_run_outcome

    async def reject_version(self, app_version_id: uuid.UUID) -> None:
        self.rejected.append(app_version_id)

    async def deploy(self, app_version_id: uuid.UUID) -> DeployOutcome:
        self.deployed.append(app_version_id)
        return self.deploy_outcome or DeployOutcome(uuid.uuid4(), "succeeded")


# ---- 自動化流程（A08，P6-g2 #72）----

AUTOMATION_EVENT_TYPES: tuple[tuple[str, str], ...] = (
    ("specification.confirmed", "規格文件已確認"),
    ("agent_task.completed", "AI 任務完成"),
    ("schedule.tick", "排程觸發"),
    ("record.created", "新增記錄"),
    ("record.closed", "記錄結案"),
    ("approval.submitted", "送出簽核"),
    ("approval.completed", "簽核完成"),
    ("approval.overdue", "簽核逾期"),
)


def sample_automation_inputs(
    *,
    with_signal: bool = True,
    existing: tuple[ExistingAgentFlow, ...] = (),
    latest_request: str | None = None,
) -> AutomationInputs:
    """自動化流程的輸入：MVP 範例的 DSL（含報表）＋需求文件（`with_signal=False` 時不提通知）。"""
    rules = (
        "- 送出後通知主管簽核，逾期未簽要 Email 提醒\n- 每月 1 日寄送各部門需求統計報表給主管"
        if with_signal
        else "- 預估工時超過 40 小時需資訊部評估"
    )
    documents = (
        ContextDocument(
            uuid.uuid4(),
            "prd",
            1,
            "confirmed",
            content="# IT 工作需求管理系統 PRD\n\n員工提出資訊需求，主管核准後由資訊部處理並結案。",
        ),
        ContextDocument(uuid.uuid4(), "business_rules", 1, "confirmed", content=rules),
    )
    return AutomationInputs(
        app_code="demo_app",
        app_name="IT 工作需求管理系統",
        project_summary="IT 工作需求管理：提出、核准、指派、處理、結案",
        documents=documents,
        structured={
            "summary": "需求單流程",
            "processes": [
                {"code": "request_flow", "name": "需求單流程", "steps": ["提出", "核准"]}
            ],
        },
        dsl=example_dsl(),
        app_version=1,
        event_types=AUTOMATION_EVENT_TYPES,
        existing_flows=existing,
        latest_request=latest_request,
    )


@dataclass
class StoredFlow:
    id: uuid.UUID
    key: str
    name: str
    status: str
    trigger_event_type: str
    cron: str | None
    versions: list[dict[str, Any]]
    spec: dict[str, Any]


@dataclass
class InMemoryAutomationRuntime(InMemoryAgentRuntime):
    """`automation` 階段的記憶體版 `AutomationRuntime`；`flows` 記錄寫入的草稿與版本。"""

    agent_code: str = "A08"
    automation_inputs: AutomationInputs | None = None
    flows: dict[str, StoredFlow] = field(default_factory=dict)
    save_error: Exception | None = None

    async def load_automation_inputs(self) -> AutomationInputs:
        base = self.automation_inputs or sample_automation_inputs()
        existing = tuple(
            ExistingAgentFlow(
                id=f.id,
                key=f.key,
                name=f.name,
                status=f.status,
                current_version=len(f.versions),
                active_version=None,
                spec=f.spec,
            )
            for f in self.flows.values()
        )
        return replace(base, existing_flows=existing or base.existing_flows)

    async def save_flow_drafts(self, drafts: Any) -> list[SavedFlow]:
        if self.save_error is not None:
            raise self.save_error
        saved: list[SavedFlow] = []
        for draft in drafts:
            assert isinstance(draft, FlowDraft)  # noqa: S101
            stored = self.flows.get(draft.key)
            if stored is None:
                stored = StoredFlow(
                    uuid.uuid4(),
                    draft.key,
                    draft.name,
                    "draft",
                    draft.trigger_event_type,
                    draft.cron,
                    [{"definition": draft.definition, "note": draft.note}],
                    draft.spec,
                )
                self.flows[draft.key] = stored
                saved.append(SavedFlow(stored.id, draft.key, draft.name, 1, "created", "draft"))
                continue
            same = (
                stored.versions[-1]["definition"] == draft.definition
                and stored.trigger_event_type == draft.trigger_event_type
                and stored.cron == draft.cron
            )
            stored.spec = draft.spec
            if not same:
                stored.versions.append({"definition": draft.definition, "note": draft.note})
                stored.trigger_event_type, stored.cron = draft.trigger_event_type, draft.cron
            saved.append(
                SavedFlow(
                    stored.id,
                    draft.key,
                    draft.name,
                    len(stored.versions),
                    "unchanged" if same else "updated",
                    stored.status,
                )
            )
        return saved


def sample_automation_step(
    fragment: Mapping[str, Any] | None = None, *, call_id: str = "toolu_automation"
) -> FakeStep:
    """假 Provider 的一步：呼叫 `submit_automation_flows`（預設交樣本）。"""
    payload = dict(fragment) if fragment is not None else sample_automation_fragment()
    return FakeStep.reply(
        "",
        tool_calls=[(call_id, SUBMIT_AUTOMATION_TOOL_NAME, payload)],
        input_tokens=3000,
        output_tokens=1800,
    )


class DemoProvider(FakeProvider):
    """展示用 Provider（CI 的 E2E 與本機 demo；worker 設 `AI_PROVIDER=demo`，P5-g #71）。

    不連任何模型：請求裡有 `submit_requirements` 工具就交出 `sample_requirements()` 的五份文件，
    有 `submit_service_contract` 工具就交出 `sample_contract()`（沒有程式碼服務，之後程式碼階段
    跳過），有 `submit_automation_flows`（P6-g2 #72）就交出 `sample_automation_fragment()`，
    有四個 DSL 提交工具（`submit_app_skeleton`、`submit_data_model`、`submit_pages`、
    `submit_approvals`，#86）之一就交出 `sample_fragments()` 的對應內容，否則回一段固定的
    摘要文字。每次任務都會成功，用來驗證工作區 → 任務 → SSE → 文件的
    整條路。
    """

    def __init__(self) -> None:
        super().__init__()

    async def _run(
        self,
        request: GatewayRequest,
        timeout: float,  # noqa: ASYNC109  # 與 FakeProvider 介面一致
    ) -> FakeStep:
        names = {tool.name for tool in request.tools}
        dsl_tool = next((n for n in names if n in _FRAGMENT_TOOLS), None)
        if SUBMIT_AUTOMATION_TOOL_NAME in names:
            step = FakeStep.reply(
                "",
                tool_calls=[
                    (
                        "toolu_demo_automation",
                        SUBMIT_AUTOMATION_TOOL_NAME,
                        sample_automation_fragment(),
                    )
                ],
                input_tokens=3000,
                output_tokens=1800,
            )
        elif dsl_tool is not None:
            step = FakeStep.reply(
                "",
                tool_calls=[
                    (
                        f"toolu_demo_{dsl_tool}",
                        dsl_tool,
                        sample_fragments()[_FRAGMENT_TOOLS[dsl_tool]],
                    )
                ],
                input_tokens=2500,
                output_tokens=1500,
            )
        elif SUBMIT_CONTRACT_TOOL_NAME in names:
            step = FakeStep.reply(
                "",
                tool_calls=[("toolu_demo_contract", SUBMIT_CONTRACT_TOOL_NAME, sample_contract())],
                input_tokens=2000,
                output_tokens=800,
            )
        elif SUBMIT_TOOL_NAME in names:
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


# ---- 程式碼階段（#53）----


@dataclass
class InMemoryCodeRuntime(InMemoryAgentRuntime):
    """程式碼階段的記憶體版 `CodeRuntime`：Gitea 用 `FakeGitClient`，建置直接呼叫注入的
    Sandbox runner（`FakeSandbox().factory`，與 sandbox-worker 同一個 `RunnerFactory` 介面）。

    git = FakeGitClient(); await git.create_repo("it_request")
    runtime = InMemoryCodeRuntime(gateway, git=git, runner_factory=FakeSandbox().factory,
                                  contract=parse_service_contract(sample_contract(...)),
                                  repo="jb-one-apps/it_request", stage="backend", agent_code="A06")
    """

    git: Any = None
    runner_factory: Any = None
    contract: Any = None
    contract_version: int = 1
    repo: str = "jb-one-apps/demo_app"
    app_code: str = "demo_app"
    task_ref: str = field(default_factory=lambda: str(uuid.uuid4()))
    dsl: dict[str, Any] | None = None
    states: dict[str, Any] = field(default_factory=dict)
    builds: list[Any] = field(default_factory=list)
    revisions: dict[str, list[Any]] = field(default_factory=dict)
    completed_revisions: list[str] = field(default_factory=list)
    pr_events: list[tuple[str, Any]] = field(default_factory=list)
    turns: int = 25
    build_log: list[str] = field(default_factory=list)
    enabled: bool = True

    @property
    def max_turns(self) -> int:
        return self.turns

    @property
    def agent_enabled(self) -> bool:
        return self.enabled

    async def load_code_context(self) -> Any:
        from jb_one_agents.agents.code.ports import CodeContext

        return CodeContext(
            contract=self.contract,
            contract_version=self.contract_version,
            task_ref=self.task_ref,
            repo=self.repo,
            app_code=self.app_code,
            dsl=self.dsl,
            states=dict(self.states),
        )

    async def git_client(self) -> Any:
        return self.git

    async def run_build(
        self, service: Any, *, branch: str, commit: str, pr_number: int | None
    ) -> Any:
        from jb_one_agents.agents.code.ports import BuildOutcome, CheckSummary
        from jb_one_sandbox import BUILD, CheckResult, SandboxError, ServiceSpec

        attempt = 1 + max((b.attempt for b in self.builds if b.service == service.name), default=0)
        spec = ServiceSpec(service.name, service.kind, attempt=attempt)
        runner = self.runner_factory(self.git, self.build_log.append)
        error_code: str | None = None
        error_message: str | None = None
        try:
            image = await runner.build(self.repo, commit, spec)
        except SandboxError as exc:
            results = [CheckResult(BUILD, "failed", exc.message, exc.details)]
            error_code, error_message = exc.code, exc.message
        else:
            try:
                results = [
                    CheckResult(BUILD, "passed", "image 建置完成"),
                    *await runner.run_checks(image, spec),
                ]
            finally:
                await runner.release(image)
        failed = [r.name for r in results if r.status == "failed"]
        if failed and error_code is None:
            error_code, error_message = "CHECKS_FAILED", f"品質檢查未通過：{'、'.join(failed)}"
        outcome = BuildOutcome(
            build_id=str(uuid.uuid4()),
            service=service.name,
            status="failed" if failed else "passed",
            attempt=attempt,
            commit=commit,
            checks=tuple(CheckSummary(r.name, r.status, r.summary, r.details) for r in results),
            error_code=error_code,
            error_message=error_message,
        )
        self.builds.append(outcome)
        return outcome

    async def latest_build(self, service: str) -> Any:
        found = [b for b in self.builds if b.service == service]
        return found[-1] if found else None

    async def save_service_state(self, service: str, state: Any) -> None:
        self.states[service] = state

    async def pull_request_opened(self, service: str, state: Any) -> None:
        self.states[service] = state
        self.pr_events.append((service, state))

    async def pending_revisions(self, service: str) -> list[Any]:
        return [r for r in self.revisions.get(service, []) if r.id not in self.completed_revisions]

    async def complete_revisions(self, service: str, ids: list[str]) -> None:
        self.completed_revisions.extend(ids)


def code_turn(
    files: Mapping[str, str | None],
    summary: str = "依合約完成實作",
    *,
    call_id: str = "toolu_code",
    message: str = "feat: AI 實作",
    branch: str | None = None,
    input_tokens: int = 1500,
    output_tokens: int = 2500,
) -> FakeStep:
    """一輪模型回覆：`repo_write_files` 寫檔，接著 `submit_work` 結束（同一輪兩個工具呼叫）。"""
    entries: list[dict[str, Any]] = [
        {"path": path, "delete": True} if content is None else {"path": path, "content": content}
        for path, content in files.items()
    ]
    write: dict[str, Any] = {"files": entries, "message": message}
    if branch is not None:
        write["branch"] = branch
    return FakeStep.reply(
        "",
        tool_calls=[
            (f"{call_id}_write", "repo_write_files", write),
            (f"{call_id}_submit", "submit_work", {"summary": summary}),
        ],
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


def tool_turn(name: str, arguments: dict[str, Any], *, call_id: str = "toolu_tool") -> FakeStep:
    """一輪只呼叫一個工具（模型工具名稱，例如 `repo_read_file`）。"""
    return FakeStep.reply(
        "", tool_calls=[(call_id, name, arguments)], input_tokens=800, output_tokens=200
    )


def sample_migration(service: str = "workhour_report") -> dict[str, str]:
    """A05 的 migration 與合成資料（不指定 schema）。"""
    return {
        f"{service}/migrations/versions/0001_weekly_hours.py": (
            '"""建立 weekly_hours。"""\n\n'
            "import sqlalchemy as sa\nfrom alembic import op\n\n"
            'revision = "0001"\ndown_revision = None\n\n\n'
            "def upgrade() -> None:\n"
            "    op.create_table(\n"
            '        "weekly_hours", sa.Column("id", sa.Integer(), primary_key=True)\n'
            "    )\n\n\n"
            "def downgrade() -> None:\n"
            '    op.drop_table("weekly_hours")\n'
        ),
        f"{service}/tests/synthetic_data.py": (
            '"""合成資料。"""\n\nif __name__ == "__main__":\n    pass\n'
        ),
    }


def sample_api_code(service: str = "workhour_report", note: str = "v1") -> dict[str, str]:
    """A06 的實作（假內容，給 FakeSandbox 的秘密掃描與 Dockerfile 檢查用）。"""
    return {
        f"{service}/service/routes/contract.py": (
            f'"""合約端點（{note}）。"""\n\nfrom fastapi import APIRouter\n\nrouter = APIRouter()\n'
        ),
        f"{service}/tests/test_contract.py": (
            f'"""端點測試（{note}）。"""\n\n\ndef test_ok() -> None:\n    assert True\n'
        ),
    }


def sample_page_code(service: str = "workhour_page", note: str = "v1") -> dict[str, str]:
    return {
        f"{service}/app/reports/page.tsx": (
            f"// {note}\nexport default function Page() {{\n  return <main>工時趨勢</main>;\n}}\n"
        ),
    }
