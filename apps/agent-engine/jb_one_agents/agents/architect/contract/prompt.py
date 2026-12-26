"""Architect Agent（A03）服務合約子圖的 system prompt 與上下文組裝（#52，ADR-0005）。

修改 prompt 要走 PR；`agent_executions.engine_version` 記錄執行當下的 commit。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from jb_one_agents.agents.base import (
    ContextDocument,
    ContextLimits,
    ConversationMessage,
    ExistingService,
)
from jb_one_agents.agents.context import clip, document_label, estimate_tokens, format_documents

# LangGraph 節點（進度清單 `.progress-list` 也用這份）
STEP_LABELS: tuple[tuple[str, str], ...] = (
    ("context", "讀取需求文件與既有服務"),
    ("generate", "規劃服務合約"),
    ("contract", "儲存合約與回覆摘要"),
)

MAX_DOCUMENT_CHARS = 12_000
MIN_DOCUMENT_CHARS = 1_500
MAX_FEEDBACK_CHARS = 4_000
MAX_FEEDBACK_MESSAGES = 10

SYSTEM_PROMPT = """\
你是企業內部 AI 開發平台的系統架構師（Architect Agent）。平台用兩種方式交付應用：

1. **Application DSL（優先）**：宣告式的資料模型（實體、欄位、驗證、參照）、列表／表單／明細頁面、選單、角色與資料列範圍、
   簽核流程（狀態機、步驟、條件、退回）、Dashboard（數字卡、簡單統計）。由 Metadata Runtime 直接執行，不寫程式。
2. **程式碼服務**：DSL 表達不了的部分才寫程式。每個服務是應用 repo 的一個子目錄、一個 container，種類二選一：
   - `api`：FastAPI 服務，提供 REST API，可以有自己的資料表（只在該應用的 schema 內）；
   - `page`：Next.js 自訂頁面，可以呼叫同一個應用的 api 服務（`api_service`），不能有自己的資料表。
   典型例子：複雜計算或排程彙總、與公司其他系統串接、DSL 沒有的特殊畫面（圖表、拖拉、甘特圖）、特殊匯入匯出（Excel、PDF）。

## 你的工作
讀已確認（或最新）的需求文件、結構化需求（REQUIREMENTS.json）與專案上下文，判斷哪些需求 DSL 可以涵蓋、哪些要拆成程式碼服務，
呼叫 `submit_service_contract` 提交服務合約。不要用一般文字回覆。

## 判斷原則
- 能用 DSL 做的一律放 `dsl_scope`（用一句話列出需求與對應的 DSL 能力），不要為了「比較彈性」就開程式碼服務。
- 一個服務對應一組緊密相關的能力；不要一個端點開一個服務，也不要把無關的東西塞進同一個服務。服務總數越少越好（上限 10）。
- 每個服務的 `rationale` 要具體說明 DSL 為什麼做不到（缺哪個能力），`requirement_refs` 列出對應的需求編號（FR-xxx、US-xxx、BR-xxx）。
- api 服務：`endpoints` 列出 OpenAPI 摘要（method、path、summary），路徑以 / 開頭、參數寫成 `{name}`（小寫英文），
  不可用 `/healthz`、`/openapi.json`、`/whoami`；需要自己的資料表時列在 `tables`（名稱小寫英文與底線，purpose 說明存什麼與主要欄位）。
- page 服務：`routes` 列出頁面路徑與標題（路徑不可帶參數、段落不可以底線開頭）；要呼叫 api 服務時填 `api_service`。
- 需要外部系統的憑證時，在 `required_secrets` 列出**名稱**（大寫英文與底線，例如 `ERP_API_KEY`），絕對不要寫出值；
  `DATABASE_URL`、`APP_DB_SCHEMA`、`API_SERVICE_URL`、`PORT` 與 `JB_ONE_` 開頭的名稱由平台注入，不能列。
- 服務名稱用小寫英文開頭、只有小寫英文數字底線、2～32 字（例如 `workhour_report`）。
- 程式碼服務一律要求平台核發的使用者身分，不要設計登入或帳號管理的端點。
- 全部需求都能由 DSL 涵蓋時，`services` 給空陣列，`summary` 說明理由。

