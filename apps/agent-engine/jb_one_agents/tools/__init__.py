"""Agent 的工具（ADR-0005：工具清單是 Agent 的資安邊界，定義在程式碼裡）。

不開放外部、不讀任何正式資料（ADR-0004）。每個工具宣告 `category`，`AGENT_TOOLS` 列出每個
Agent 能用的工具；測試以註冊表斷言 A12 沒有任何 `database` 類工具（這個分類刻意不存在）。

| 工具 | 分類 | 使用者 | 作用 |
|---|---|---|---|
| `read_attachment_text` | attachments | A02 | 讀本對話附件的文字（圖片經 Gateway 辨識並遮罩） |
| `write_document` | documents | A02、A03 | 把一份規格文件寫成 `specifications` 的新版本 |
| `knowledge_search` | knowledge | A02、A08 | 檢索企業知識庫（#64）：發起者可見範圍，只經 runtime |
| `query_logs` | logs | A12 | 唯讀查 Loki 日誌（`tools/ops.py`） |
| `query_metrics` | metrics | A12 | 唯讀查 Prometheus 指標 |
| `query_task_records` | task_records | A12 | 唯讀查 Agent 任務與執行紀錄的中繼資料 |
| `query_deployments` | deployments | A12 | 唯讀查部署與版本紀錄（Phase 5 前為空） |
| `execute_remediation` | remediation | A12 | 執行白名單修復動作（LangGraph 節點呼叫） |
| `repo.read_tree`、`repo.read_file` | repo | A05～A07 | 讀應用 repo（只限這個應用，#53） |
| `repo.write_files` | repo | A05～A07 | 只能寫這個任務、這個服務的 feature branch（#53） |
| `repo.open_pr` | repo | A06、A07 | feature branch → main 開 PR（流程呼叫，#53） |
| `sandbox.run_checks` | sandbox | A06、A07 | 觸發 #51 的建置與品質檢查並等結果（流程呼叫，#53） |
| `sandbox.read_result` | sandbox | A06、A07、建置與檢查 | 讀這個服務最近一次建置的結果（#53） |
| `contract.read`、`dsl.read` | contract、dsl | A05～A07 | 讀已確認的合約與 DSL（#53） |
| `read_dsl_schema` | dsl_schema | A03、A04、A05、A08 | 唯讀查 DSL 的 JSON Schema（#86） |

A02 的三個工具、A03 的 `write_document` 與 A12 的 `execute_remediation` 由 LangGraph 節點
直接呼叫，不交給模型自由呼叫；交給模型的只有輸出用的結構化工具（A02 的 `submit_requirements`／
`ask_clarification`／`answer_question`、A03 的 `submit_service_contract`、
A12 的 `submit_diagnosis`、A05～A07 的 `submit_work`）、A12 的四個唯讀查詢，
與 A05～A07 的程式碼工具（`repo.open_pr`、`sandbox.run_checks` 由流程呼叫，
不交給模型；細節見 `tools/code.py`）。
沒有任何資料庫、HTTP（網路）、shell 或讀取應用 schema／資料的工具（`read_dsl_schema` 查的是
DSL 的 JSON Schema，是純函式，不是應用的資料庫 schema）；Agent 需要的上下文（需求文件、
既有服務清單、合約、DSL）一律由 worker 的 runtime 唯讀提供。

| Agent／階段 | 內部工具 |
|---|---|
| A02 需求分析 | `read_attachment_text`、`write_document`、`knowledge_search` |
| A03 架構設計（服務合約，#52） | `write_document` |
| A03 應用架構（DSL，#86） | `read_dsl_schema` |
| A05 資料模型（DSL，#86）、A04 UI、A08 流程 | `read_dsl_schema` |
| A08 自動化流程（P6-g2 #72） | `knowledge_search`（節點呼叫）；模型只有 `submit_automation_flows` |
| `app_release`（#86，平台邏輯、不呼叫模型） | 無 |
| A12 維運（#57） | 四個 `query_*` 唯讀查詢、`execute_remediation` |
| A05 資料庫設計（#53） | `repo.read_*`、`repo.write_files`、`contract.read`、`dsl.read` |
| A06 後端、A07 前端（#53） | 8 個程式碼工具全部 |
| 建置與檢查（#53，平台邏輯、不呼叫模型） | `sandbox.read_result` |
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from jb_one_agents.tools.attachments import (
    IMAGE_MAX_BYTES,
    AttachmentText,
    read_attachment_text,
)
from jb_one_agents.tools.code import (
    CODE_TOOL_NAMES,
    CONTRACT_READ,
    DSL_READ,
    INTERNAL_CODE_TOOLS,
    REPO_OPEN_PR,
    REPO_READ_FILE,
    REPO_READ_TREE,
    REPO_WRITE_FILES,
    SANDBOX_READ_RESULT,
    SANDBOX_RUN_CHECKS,
)
from jb_one_agents.tools.documents import write_document
from jb_one_agents.tools.knowledge import (
    KNOWLEDGE_SEARCH_MAX_LIMIT,
    KNOWLEDGE_SEARCH_TOOL,
    KNOWLEDGE_SEARCH_TOOL_NAME,
    knowledge_search,
)
from jb_one_agents.tools.ops import (
    QUERY_DEPLOYMENTS,
    QUERY_LOGS,
    QUERY_METRICS,
    QUERY_TASK_RECORDS,
    READ_ONLY_TOOL_DEFINITIONS,
    READ_ONLY_TOOL_RUNNERS,
)

ToolCategory = Literal[
    "attachments",
    "documents",
    "knowledge",
    "logs",
    "metrics",
    "task_records",
    "deployments",
    "remediation",
    # 程式碼階段（#53）
    "repo",
    "sandbox",
    "contract",
    "dsl",
    # Metadata 階段（#86）：DSL 的 JSON Schema（純函式）
    "dsl_schema",
]
EXECUTE_REMEDIATION = "execute_remediation"
# 與 `agents.generation.schema_tool.READ_DSL_SCHEMA_TOOL_NAME` 同值（測試守住）
READ_DSL_SCHEMA = "read_dsl_schema"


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
    REPO_READ_TREE: ToolSpec(
        REPO_READ_TREE,
        "列出應用 repo 的檔案",
        "repo",
        internal=False,
        read_only=True,
        model_callable=True,
    ),
    REPO_READ_FILE: ToolSpec(
        REPO_READ_FILE,
        "讀應用 repo 的文字檔",
        "repo",
        internal=False,
        read_only=True,
        model_callable=True,
    ),
    REPO_WRITE_FILES: ToolSpec(
        REPO_WRITE_FILES,
        "在任務的 feature branch 提交檔案（不能寫 main 或其他分支）",
        "repo",
        internal=False,
        model_callable=True,
    ),
    REPO_OPEN_PR: ToolSpec(REPO_OPEN_PR, "feature branch → main 開 PR（描述含合約摘要）", "repo"),
    SANDBOX_RUN_CHECKS: ToolSpec(
        SANDBOX_RUN_CHECKS, "觸發建置與品質檢查並等結果（trigger=agent）", "sandbox"
    ),
    SANDBOX_READ_RESULT: ToolSpec(
        SANDBOX_READ_RESULT,
        "讀這個服務最近一次建置的結果",
        "sandbox",
        internal=False,
        read_only=True,
        model_callable=True,
    ),
    CONTRACT_READ: ToolSpec(
        CONTRACT_READ,
        "讀已確認的服務合約",
        "contract",
        internal=False,
        read_only=True,
        model_callable=True,
    ),
    DSL_READ: ToolSpec(
        DSL_READ,
        "讀已確認的 Application DSL",
        "dsl",
        internal=False,
        read_only=True,
        model_callable=True,
    ),
    READ_DSL_SCHEMA: ToolSpec(
        READ_DSL_SCHEMA,
        "唯讀查 Application DSL 的 JSON Schema（某一段與它引用的型別）",
        "dsl_schema",
        internal=False,
        read_only=True,
        model_callable=True,
    ),
    KNOWLEDGE_SEARCH_TOOL_NAME: ToolSpec(
        KNOWLEDGE_SEARCH_TOOL_NAME,
        "檢索企業知識庫（任務發起者的可見範圍；只經 runtime 介面）",
        "knowledge",
    ),
}
if not all(name in TOOLS for name in CODE_TOOL_NAMES) or not all(
    TOOLS[name].internal and not TOOLS[name].model_callable for name in INTERNAL_CODE_TOOLS
):  # pragma: no cover - 定義錯誤時讓 import 直接失敗
    raise RuntimeError("TOOLS 與 tools/code.py 的程式碼工具清單不一致")

REQUIREMENT_TOOLS: tuple[str, ...] = (
    "read_attachment_text",
    "write_document",
    KNOWLEDGE_SEARCH_TOOL_NAME,
)
ARCHITECT_CONTRACT_TOOLS: tuple[str, ...] = ("write_document",)
MAINTENANCE_TOOLS: tuple[str, ...] = (
    QUERY_LOGS,
    QUERY_METRICS,
    QUERY_TASK_RECORDS,
    QUERY_DEPLOYMENTS,
    EXECUTE_REMEDIATION,
)
# A05 只寫 migration 與合成資料，不開 PR、不觸發建置（由 A06 接手同一個 feature branch）
DATABASE_TOOLS: tuple[str, ...] = (
    REPO_READ_TREE,
    REPO_READ_FILE,
    REPO_WRITE_FILES,
    CONTRACT_READ,
    DSL_READ,
)
# Metadata 階段（#86）：四個 DSL Agent 只有提交工具（模型輸出）與唯讀的 DSL Schema 查詢
GENERATION_TOOLS: tuple[str, ...] = (READ_DSL_SCHEMA,)
# 自動化流程（A08，P6-g2 #72）：檢索知識庫由節點呼叫；模型只能用提交工具，流程草稿由 runtime 寫入
# （沒有任何呼叫 n8n、外部連線或資料庫的工具）
AUTOMATION_TOOLS: tuple[str, ...] = (KNOWLEDGE_SEARCH_TOOL_NAME,)
# app_release 是平台邏輯，沒有任何工具
RELEASE_TOOLS: tuple[str, ...] = ()
BACKEND_TOOLS: tuple[str, ...] = CODE_TOOL_NAMES
FRONTEND_TOOLS: tuple[str, ...] = CODE_TOOL_NAMES
BUILD_STAGE_TOOLS: tuple[str, ...] = (SANDBOX_READ_RESULT,)
# 測試環境部署階段（P4-f #54）：平台邏輯，合併與部署都不是給模型的工具；只記讀取建置結果
DEPLOY_STAGE_TOOLS: tuple[str, ...] = (SANDBOX_READ_RESULT,)
# 測試階段（A09，P5-b1 #75）：平台邏輯，案例由程式依 DSL 產生、呼叫 runtime 的 QA 內部介面執行；
# 沒有任何給模型的工具（模型產生案例與 E2E 是 P5-b2 #140）
QA_STAGE_TOOLS: tuple[str, ...] = ()

AGENT_TOOLS: dict[str, tuple[str, ...]] = {
    "A02": REQUIREMENT_TOOLS,
    "A03": (*ARCHITECT_CONTRACT_TOOLS, READ_DSL_SCHEMA),
    "A04": GENERATION_TOOLS,
    "A05": (*DATABASE_TOOLS, READ_DSL_SCHEMA),
    "A06": BACKEND_TOOLS,
    "A07": FRONTEND_TOOLS,
    "A08": (*GENERATION_TOOLS, *AUTOMATION_TOOLS),
    "A12": MAINTENANCE_TOOLS,
}

__all__ = [
    "AGENT_TOOLS",
    "ARCHITECT_CONTRACT_TOOLS",
    "AUTOMATION_TOOLS",
    "BACKEND_TOOLS",
    "BUILD_STAGE_TOOLS",
    "CODE_TOOL_NAMES",
    "DATABASE_TOOLS",
    "DEPLOY_STAGE_TOOLS",
    "EXECUTE_REMEDIATION",
    "FRONTEND_TOOLS",
    "GENERATION_TOOLS",
    "IMAGE_MAX_BYTES",
    "KNOWLEDGE_SEARCH_MAX_LIMIT",
    "KNOWLEDGE_SEARCH_TOOL",
    "KNOWLEDGE_SEARCH_TOOL_NAME",
    "MAINTENANCE_TOOLS",
    "QA_STAGE_TOOLS",
    "READ_DSL_SCHEMA",
    "READ_ONLY_TOOL_DEFINITIONS",
    "READ_ONLY_TOOL_RUNNERS",
    "RELEASE_TOOLS",
    "REQUIREMENT_TOOLS",
    "TOOLS",
    "AttachmentText",
    "ToolCategory",
    "ToolSpec",
    "knowledge_search",
    "read_attachment_text",
    "write_document",
]
