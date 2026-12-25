"""專案上下文（#28）：token 估計、專案摘要的產生／更新、文件段落格式。

進模型前的組裝規則（Requirement Agent 的 `prompt.assemble_user_prompt` 使用）：

    系統提示 ＋ 專案摘要 ＋ 各 document_type 已確認（否則最新）的文件 ＋ 本對話最近 N 則訊息

超過 `ContextLimits.max_tokens` 時先截掉最舊的訊息；有訊息因此被截掉（或截完仍超過）時，
先呼叫模型重摘要（把被截掉的訊息併進專案摘要），再用新摘要重新組裝。

專案摘要在任務成功後由 Agent 以第二次模型呼叫更新（上限約 `summary_max_tokens`），
也可以由 `POST /projects/{id}/context/refresh` 手動要求重新整理（api 直接呼叫 Gateway）。
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from jb_one_agents.agents.base import (
    DOCUMENT_FILENAMES,
    ContextDocument,
    ContextLimits,
    ConversationMessage,
)
from jb_one_llm import GatewayRequest, Message

SUMMARY_STEP = "summary"
RESUMMARIZE_STEP = "summarize"
SUMMARY_DOCUMENT_CHARS = 4_000
SUMMARY_STRUCTURED_CHARS = 8_000
SUMMARY_MESSAGE_CHARS = 2_000
SUMMARY_MESSAGES = 30
_TRUNCATED = "\n…（內容過長，已截斷）"

SUMMARY_SYSTEM_PROMPT = """\
你負責維護企業內部 AI 開發平台上一個專案的「專案摘要」。
之後每次 AI 處理這個專案的需求時都會先讀這份摘要，所以它要讓沒看過對話的人也能掌握專案目前的狀態。

## 寫法
- 繁體中文（台灣用語）、Markdown 條列，總長度不超過約 {limit} tokens。
- 依序涵蓋：系統目的與範圍、功能模組、角色、重要業務規則與已確認的決定、仍待釐清的問題。
- 新資訊與舊摘要衝突時以新資訊為準；已確認的文件優先於草稿。
- 只寫輸入裡出現過的內容，不要捏造；`[身分證]`、`[手機]` 這類遮罩標記原樣保留。
- 只輸出摘要本文，不要加開場白或結語。
"""


def estimate_tokens(text: str) -> int:
    """粗估 token 數：UTF-8 位元組數 / 3（中文約一字一 token，英文偏保守）。"""
    if not text:
        return 0
    return len(text.encode("utf-8")) // 3 + 1


def clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + _TRUNCATED


def clip_to_tokens(text: str, max_tokens: int) -> str:
    """把文字截到 token 估計不超過 `max_tokens`（保留開頭）。"""
    text = text.strip()
    if estimate_tokens(text) <= max_tokens:
        return text
    budget = max(max_tokens - estimate_tokens(_TRUNCATED), 1) * 3
    kept: list[str] = []
    used = 0
    for char in text:
        size = len(char.encode("utf-8"))
        if used + size > budget:
            break
        kept.append(char)
        used += size
    return "".join(kept).rstrip() + _TRUNCATED


def document_label(document: ContextDocument) -> str:
    filename = DOCUMENT_FILENAMES.get(document.document_type, document.document_type)
    status = {"confirmed": "已確認", "superseded": "已被取代"}.get(document.status, "草稿")
    return f"{filename} v{document.version}（{status}）"


def document_body(document: ContextDocument, limit: int) -> str:
    if document.content is not None:
        return clip(document.content, limit)
    payload = json.dumps(document.structured or {}, ensure_ascii=False, indent=1)
    return "```json\n" + clip(payload, limit) + "\n```"


def format_documents(documents: Sequence[ContextDocument], limit: int) -> list[str]:
    return [f"### {document_label(d)}\n{document_body(d, limit)}" for d in documents]


# ---- 專案摘要 ----


def build_summary_request(
    *,
    current_summary: str | None,
    documents: Sequence[ContextDocument] = (),
    messages: Sequence[ConversationMessage] = (),
    limits: ContextLimits,
    note: str | None = None,
) -> GatewayRequest:
    """產生／更新專案摘要的模型請求（不帶工具，回覆純文字）。"""
    parts: list[str] = []
    parts.append(
        "## 目前的專案摘要\n" + (current_summary.strip() if current_summary else "（還沒有摘要）")
    )
    if documents:
        parts.append("## 專案文件")
        for document in documents:
            limit = SUMMARY_STRUCTURED_CHARS if document.content is None else SUMMARY_DOCUMENT_CHARS
            parts.append(f"### {document_label(document)}\n{document_body(document, limit)}")
    said = [m for m in messages if m.content.strip()][-SUMMARY_MESSAGES:]
    if said:
        parts.append("## 對話內容（依時間排序）")
        for message in said:
            who = "使用者" if message.role == "user" else "AI"
            author = f"（{message.author}）" if message.author else ""
            parts.append(f"- {who}{author}：{clip(message.content, SUMMARY_MESSAGE_CHARS)}")
    if note:
        parts.append(note)
    parts.append(
        f"請依上面的資料輸出更新後的專案摘要（不超過約 {limits.summary_max_tokens} tokens）。"
    )
    return GatewayRequest(
        system=SUMMARY_SYSTEM_PROMPT.format(limit=limits.summary_max_tokens),
        messages=[Message(role="user", content="\n\n".join(parts))],
        max_tokens=max(limits.summary_max_tokens * 2, 256),
    )


def clean_summary(text: str, limits: ContextLimits) -> tuple[str, int]:
    """模型回覆 → (摘要, token 估計)；超過上限時截斷。"""
    summary = clip_to_tokens(text, limits.summary_max_tokens)
    return summary, estimate_tokens(summary)