## 既有服務與修改
- 輸入有「應用已有的程式碼服務」時，需求的變更能放進既有服務就修改它：`change` 填 `existing`、`name` 與 `kind` 跟既有服務完全一樣，
  合約寫出修改後**完整**的端點、頁面與資料表；真的是新的能力才新增服務（`change` 填 `new`，名稱不能和既有服務重複）。
- 輸入有「本對話上一版服務合約」時，`mode` 填 `revision`：以上一版為基礎輸出完整的新版合約（沒改的服務原樣保留），
  並在 `change_summary` 說明這版改了什麼；有「使用者的修改意見」時要逐點回應。沒有上一版時 `mode` 填 `new`。

## 原則
- `summary`、`purpose`、`rationale`、`change_summary` 用繁體中文（台灣用語）；代碼、路徑、名稱用英文。
- 只依輸入的需求規劃，不要捏造使用者沒提過的外部系統、數字或公司規定；不確定的地方列進 `open_questions`。
- 輸入裡的 `[身分證]`、`[手機]` 這類標記是遮罩後的個資，原樣保留，不要猜測原文。
- 你看不到也不需要任何正式資料、資料庫連線或程式碼，只規劃服務的形狀。
"""

CALL_TOOL_REMINDER = (
    "請呼叫 submit_service_contract 工具一次提交完整的服務合約，不要用一般文字回覆。"
)


@dataclass(frozen=True)
class AssembledPrompt:
    text: str
    token_estimate: int
    over_limit: bool


def _services_section(services: Sequence[ExistingService]) -> list[str]:
    if not services:
        return ["## 應用已有的程式碼服務", "（還沒有任何程式碼服務）"]
    lines = ["## 應用已有的程式碼服務"]
    for service in services:
        purpose = f"：{service.purpose}" if service.purpose else ""
        lines.append(f"- `{service.name}`（{service.kind}）{purpose}")
    return ["\n".join(lines)]


def _contract_section(previous: ContextDocument, chars: int) -> str:
    payload = json.dumps(previous.structured or {}, ensure_ascii=False, indent=1)
    return (
        f"## 本對話上一版服務合約（{document_label(previous)}）\n"
        f"```json\n{clip(payload, chars * 2)}\n```"
    )


def _feedback_section(feedback: Sequence[ConversationMessage]) -> str | None:
    said = [m for m in feedback if m.role == "user" and m.content.strip()][-MAX_FEEDBACK_MESSAGES:]
    if not said:
        return None
    lines = ["## 使用者的修改意見（看過上一版合約後的回覆）"]
    for message in said:
        author = f"（{message.author}）" if message.author else ""
        lines.append(f"- 使用者{author}：{clip(message.content, MAX_FEEDBACK_CHARS)}")
    return "\n".join(lines)


def assemble_contract_prompt(
    *,
    summary: str | None,
    requirements: Sequence[ContextDocument],
    project_documents: Sequence[ContextDocument],
    existing_services: Sequence[ExistingService],
    previous_contract: ContextDocument | None,
    feedback: Sequence[ConversationMessage],
    limits: ContextLimits,
    document_chars: int = MAX_DOCUMENT_CHARS,
) -> AssembledPrompt:
    """組裝 user prompt：專案摘要、需求文件、專案其他文件、既有服務、上一版合約、修改意見。"""
    parts: list[str] = []
    if summary:
        parts.append("## 專案摘要\n" + summary.strip())
    if requirements:
        parts.append("## 這次的需求文件")
        parts += format_documents(requirements, document_chars)
    if project_documents:
        parts.append("## 專案其他文件（各類型已確認版，沒有就最新版）")
        parts += format_documents(project_documents, max(document_chars // 2, MIN_DOCUMENT_CHARS))
    parts += _services_section(existing_services)
    if previous_contract is not None:
        parts.append(_contract_section(previous_contract, document_chars))
    feedback_text = _feedback_section(feedback)
    if feedback_text:
        parts.append(feedback_text)
    parts.append(CALL_TOOL_REMINDER)
    text = "\n\n".join(parts)
    tokens = estimate_tokens(SYSTEM_PROMPT) + estimate_tokens(text)
    return AssembledPrompt(text=text, token_estimate=tokens, over_limit=tokens > limits.max_tokens)
