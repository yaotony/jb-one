"""Agent 的內部工具（ADR-0005：工具清單是 Agent 的資安邊界，定義在程式碼裡）。

這張票（#27）只有兩個內部工具，不開放外部（不讀任何正式資料，ADR-0004）：

| 工具 | 作用 |
|---|---|
| `read_attachment_text` | 讀本對話附件的文字；圖片經 Gateway 視覺辨識，遮罩後寫回 |
| `write_document` | 把一份規格文件寫成 `specifications` 的新版本 |

它們由 Agent 的 LangGraph 節點直接呼叫，不交給模型自由呼叫；交給模型的只有輸出用的
`submit_requirements`（強制結構化輸出）。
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

__all__ = [
    "IMAGE_MAX_BYTES",
    "REQUIREMENT_TOOLS",
    "TOOLS",
    "AttachmentText",
    "ToolSpec",
    "read_attachment_text",
    "write_document",
]
