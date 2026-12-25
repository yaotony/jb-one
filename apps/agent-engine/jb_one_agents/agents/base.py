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
    "prd", "srs", "user_stories", "acceptance_criteria", "business_rules", "structured"
]

MARKDOWN_DOCUMENTS: tuple[DocumentType, ...] = (
    "prd",
    "srs",
    "user_stories",
    "acceptance_criteria",
    "business_rules",
)

DOCUMENT_FILENAMES: dict[str, str] = {
    "prd": "PRD.md",
    "srs": "SRS.md",
    "user_stories": "USER_STORIES.md",
    "acceptance_criteria": "ACCEPTANCE_CRITERIA.md",
    "business_rules": "BUSINESS_RULES.md",
    "structured": "REQUIREMENTS.json",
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
class AgentResult:
    """Agent 成功結束的摘要（寫進 `agent_tasks.result`）。"""

    summary: str
    data: dict[str, Any] = field(default_factory=dict)


class AgentError(Exception):
    """Agent 無法完成；`message` 是給使用者看的人話原因（寫進任務 error 與 stage.failed）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class AgentRuntime(Protocol):
    """worker 提供給 Agent 的能力。所有模型呼叫都經 `complete`／`stream_complete`（AI Gateway）。"""

    async def complete(self, request: GatewayRequest, *, step: str) -> GatewayResponse:
        """呼叫模型（非串流）。runtime 會補上 model、metadata（task_id、agent_code、project_id、
        user_id、task_budget_remaining_tokens），並累加 Token／成本、推 `usage.updated`。"""
        ...

    async def stream_complete(self, request: GatewayRequest, *, step: str) -> GatewayResponse:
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

    async def next_document_version(self) -> int: ...

    async def post_message(self, content: str) -> None: ...

    async def log(self, entry_type: str, **data: Any) -> None:
        """附加一筆執行日誌（`agent_executions.log`）。"""
        ...
