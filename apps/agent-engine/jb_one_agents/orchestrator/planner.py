"""Orchestrator：建立任務樹、決定下一個要跑的階段、由子任務彙總父任務狀態。

這裡只有純邏輯（不碰資料庫）；持久化在 apps/api（建立）與 apps/worker（執行）。

任務狀態機（#24）：`queued → running → waiting_user → running → succeeded | failed | cancelled |
handed_over`。不參與彙總的狀態（`INACTIVE_STATUSES`）：

- `not_implemented`：舊任務樹上尚未實作的佔位階段（固定狀態）。
- `skipped`（#52）：服務合約沒有任何服務，程式碼階段由 worker 從 queued 改成 skipped；
  需求階段是純問答（#64，結果帶 `remaining_stages="skipped"`）時，之後的階段全部改成 skipped；
  自動化流程階段（P6-g2 #72）判斷需求沒有自動化需要時回 `stage_status="skipped"`，
  worker 把它從 running 改成 skipped（`STAGE_STATUS_KEY`）。

服務合約有服務時（#52）：架構設計子任務 `waiting_user` 等 Project Owner 確認合約；確認後子任務
`succeeded`、父任務 `waiting_user → queued` 並交給 worker，依序執行程式碼階段（#53）。

程式碼階段（#53）另外兩個轉換：
- 父任務 `running → queued`：程式碼階段全部完成、下一個階段（測試環境部署）還沒有 Agent，
  父任務停在「建置通過、待合併」（`result.code_status="awaiting_merge"`），等 P4-f（#54）接手。
- 子任務 `succeeded → queued`：Owner 在平台對 PR 留意見，該服務的程式碼階段與建置與檢查階段
  重新排入，產生新 commit 再跑一次檢查（只有程式碼階段會這樣用，api 端負責判斷）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from jb_one_agents.orchestrator.stages import ORCHESTRATOR_CODE, STAGES, StageDefinition

TaskStatus = Literal[
    "queued",
    "running",
    "waiting_user",
    "succeeded",
    "failed",
    "cancelled",
    "handed_over",
    "not_implemented",
    "skipped",
]
TASK_STATUSES: tuple[TaskStatus, ...] = (
    "queued",
    "running",
    "waiting_user",
    "succeeded",
    "failed",
    "cancelled",
    "handed_over",
    "not_implemented",
    "skipped",
)
TERMINAL_STATUSES: frozenset[str] = frozenset({"succeeded", "failed", "cancelled", "handed_over"})
# 不參與父任務彙總、也不會再被執行的子任務狀態
INACTIVE_STATUSES: frozenset[str] = frozenset({"not_implemented", "skipped"})

# 允許的狀態轉換；worker／api 轉換前都要檢查
TRANSITIONS: dict[str, frozenset[str]] = {
    # skipped：服務合約沒有服務時，程式碼階段直接略過（#52）
    "queued": frozenset({"running", "failed", "cancelled", "handed_over", "skipped"}),
    # queued：程式碼階段完成、停在「建置通過、待合併」等下一個 Agent（#53）
    # skipped：自動化流程階段判斷不需要（P6-g2 #72，`STAGE_STATUS_KEY`）
    "running": frozenset(
        {"queued", "waiting_user", "succeeded", "failed", "cancelled", "handed_over", "skipped"}
    ),
    # 使用者回覆釐清後子任務改回 queued 等 worker 接手（#28）；父任務由 worker 轉 running
    # Project Owner 確認服務合約時，等待確認的架構設計子任務直接 succeeded（#52）
    "waiting_user": frozenset(
        {"queued", "running", "succeeded", "failed", "cancelled", "handed_over"}
    ),
    # queued：Owner 對 PR 留意見，程式碼階段重新執行（#53）
    "succeeded": frozenset({"queued"}),
    # 重新執行（#29 `POST /ai/tasks/{id}/retry`）：失敗的任務與子任務回到 queued
    "failed": frozenset({"queued"}),
    "cancelled": frozenset(),
    "handed_over": frozenset(),
    "not_implemented": frozenset(),
    "skipped": frozenset(),
}

GENERATE_TASK_TYPE = "generate"

# 階段結果（`AgentResult.data`）的旗標（#64）：`remaining_stages="skipped"`＝這個階段之後的階段都
# 不需要執行。例如需求階段是純問答（依知識庫回答、不產需求文件），
# 之後的 Metadata 生成、發布、架構設計與程式碼階段都沒有東西可做。
REMAINING_STAGES_KEY = "remaining_stages"
REMAINING_STAGES_SKIPPED = "skipped"
# 階段結果的旗標（P6-g2 #72）：`stage_status="skipped"`＝這個階段自己判斷不需要做（例如需求沒有
# 通知、排程、串接或報表寄送，自動化流程階段不產生任何流程）；worker 把子任務 running → skipped
STAGE_STATUS_KEY = "stage_status"
STAGE_SKIPPED = "skipped"


class InvalidTransitionError(ValueError):
    pass


def check_transition(current: str, target: str) -> None:
    if target not in TRANSITIONS.get(current, frozenset()):
        raise InvalidTransitionError(f"任務狀態不能從 {current} 轉成 {target}")


@dataclass(frozen=True)
class PlannedStage:
    stage: str
    agent_code: str
    name: str
    order_index: int
    implemented: bool
    # 建立任務時就要執行（要求 Agent 已啟用）；程式碼階段 implemented=True 但 runnable=False，
    # 由服務合約決定要不要執行（#52、#53）
    runnable: bool = True

    @property
    def initial_status(self) -> TaskStatus:
        return "queued" if self.implemented else "not_implemented"


@dataclass(frozen=True)
class TaskPlan:
    task_type: str
    agent_code: str
    stages: tuple[PlannedStage, ...]

    @property
    def runnable_stages(self) -> tuple[PlannedStage, ...]:
        """worker 會執行的階段：建立任務時要求對應 Agent 已啟用，預算與逾時也只加總這些。"""
        return tuple(stage for stage in self.stages if stage.implemented and stage.runnable)


def plan_generation(stages: Sequence[StageDefinition] = STAGES) -> TaskPlan:
    """一句話需求 → 完整任務樹（父任務 A01＋全部階段）。

    不依需求內容調整階段：程式碼階段要不要執行由架構設計的服務合約決定（#52）。
    """
    return TaskPlan(
        task_type=GENERATE_TASK_TYPE,
        agent_code=ORCHESTRATOR_CODE,
        stages=tuple(
            PlannedStage(s.key, s.agent_code, s.name, index, s.implemented, s.runnable)
            for index, s in enumerate(stages)
        ),
    )


class ChildState(Protocol):
    @property
    def status(self) -> str: ...

    @property
    def order_index(self) -> int: ...

    @property
    def implemented(self) -> bool: ...


def next_runnable[T: ChildState](children: Sequence[T]) -> T | None:
    """依順序找下一個要執行的階段；前面的階段沒有成功就停止（回傳 None）。"""
    for child in sorted(children, key=lambda c: c.order_index):
        if not child.implemented or child.status in INACTIVE_STATUSES:
            continue
        if child.status == "succeeded":
            continue
        return child if child.status == "queued" else None
    return None


def skips_remaining_stages(result: Mapping[str, Any] | None) -> bool:
    """階段結果要求略過之後的全部階段（#64，見 `REMAINING_STAGES_KEY`）。"""
    return (result or {}).get(REMAINING_STAGES_KEY) == REMAINING_STAGES_SKIPPED


def stage_skipped(result: Mapping[str, Any] | None) -> bool:
    """階段結果表示「這個階段自己判斷不需要做」（P6-g2 #72，見 `STAGE_STATUS_KEY`）。"""
    return (result or {}).get(STAGE_STATUS_KEY) == STAGE_SKIPPED


def stages_after[T: ChildState](children: Sequence[T], order_index: int) -> list[T]:
    """排在 `order_index` 之後、還在 queued 的階段（要改成 skipped 的對象，依順序）。"""
    return sorted(
        (c for c in children if c.order_index > order_index and c.status == "queued"),
        key=lambda c: c.order_index,
    )


def aggregate_status(statuses: Sequence[str]) -> TaskStatus:
    """父任務狀態由子任務彙總（`not_implemented`、`skipped` 不計）。"""
    active = [s for s in statuses if s not in INACTIVE_STATUSES]
    if not active:
        return "succeeded"
    for status in ("failed", "cancelled", "handed_over", "waiting_user", "running"):
        if status in active:
            return status
    if all(s == "succeeded" for s in active):
        return "succeeded"
    if any(s == "succeeded" for s in active):
        return "running"
    return "queued"
