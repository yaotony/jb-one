"""內部工具 `write_document`：把一份規格文件寫成 `specifications` 的一個版本（status draft）。

需求文件只有 content（Markdown）或 structured（JSON）其中之一；服務合約兩者都有（#52）。
"""

from __future__ import annotations

from typing import Any

from jb_one_agents.agents.base import SERVICE_CONTRACT, AgentRuntime, DocumentRef, DocumentType


async def write_document(
    runtime: AgentRuntime,
    document_type: DocumentType,
    *,
    version: int,
    content: str | None = None,
    structured: dict[str, Any] | None = None,
) -> DocumentRef:
    if document_type == SERVICE_CONTRACT:
        # 服務合約（#52）：Markdown 說明＋結構化 JSON 都要有
        if content is None or structured is None:
            raise ValueError("服務合約要同時有 content 與 structured")
    elif (content is None) == (structured is None):
        raise ValueError("content 與 structured 只能給一個")
    ref = await runtime.write_document(
        document_type, content=content, structured=structured, version=version
    )
    await runtime.log(
        "tool",
        tool="write_document",
        document_type=document_type,
        document_id=str(ref.id),
        version=ref.version,
    )
    return ref
