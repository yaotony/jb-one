"""任務失敗原因的人話對照表（#29）。api 與 worker 共用；前端同一份在
`packages/shared-types/src/tasks.ts` 的 `TASK_FAILURE_REASONS`（兩邊要一起改）。

任務失敗時 `agent_tasks.error`（與 `result.error`）＝
`{code, message, stage, suggestion, detail_code}`：

- `code`：下表的原因代碼（budget_exceeded、timeout…），前端依它顯示標題與建議。
- `message`：這次失敗的具體說明（人話，例如「需求分析超過 900 秒沒有完成」）。
- `suggestion`：下一步建議（取自下表）。
- `detail_code`：原始錯誤代碼（Gateway 的 `AI_PROVIDER_UNAVAILABLE`、Agent 的
  `AI_OUTPUT_TRUNCATED`…），給資訊中心追查用。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from jb_one_llm import (
    BudgetExceededError,
    CircuitOpenError,
    GatewayError,
    ProviderNotConfiguredError,
    ProviderRateLimitedError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)


@dataclass(frozen=True)
class FailureReason:
    title: str
    suggestion: str


BUDGET_EXCEEDED = "budget_exceeded"
TIMEOUT = "timeout"
PROVIDER_UNAVAILABLE = "provider_unavailable"
PROVIDER_ERROR = "provider_error"
ATTACHMENT_PARSE_FAILED = "attachment_parse_failed"
MONTHLY_BUDGET_EXCEEDED = "monthly_budget_exceeded"
AGENT_ERROR = "agent_error"
QUEUE_UNAVAILABLE = "queue_unavailable"
# Metadata 生成（#86）
DSL_INVALID = "dsl_invalid"
DEPLOY_REJECTED = "deploy_rejected"
DEPLOY_FAILED = "deploy_failed"
# QA（P5-b1 #75）：測試沒有通過（應用失敗）、QA 環境無法使用（平台問題）
QA_FAILED = "qa_failed"
QA_ERROR = "qa_error"
# 自動化流程（P6-g2 #72）：AI 多次修正仍交不出合格的自動化流程
AUTOMATION_INVALID = "automation_invalid"

FAILURE_REASONS: dict[str, FailureReason] = {
    BUDGET_EXCEEDED: FailureReason(
        "Token 預算用完",
        "需求內容太多或來回修正太多次。請把需求拆小後重新送出；需要更多預算請聯絡資訊中心。",
    ),
    TIMEOUT: FailureReason(
        "模型逾時",
        "模型在時限內沒有完成。通常是暫時性的，請按「重新執行」；持續發生請聯絡資訊中心。",
    ),
    PROVIDER_UNAVAILABLE: FailureReason(
        "供應商暫時不可用",
        "模型供應商暫時無法使用，請稍等幾分鐘後按「重新執行」。",
    ),
    PROVIDER_ERROR: FailureReason(
        "模型呼叫失敗",
        "模型拒絕了這次請求，重新執行通常無效；請聯絡資訊中心檢查模型設定。",
    ),
    ATTACHMENT_PARSE_FAILED: FailureReason(
        "文件解析失敗",
        "附件無法讀取。請確認檔案沒有損壞或加密，改用 PDF、Word 或純文字重新上傳後再送出。",
    ),
    MONTHLY_BUDGET_EXCEEDED: FailureReason(
        "本月成本已達上限",
        "本月 AI 成本已達平台上限，新的任務暫停。請聯絡資訊中心調整上限，或下個月再送出。",
    ),
    AGENT_ERROR: FailureReason(
        "Agent 無法完成",
        "請依訊息調整需求後按「重新執行」；持續發生請聯絡資訊中心。",
    ),
    QUEUE_UNAVAILABLE: FailureReason(
        "背景工作佇列無法使用",
        "任務沒有開始執行，請稍後按「重新執行」；持續發生請聯絡資訊中心。",
    ),
    DSL_INVALID: FailureReason(
        "應用定義沒有通過驗證",
        "AI 多次修正仍不合格。請把需求描述得更具體（實體欄位、角色、流程），或拆小範圍後按"
        "「重新執行」；訊息列出了出錯的位置。",
    ),
    DEPLOY_REJECTED: FailureReason(
        "有破壞性的資料結構變更",
        "測試環境只允許新增欄位或資料表。請在對話說明改成「新增欄位、保留舊欄位」後重新生成，"
        "或到應用頁重設測試資料。",
    ),
    DEPLOY_FAILED: FailureReason(
        "部署到測試環境失敗",
        "通常是暫時性的，請稍後按「重新執行」；持續發生請聯絡資訊中心。",
    ),
    QA_FAILED: FailureReason(
        "QA 測試沒有通過",
        "應用已部署到測試環境可以試用，但不能申請發布。請依失敗的案例調整需求或程式碼服務後，"
        "在應用的「測試」分頁重新執行 QA。",
    ),
    QA_ERROR: FailureReason(
        "QA 環境無法使用",
        "這是平台問題，不是應用的錯誤。請稍後在應用的「測試」分頁重新執行 QA；"
        "持續發生請聯絡資訊中心。",
    ),
    AUTOMATION_INVALID: FailureReason(
        "自動化流程沒有通過驗證",
        "應用已部署到測試環境可以使用，只有自動化流程沒有產生。請把通知、排程或串接的需求描述得"
        "更具體後按「重新執行」，或到自動化中心手動建立流程。",
    ),
}


def failure(
    code: str, message: str, *, stage: str | None = None, detail_code: str | None = None
) -> dict[str, Any]:
    """組任務的 error（`code` 不在對照表時當成 agent_error）。"""
    reason = FAILURE_REASONS.get(code)
    if reason is None:
        code, reason = AGENT_ERROR, FAILURE_REASONS[AGENT_ERROR]
    return {
        "code": code,
        "message": message,
        "stage": stage,
        "suggestion": reason.suggestion,
        "detail_code": detail_code,
    }


def reason_for_gateway_error(exc: GatewayError) -> str:
    """Gateway 錯誤 → 原因代碼。每月上限由呼叫端另外判斷（Gateway 對兩種預算用同一個錯誤）。"""
    if isinstance(exc, BudgetExceededError):
        return BUDGET_EXCEEDED
    if isinstance(exc, ProviderTimeoutError):
        return TIMEOUT
    if isinstance(
        exc,
        ProviderUnavailableError
        | CircuitOpenError
        | ProviderRateLimitedError
        | ProviderNotConfiguredError,
    ):
        return PROVIDER_UNAVAILABLE
    return PROVIDER_ERROR
