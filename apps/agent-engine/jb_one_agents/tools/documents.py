"""內部工具 `write_document`：把一份規格文件寫成 `specifications` 的一個版本（status draft）。"""

from __future__ import annotations

from typing import Any

from jb_one_agents.agents.base import AgentRuntime, DocumentRef, DocumentType


async def write_document(
    runtime: AgentRuntime,
    document_type: DocumentType,
    *,
    version: int,
    content: str | None = None,
    structured: dict[str, Any] | None = None,
) -> DocumentRef:
    if (content is None) == (structured is None):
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
