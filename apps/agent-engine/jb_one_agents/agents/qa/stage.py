"""任務樹的 `testing` 階段（A09，P5-b1 #75）：平台邏輯，**不呼叫模型**。

在 `deployment` 成功之後（程式碼階段全部 skipped 時接在架構設計之後）執行，對象是當時的
`test_version_id`：

    prepare（重建 QA schema、登記身分夾具）→ execute（依序跑平台產生的案例）→ report

- 通過：階段 succeeded，結果帶 `qa_run_id`、`qa_summary`、`qa_url`。
- 有案例失敗：先把同樣的結果寫進子任務（畫面要顯示各類型的通過、失敗數），再丟
  `AgentError("QA_FAILED")`（任務失敗原因 `qa_failed`），訊息列出失敗的案例標題（最多 20 筆）與
  QA 執行的連結。這時應用已經在測試環境，可以試用，只是不能申請發布。
- QA 環境無法使用（runtime 不可用、prepare 失敗）或 QA 被取消：
  `AgentError("QA_ENVIRONMENT_UNAVAILABLE")`（失敗原因 `qa_error`；平台問題，不算應用失敗）。

不做自動修正迴圈（P5-b2 #140）：使用者處理後在應用的「測試」分頁手動重跑。
資料庫、runtime 呼叫都在 worker 的 `QaStageRuntime` 實作；這裡只有流程與訊息。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from jb_one_agents.agents.base import AgentError, AgentResult, AgentRuntime
from jb_one_agents.agents.qa.model import CASE_TYPE_LABELS

QA_AGENT_CODE = "A09"
QA_STEP_LABELS: tuple[tuple[str, str], ...] = (
    ("prepare", "準備 QA 環境"),
    ("execute", "執行平台自動產生的測試"),
    ("report", "整理測試結果"),
)
FAILED_TITLES_LIMIT = 20


@dataclass(frozen=True)
class QaRunOutcome:
    qa_run_id: uuid.UUID
    application_id: uuid.UUID
    app_version_id: uuid.UUID
    version: int
    # passed｜failed｜error｜cancelled
    status: str
    summary: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None

    @property
    def url(self) -> str:
        return f"/applications/{self.application_id}?tab=tests&run={self.qa_run_id}"


class QaStageRuntime(AgentRuntime, Protocol):
    async def run_qa(self) -> QaRunOutcome:
        """對目前的測試版本建立並執行一次 QA（`triggered_by=agent`、`task_id`＝這個子任務）。"""
        ...

    async def save_stage_result(self, data: dict[str, Any]) -> None:
        """失敗前先把結果寫進子任務的 `result`（階段失敗時 `result` 不會被覆蓋）。"""
        ...


def summary_text(summary: dict[str, Any]) -> str:
    by_type = summary.get("by_type") or {}
    parts = []
    for key, label in CASE_TYPE_LABELS.items():
        counts = by_type.get(key)
        if not counts:
            continue
        parts.append(f"{label} {counts.get('passed', 0)}/{counts.get('total', 0)}")
    total = summary.get("total", 0)
    passed = summary.get("passed", 0)
    detail = "，".join(parts)
    return f"通過 {passed}/{total}" + (f"（{detail}）" if detail else "")


async def run_testing_stage(runtime: QaStageRuntime) -> AgentResult:
    await runtime.log("step", step="prepare", status="started")
    outcome = await runtime.run_qa()
    await runtime.log(
        "step",
        step="report",
        status="completed",
        qa_run_id=str(outcome.qa_run_id),
        qa=outcome.status,
    )
    data: dict[str, Any] = {
        "qa_run_id": str(outcome.qa_run_id),
        "qa_status": outcome.status,
        "qa_summary": outcome.summary,
        "qa_url": outcome.url,
        "app_version_id": str(outcome.app_version_id),
        "version": outcome.version,
    }
    counts = summary_text(outcome.summary)
    if outcome.status == "passed":
        summary = f"v{outcome.version} QA 測試通過：{counts}"
        await runtime.post_message(f"{summary}。查看 QA 執行：{outcome.url}")
        return AgentResult(summary=summary, data={"summary": summary, **data})
    await runtime.save_stage_result({"summary": counts, **data})
    if outcome.status == "failed":
        titles = [str(c.get("title")) for c in outcome.summary.get("failed_cases") or []]
        listed = "；".join(titles[:FAILED_TITLES_LIMIT])
        problems = int(outcome.summary.get("failed", 0)) + int(outcome.summary.get("error", 0))
        more = f"…（共 {problems} 個）" if problems > min(len(titles), FAILED_TITLES_LIMIT) else ""
        raise AgentError(
            "QA_FAILED",
            f"v{outcome.version} QA 測試沒有通過（{counts}）。失敗的案例：{listed}{more}。"
            f"應用已在測試環境可以試用，但不能申請發布。查看 QA 執行：{outcome.url}",
        )
    reason = outcome.error_message or (
        "QA 已被取消" if outcome.status == "cancelled" else "QA 環境無法使用"
    )
    raise AgentError(
        "QA_ENVIRONMENT_UNAVAILABLE",
        f"v{outcome.version} 的 QA 沒有完成：{reason}。這是平台問題，不是應用的錯誤；"
        f"請稍後在應用的「測試」分頁重新執行。查看 QA 執行：{outcome.url}",
    )
