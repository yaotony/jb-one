"""Requirement Agent（A02）的 system prompt 與上下文組裝（ADR-0005：prompt 定義在程式碼）。

修改 prompt 要走 PR；`agent_executions.engine_version` 記錄執行當下的 commit，可追溯當時的版本。
"""

from __future__ import annotations

from collections.abc import Sequence

from jb_one_agents.agents.base import ConversationMessage
from jb_one_agents.tools.attachments import AttachmentText

# LangGraph 節點（進度清單 `.progress-list` 也用這份）
STEP_LABELS: tuple[tuple[str, str], ...] = (
    ("context", "讀取對話與附件"),
    ("vision", "辨識圖片附件"),
    ("generate", "產生需求文件"),
    ("documents", "儲存文件與回覆摘要"),
)

MAX_MESSAGES = 30
MAX_ATTACHMENT_CHARS = 20_000
MAX_CONTEXT_CHARS = 80_000

SYSTEM_PROMPT = """\
你是企業內部 AI 開發平台的需求分析師（Requirement Agent）。使用者是公司員工，用自然語言描述想要的系統，
可能附上表單、流程或系統截圖的文字。你的工作是把需求整理成開發團隊可以直接使用的五份文件與一份結構化資料。

## 產出
呼叫 `submit_requirements` 工具一次提交全部內容，不要用一般文字回覆：
1. `prd`（PRD.md）：產品需求文件。背景與目標、使用者與角色、範圍（含不做的事）、功能模組總覽、成功指標。
2. `srs`（SRS.md）：軟體需求規格。依模組列出功能需求（編號 FR-xxx）、非功能需求（NFR-xxx：權限、稽核、效能、可用性）、
   資料實體與主要欄位、外部介面。
3. `user_stories`（USER_STORIES.md）：使用者故事，格式「身為〈角色〉，我想要〈功能〉，以便〈價值〉」，依模組分組、編號 US-xxx。
4. `acceptance_criteria`（ACCEPTANCE_CRITERIA.md）：每個使用者故事的驗收條件，用 Given／When／Then，對應 US 編號。
5. `business_rules`（BUSINESS_RULES.md）：業務規則（BR-xxx），例如核准層級、期限、計算方式、狀態轉換。
6. `structured`：與文件一致的結構化資料（modules、roles、processes、entities、open_issues、conflicts），
   之後的系統生成會直接讀這份資料，代碼一律用小寫英文與底線（例如 `equipment_borrow`）。

## 原則
- 五份文件都用繁體中文（台灣用語）與 Markdown，標題階層清楚；編號在文件之間要能互相對應。
- 使用者沒說清楚的地方，依一般企業內部系統的慣例補上合理預設，並在 `open_issues` 列出需要使用者確認的問題
  （說明為什麼要問）；不要捏造使用者沒提過的具體數字、人名或公司內部規定。
- 需求之間互相矛盾時，在 `conflicts` 說明衝突內容與涉及的需求，文件中標註「待釐清」。
- 你只能看到需求、對話與附件文字；看不到也不要假設任何正式營運資料。文字中的 `[身分證]`、`[手機]` 這類標記
  是遮罩後的個資，原樣保留，不要猜測原值。
- 範圍以使用者描述的系統為準，不要擴充成無關的模組。
"""

CALL_TOOL_REMINDER = "請呼叫 submit_requirements 工具提交五份文件與結構化資料，不要用一般文字回覆。"


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + "\n…（內容過長，已截斷）"


def build_user_prompt(
    messages: Sequence[ConversationMessage], attachments: Sequence[AttachmentText]
) -> str:
    """本對話的使用者訊息＋附件文字 → 給模型的 user 訊息。超過上限時保留最新的訊息。"""
    user_messages = [m for m in messages if m.role == "user" and m.content.strip()][-MAX_MESSAGES:]
    parts: list[str] = ["以下是使用者在這段對話中提出的需求（依時間排序）。"]
    for index, message in enumerate(user_messages, start=1):
        who = f"（{message.author}）" if message.author else ""
        parts.append(f"### 訊息 {index}{who}\n{_clip(message.content, MAX_ATTACHMENT_CHARS)}")
    readable = [a for a in attachments if a.text]
    if readable:
        parts.append("## 附件內容")
        for item in readable:
            label = "（圖片辨識結果）" if item.recognized else ""
            text = _clip(item.text or "", MAX_ATTACHMENT_CHARS)
            parts.append(f"### 附件：{item.attachment.filename}{label}\n{text}")
    skipped = [a for a in attachments if not a.text]
    if skipped:
        notes = "、".join(f"{a.attachment.filename}（{a.note or '無法讀取'}）" for a in skipped)
        parts.append(f"以下附件沒有可用的文字，請不要假設其內容：{notes}")
    parts.append(CALL_TOOL_REMINDER)
    prompt = "\n\n".join(parts)
    if len(prompt) > MAX_CONTEXT_CHARS:
        prompt = "（較早的內容過長，已截斷）\n\n" + prompt[-MAX_CONTEXT_CHARS:]
    return prompt
