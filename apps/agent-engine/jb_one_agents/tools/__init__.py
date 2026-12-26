"""Agent 的工具（ADR-0005：工具清單是 Agent 的資安邊界，定義在程式碼裡）。

不開放外部、不讀任何正式資料（ADR-0004）。每個工具宣告 `category`，`AGENT_TOOLS` 列出每個
Agent 能用的工具；測試以註冊表斷言 A12 沒有任何 `database` 類工具（這個分類刻意不存在）。

| 工具 | 分類 | 使用者 | 作用 |
|---|---|---|---|
| `read_attachment_text` | attachments | A02 | 讀本對話附件的文字（圖片經 Gateway 辨識並遮罩） |
| `write_document` | documents | A02、A03 | 把一份規格文件寫成 `specifications` 的新版本 |
| `query_logs` | logs | A12 | 唯讀查 Loki 日誌（`tools/ops.py`） |
| `query_metrics` | metrics | A12 | 唯讀查 Prometheus 指標 |
| `query_task_records` | task_records | A12 | 唯讀查 Agent 任務與執行紀錄的中繼資料 |
| `query_deployments` | deployments | A12 | 唯讀查部署與版本紀錄（Phase 5 前為空） |
| `execute_remediation` | remediation | A12 | 執行白名單修復動作（LangGraph 節點呼叫） |

A02 的兩個工具、A03 的 `write_document` 與 A12 的 `execute_remediation` 由 LangGraph 節點
直接呼叫，不交給模型自由呼叫；交給模型的只有輸出用的結構化工具（A02 的 `submit_requirements`／
`ask_clarification`、A03 的 `submit_service_contract`、A12 的 `submit_diagnosis`）與 A12 的
四個唯讀查詢。
沒有任何資料庫、HTTP、shell 或讀取應用 schema 的工具；Agent 需要的上下文（需求文件、既有服務清單）
一律由 worker 的 `AgentRuntime` 唯讀提供。

| Agent／階段 | 內部工具 |
|---|---|
| A02 需求分析 | `read_attachment_text`、`write_document` |
| A03 架構設計（服務合約，#52） | `write_document` |
| A12 維運（#57） | 四個 `query_*` 唯讀查詢、`execute_remediation` |
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from jb_one_agents.tools.attachments import (
    IMAGE_MAX_BYTES,
    AttachmentText,
    read_attachment_text,
)
from jb_one_agents.tools.documents import write_document
from jb_one_agents.tools.ops import (
    QUERY_DEPLOYMENTS,
    QUERY_LOGS,
    QUERY_METRICS,
    QUERY_TASK_RECORDS,
    READ_ONLY_TOOL_DEFINITIONS,
    READ_ONLY_TOOL_RUNNERS,
)

ToolCategory = Literal[
    "attachments", "documents", "logs", "metrics", "task_records", "deployments", "remediation"
]
EXECUTE_REMEDIATION = "execute_remediation"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    category: ToolCategory
    internal: bool = True
    read_only: bool = False
    model_callable: bool = False


TOOLS: dict[str, ToolSpec] = {
    "read_attachment_text": ToolSpec(
        "read_attachment_text",
        "讀取本對話附件的文字（圖片經 Gateway 視覺辨識並遮罩）",
        "attachments",
    ),
    "write_document": ToolSpec(
        "write_document", "把規格文件寫成新版本（specifications）", "documents"
    ),
    QUERY_LOGS: ToolSpec(
        QUERY_LOGS, "唯讀查服務日誌（Loki）", "logs", read_only=True, model_callable=True
    ),
    QUERY_METRICS: ToolSpec(
        QUERY_METRICS, "唯讀查指標（Prometheus）", "metrics", read_only=True, model_callable=True
    ),
    QUERY_TASK_RECORDS: ToolSpec(
        QUERY_TASK_RECORDS,
        "唯讀查 Agent 任務與執行紀錄的中繼資料（不含對話與需求內容）",
        "task_records",
        read_only=True,
        model_callable=True,
    ),
    QUERY_DEPLOYMENTS: ToolSpec(
        QUERY_DEPLOYMENTS,
        "唯讀查部署與版本紀錄（Phase 5 前為空）",
        "deployments",
        read_only=True,
        model_callable=True,
    ),
    EXECUTE_REMEDIATION: ToolSpec(
        EXECUTE_REMEDIATION,
        "執行程式碼固定的白名單修復動作（前置檢查、執行、驗證、稽核；不能從 API 新增）",
        "remediation",
    ),
}

REQUIREMENT_TOOLS: tuple[str, ...] = ("read_attachment_text", "write_document")
ARCHITECT_CONTRACT_TOOLS: tuple[str, ...] = ("write_document",)
MAINTENANCE_TOOLS: tuple[str, ...] = (
    QUERY_LOGS,
    QUERY_METRICS,
    QUERY_TASK_RECORDS,
    QUERY_DEPLOYMENTS,
    EXECUTE_REMEDIATION,
)

AGENT_TOOLS: dict[str, tuple[str, ...]] = {
    "A02": REQUIREMENT_TOOLS,
    "A03": ARCHITECT_CONTRACT_TOOLS,
    "A12": MAINTENANCE_TOOLS,
}

__all__ = [
    "AGENT_TOOLS",
    "ARCHITECT_CONTRACT_TOOLS",
    "EXECUTE_REMEDIATION",
    "IMAGE_MAX_BYTES",
    "MAINTENANCE_TOOLS",
    "READ_ONLY_TOOL_DEFINITIONS",
    "READ_ONLY_TOOL_RUNNERS",
    "REQUIREMENT_TOOLS",
    "TOOLS",
    "AttachmentText",
    "ToolCategory",
    "ToolSpec",
    "read_attachment_text",
    "write_document",
]
