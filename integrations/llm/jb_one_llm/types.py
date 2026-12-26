"""Gateway 對外的資料型別：請求、回應、內容區塊、串流事件。

Agent 與 api 只認這些型別，不直接用任何供應商 SDK 的型別（ADR-0014：之後加 OpenAI 不改 Agent）。
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Block(BaseModel):
    model_config = ConfigDict(frozen=True)


class TextBlock(_Block):
    type: Literal["text"] = "text"
    text: str


class ImageBlock(_Block):
    """base64 圖片（附件的視覺辨識用）。"""

    type: Literal["image"] = "image"
    media_type: Literal["image/png", "image/jpeg", "image/gif", "image/webp"]
    data: str


class ToolUseBlock(_Block):
    """模型要求呼叫工具。`input` 已由 SDK 解析成 dict。"""

    type: Literal["tool_use"] = "tool_use"
    id: str
    name: str
    input: dict[str, Any] = Field(default_factory=dict)


class ToolResultBlock(_Block):
    """回給模型的工具執行結果（放在 user 訊息裡）。"""

    type: Literal["tool_result"] = "tool_result"
    tool_use_id: str
    content: str | list[TextBlock] = ""
    is_error: bool = False


class ThinkingBlock(_Block):
    """模型的思考區塊。內容不給使用者看，但多輪工具呼叫時必須原樣帶回下一次請求。"""

    type: Literal["thinking"] = "thinking"
    thinking: str = ""
    signature: str = ""


class RedactedThinkingBlock(_Block):
    type: Literal["redacted_thinking"] = "redacted_thinking"
    data: str


ContentBlock = Annotated[
    TextBlock | ImageBlock | ToolUseBlock | ToolResultBlock | ThinkingBlock | RedactedThinkingBlock,
    Field(discriminator="type"),
]
OutputBlock = Annotated[
    TextBlock | ToolUseBlock | ThinkingBlock | RedactedThinkingBlock,
    Field(discriminator="type"),
]


class Message(BaseModel):
    model_config = ConfigDict(frozen=True)

    role: Literal["user", "assistant"]
    content: str | list[ContentBlock]


class ToolDefinition(BaseModel):
    """工具定義；`input_schema` 是 JSON Schema。

    工具清單由 agent-engine 的程式碼決定（ADR-0005）。
    """

    model_config = ConfigDict(frozen=True)

    name: str
    description: str
    input_schema: dict[str, Any]


class ToolChoice(BaseModel):
    """工具選擇：`auto`（模型決定）、`any`（一定要呼叫某個工具）、`tool`（一定要呼叫 `name`）。

    Agent 要求結構化輸出時用 `ToolChoice(type="tool", name="submit_…")` 強制呼叫。
    """

    model_config = ConfigDict(frozen=True)

    type: Literal["auto", "any", "tool"] = "auto"
    name: str | None = None


class RequestMetadata(BaseModel):
    """追溯用的上下文，寫進 `llm_calls`。

    `task_budget_remaining_tokens`：每任務預算的剩餘 Token（#27／#29 由 agent-engine 帶入）；
    有值時，單次 `max_tokens` 超過剩餘量會被拒絕。
    `stage`、`service`：任務階段（requirement、backend…）與程式碼服務名稱（#53）；
    寫進 `llm_calls.metadata`，模型管理依階段彙總成本用。
    """

    model_config = ConfigDict(frozen=True)

    task_id: uuid.UUID | None = None
    agent_code: str | None = None
    project_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    task_budget_remaining_tokens: int | None = Field(default=None, ge=0)
    stage: str | None = Field(default=None, max_length=50)
    service: str | None = Field(default=None, max_length=64)

    def call_metadata(self) -> dict[str, str]:
        """寫進 `llm_calls.metadata` 的欄位（只放有值的）。"""
        values = {"stage": self.stage, "service": self.service}
        return {key: value for key, value in values.items() if value}


class GatewayRequest(BaseModel):
    """`model` 留空時用設定的預設模型；`temperature` 留空就不送（部分模型不接受非預設值）。"""

    model_config = ConfigDict(frozen=True)

    provider: str = "anthropic"
    model: str | None = None
    system: str | None = None
    messages: list[Message] = Field(min_length=1)
    tools: list[ToolDefinition] = Field(default_factory=list)
    tool_choice: ToolChoice | None = None
    max_tokens: int = Field(default=4096, ge=1)
    temperature: float | None = Field(default=None, ge=0, le=1)
    metadata: RequestMetadata = Field(default_factory=RequestMetadata)


class Usage(BaseModel):
    model_config = ConfigDict(frozen=True)

    input_tokens: int = 0
    output_tokens: int = 0


class ToolCall(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    input: dict[str, Any]


class ProviderResponse(BaseModel):
    """Provider 回給 Gateway 的結果（還沒算成本、沒有遮罩統計）。"""

    model_config = ConfigDict(frozen=True)

    model: str
    content: list[OutputBlock]
    usage: Usage
    stop_reason: str | None = None


class GatewayResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    call_id: uuid.UUID
    provider: str
    model: str
    content: list[OutputBlock]
    tool_calls: list[ToolCall]
    usage: Usage
    stop_reason: str | None
    latency_ms: int
    cost_twd: Decimal | None
    masked_hits: dict[str, int]

    @property
    def text(self) -> str:
        """所有文字區塊接起來（不含思考區塊）。"""
        return "".join(block.text for block in self.content if isinstance(block, TextBlock))


class TextDelta(BaseModel):
    """串流中的一段文字。"""

    model_config = ConfigDict(frozen=True)

    type: Literal["text_delta"] = "text_delta"
    text: str


class ProviderStreamDone(BaseModel):
    """Provider 串流結束，帶完整結果。"""

    model_config = ConfigDict(frozen=True)

    type: Literal["done"] = "done"
    response: ProviderResponse


class StreamDone(BaseModel):
    """Gateway 串流結束，帶完整回應（含成本、遮罩統計）。"""

    model_config = ConfigDict(frozen=True)

    type: Literal["done"] = "done"
    response: GatewayResponse


ProviderStreamEvent = TextDelta | ProviderStreamDone
StreamEvent = TextDelta | StreamDone


# ---- Embedding（P6-f，#70；ADR-0018）----

EmbeddingInputType = Literal["document", "query"]


class EmbeddingRequest(BaseModel):
    """Gateway 交給 embedding Provider 的請求：`texts` 已遮罩、`model` 已決定。

    `input_type`：`document`（要存進知識庫的段落）或 `query`（檢索問句）；部分供應商依此調整向量。
    `dimensions`：期望的向量維度（資料庫 `vector(N)` 的 N），Provider 支援時要求供應商輸出此維度。
    """

    model_config = ConfigDict(frozen=True)

    model: str
    texts: list[str] = Field(min_length=1)
    input_type: EmbeddingInputType | None = None
    dimensions: int = Field(ge=1)


class ProviderEmbeddingResponse(BaseModel):
    """Provider 回給 Gateway 的 embedding 結果；`vectors` 與 `texts` 一一對應、順序相同。"""

    model_config = ConfigDict(frozen=True)

    model: str
    vectors: list[list[float]]
    usage: Usage


class EmbedResponse(BaseModel):
    """`AIGateway.embed()` 的回應（含成本與遮罩統計；不含原文）。"""

    model_config = ConfigDict(frozen=True)

    call_id: uuid.UUID
    provider: str
    model: str
    vectors: list[list[float]]
    usage: Usage
    latency_ms: int
    cost_twd: Decimal | None
    masked_hits: dict[str, int]
    dimensions: int


def tool_calls_of(content: list[Any]) -> list[ToolCall]:
    return [
        ToolCall(id=block.id, name=block.name, input=dict(block.input))
        for block in content
        if isinstance(block, ToolUseBlock)
    ]
