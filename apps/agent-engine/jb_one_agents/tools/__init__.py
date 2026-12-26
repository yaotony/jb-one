"""Agent 的內部工具（ADR-0005：工具清單是 Agent 的資安邊界，定義在程式碼裡）。

內部工具只有兩個，不開放外部（不讀任何正式資料，ADR-0004）：

| 工具 | 作用 |
|---|---|
| `read_attachment_text` | 讀本對話附件的文字；圖片經 Gateway 視覺辨識，遮罩後寫回 |
| `write_document` | 把一份規格文件寫成 `specifications` 的新版本 |

它們由 Agent 的 LangGraph 節點直接呼叫，不交給模型自由呼叫；交給模型的只有輸出用的結構化工具
（A02 的 `submit_requirements`／`ask_clarification`、A03 的 `submit_service_contract`）。
沒有任何資料庫、HTTP、shell 或讀取應用 schema 的工具；Agent 需要的上下文（需求文件、既有服務清單）
一律由 worker 的 `AgentRuntime` 唯讀提供。

| Agent／階段 | 內部工具 |
|---|---|
| A02 需求分析 | `read_attachment_text`、`write_document` |
| A03 架構設計（服務合約，#52） | `write_document` |
"""

from __future__ import annotations

from dataclasses import dataclass

from jb_one_agents.tools.attachments import (
    IMAGE_MAX_BYTES,
    AttachmentText,
    read_attachment_text,
)
from jb_one_agents.tools.documents import write_document


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    internal: bool = True


TOOLS: dict[str, ToolSpec] = {
    "read_attachment_text": ToolSpec(
        "read_attachment_text", "讀取本對話附件的文字（圖片經 Gateway 視覺辨識並遮罩）"
    ),
    "write_document": ToolSpec("write_document", "把規格文件寫成新版本（specifications）"),
}

REQUIREMENT_TOOLS: tuple[str, ...] = ("read_attachment_text", "write_document")
ARCHITECT_CONTRACT_TOOLS: tuple[str, ...] = ("write_document",)

__all__ = [
    "ARCHITECT_CONTRACT_TOOLS",
    "IMAGE_MAX_BYTES",
    "REQUIREMENT_TOOLS",
    "TOOLS",
    "AttachmentText",
    "ToolSpec",
    "read_attachment_text",
    "write_document",
]
