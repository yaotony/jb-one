"""Agent 與執行環境之間的介面（port）。

Agent（prompt、工具、LangGraph 圖）只依賴這裡的 `AgentRuntime`；資料庫、Redis、事件推播由
apps/worker 實作（`jb_one_worker.agent_runtime.DbAgentRuntime`），測試用記憶體實作。
Agent 永遠拿不到正式資料（ADR-0004）：runtime 只提供本對話的訊息、附件與規格文件。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from jb_one_llm import GatewayRequest, GatewayResponse, MaskResult

DocumentType = Literal[
    "prd",
    "srs",
    "user_stories",
    "acceptance_criteria",
    "business_rules",
    "structured",
    "service_contract",
]

MARKDOWN_DOCUMENTS: tuple[DocumentType, ...] = (
    "prd",
    "srs",
    "user_stories",
    "acceptance_criteria",
    "business_rules",
)

# Requirement Agent 產出的六份文件（同一次產出共用一個版本號）
REQUIREMENT_DOCUMENTS: tuple[DocumentType, ...] = (*MARKDOWN_DOCUMENTS, "structured")

# Architect Agent 的服務合約（#52）：Markdown 說明（content）＋結構化 JSON（structured）都有，
# 版本號在同對話的合約之間自己遞增
SERVICE_CONTRACT: DocumentType = "service_contract"

DOCUMENT_FILENAMES: dict[str, str] = {
    "prd": "PRD.md",
    "srs": "SRS.md",
    "user_stories": "USER_STORIES.md",
    "acceptance_criteria": "ACCEPTANCE_CRITERIA.md",
    "business_rules": "BUSINESS_RULES.md",
    "structured": "REQUIREMENTS.json",
    "service_contract": "SERVICE_CONTRACT.md",
}


@dataclass(frozen=True)
class ConversationMessage:
    role: Literal["user", "agent", "system"]
    content: str
    author: str | None = None
    attachment_ids: tuple[uuid.UUID, ...] = ()


@dataclass(frozen=True)
class AttachmentInput:
    id: uuid.UUID
    filename: str
    mime: str
    extracted_text: str | None

    @property
    def is_image(self) -> bool:
        return self.mime.startswith("image/")


@dataclass(frozen=True)
class DocumentRef:
    id: uuid.UUID
    document_type: str
    version: int


@dataclass(frozen=True)
class ContextLimits:
    """上下文組裝的上限（worker 由環境變數設定，見 `jb_one_worker.settings`）。

    - `max_messages`：本對話最近 N 則使用者訊息
    - `max_tokens`：system prompt＋user prompt 的 token 估計上限；超過先截舊訊息，仍超過就重摘要
    - `summary_max_tokens`：專案摘要的上限（約 800 tokens）
    """

    max_messages: int = 30
    max_tokens: int = 60_000
    summary_max_tokens: int = 800


@dataclass(frozen=True)
class ContextDocument:
    """組裝上下文用的規格文件（Markdown 或結構化 JSON）。"""

    id: uuid.UUID
    document_type: str
    version: int
    status: str
    content: str | None = None
    structured: dict[str, Any] | None = None


@dataclass(frozen=True)
class ProjectContext:
    """進模型前的專案上下文（#28）。

    - `summary`：AI 的專案摘要（`project_context.summary`），沒有時為 None
    - `documents`：專案內各 document_type 的已確認版（沒有就最新版），不含 `previous` 已列的
    - `previous`：本對話最新一版的文件（有的話，這次可能是修改指令）
    """

    summary: str | None = None
    documents: tuple[ContextDocument, ...] = ()
    previous: tuple[ContextDocument, ...] = ()
    limits: ContextLimits = field(default_factory=ContextLimits)

    @property
    def previous_version(self) -> int | None:
        return max((d.version for d in self.previous), default=None)


@dataclass(frozen=True)
class ExistingService:
    """應用已經有的程式碼服務（`code_services`，只有名稱、種類與用途；不含程式碼與資料）。"""

    name: str
    kind: str
    purpose: str | None = None


@dataclass(frozen=True)
class ContractInputs:
    """Architect Agent（服務合約，#52）額外需要的輸入。

    - `previous_contract`：本對話最新一版的服務合約（修改意見或修改需求時的上一版），沒有就 None
    - `existing_services`：這個專案的 Application 已經有的程式碼服務（判斷 existing／new 用）
    """

    previous_contract: ContextDocument | None = None
    existing_services: tuple[ExistingService, ...] = ()


@dataclass(frozen=True)
class GenerationInputs:
    """Metadata 階段（#86：四個 DSL Agent）的輸入；全部由 worker 唯讀提供，沒有任何應用資料列。

    - `app_code`、`app_name`：這個專案的 Application（組裝 DSL 時 `app.code` 一律用 `app_code`）
    - `project_summary`：AI 的專案摘要（沒有就 None）
    - `documents`：這次生成依據的五份 Markdown 需求文件（已確認版）
    - `structured`：已確認的 REQUIREMENTS.json 的 `structured`
    - `fragments`：本任務前面階段的 `dsl_fragment`（stage → 片段）
    - `previous_dsl`、`previous_version`：應用測試環境目前版本的 DSL 與版本號（修改時才有）
    """

    app_code: str
    app_name: str
    project_summary: str | None
    documents: tuple[ContextDocument, ...]
    structured: dict[str, Any] | None
    fragments: dict[str, dict[str, Any]]
    previous_dsl: dict[str, Any] | None
    previous_version: int | None


@dataclass(frozen=True)
class KnowledgePassage:
    """知識庫檢索命中的一個段落（P6-g1，#64）。

    只由 `AgentRuntime.search_knowledge` 回傳；Agent 拿不到資料表，也看不到使用者沒有權限的文件。
    `classification` 只用於日誌與顯示，是否送雲端已在檢索時依分級過濾。
    """

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    ordinal: int
    content: str
    score: float
    classification: str = "internal"


@dataclass(frozen=True)
class AgentResult:
    """Agent 結束的摘要（寫進 `agent_tasks.result`）。

    `waiting_user=True`：Agent 提出釐清問題，子任務轉 `waiting_user`；`data` 帶 questions、reason
    與 `checkpoint`（接續執行時的 LangGraph state，存在子任務的 `result.checkpoint`）。
    """

    summary: str
    data: dict[str, Any] = field(default_factory=dict)
    waiting_user: bool = False


class AgentError(Exception):
    """Agent 無法完成；`message` 是給使用者看的人話原因（寫進任務 error 與 stage.failed）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class KnowledgeSearchError(Exception):
    """知識庫檢索失敗（資料庫等非 Gateway 的原因）；Agent 只記警告並在沒有知識庫的情況下繼續。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class AgentRuntime(Protocol):
    """worker 提供給 Agent 的能力。所有模型呼叫都經 `complete`／`stream_complete`（AI Gateway）。"""

    async def complete(
        self, request: GatewayRequest, *, step: str, service: str | None = None
    ) -> GatewayResponse:
        """呼叫模型（非串流）。runtime 會補上 model、metadata（task_id、agent_code、project_id、
        user_id、task_budget_remaining_tokens、stage，以及 `service`：程式碼服務名稱，#53），
        並累加 Token／成本、推 `usage.updated`。"""
        ...

    async def stream_complete(
        self, request: GatewayRequest, *, step: str, service: str | None = None
    ) -> GatewayResponse:
        """同 `complete`，但經 Gateway 串流（長輸出用：逾時以事件間隔計）。"""
        ...

    def mask(self, text: str) -> MaskResult:
        """套用 Gateway 的遮罩規則（模型回傳、要存檔的文字用）。"""
        ...

    async def load_messages(self) -> list[ConversationMessage]: ...

    async def load_attachments(self) -> list[AttachmentInput]: ...

    async def read_attachment_bytes(self, attachment_id: uuid.UUID) -> bytes: ...

    async def save_attachment_text(self, attachment_id: uuid.UUID, text: str) -> None: ...

    async def write_document(
        self,
        document_type: DocumentType,
        *,
        content: str | None = None,
        structured: dict[str, Any] | None = None,
        version: int,
    ) -> DocumentRef: ...

    async def next_document_version(self, document_type: DocumentType | None = None) -> int:
        """下一個版本號。None＝需求文件（`REQUIREMENT_DOCUMENTS` 共用版本號）；
        給 document_type 時只看同對話的那一類（例如服務合約）。"""
        ...

    @property
    def max_retries(self) -> int:
        """`agents.max_retries`（建立任務時帶進子任務）：結構化輸出不合格時最多再交幾次（#52）。"""
        ...

    async def post_message(self, content: str) -> None: ...

    async def log(self, entry_type: str, **data: Any) -> None:
        """附加一筆執行日誌（`agent_executions.log`）。"""
        ...

    # ---- #28：專案上下文與釐清接續 ----

    async def load_project_context(self) -> ProjectContext:
        """專案摘要、各類已確認（否則最新）文件、本對話上一版文件與上下文上限。"""
        ...

    async def save_project_summary(self, summary: str, token_estimate: int) -> None:
        """寫入（或更新）`project_context`；source_task_id＝本任務。"""
        ...

    async def load_checkpoint(self) -> dict[str, Any] | None:
        """上一次執行因等待釐清而暫停時留下的 checkpoint（沒有就 None）。"""
        ...

    # ---- #52：服務合約 ----

    async def load_contract_inputs(self) -> ContractInputs:
        """本對話上一版服務合約與 Application 既有的程式碼服務（唯讀，沒有正式資料）。"""
        ...

    # ---- #86：Metadata 階段 ----

    async def load_generation_inputs(self) -> GenerationInputs:
        """已確認的需求文件、前面階段的 DSL 片段與應用目前的測試版 DSL（唯讀，沒有應用資料列）。"""
        ...

    # ---- #64：知識庫檢索 ----

    async def search_knowledge(self, query: str, *, limit: int) -> list[KnowledgePassage]:
        """以「任務發起者」的可見範圍與本任務的專案檢索知識庫，回傳相似度由高到低的段落。

        Agent 只能經這個介面讀知識庫（不直連資料表、不能指定使用者）。查詢句經 Gateway 的
        `embed()`（遮罩、記 `llm_calls`）；Gateway 未設定 embedding 或暫時不可用時丟
        `GatewayError`，資料庫等其他原因丟 `KnowledgeSearchError`，呼叫端自行決定是否繼續。
        """
        ...
