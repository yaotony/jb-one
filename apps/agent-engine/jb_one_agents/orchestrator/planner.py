"""Orchestrator：建立任務樹、決定下一個要跑的階段、由子任務彙總父任務狀態。

這裡只有純邏輯（不碰資料庫）；持久化在 apps/api（建立）與 apps/worker（執行）。

任務狀態機（#24）：`queued → running → waiting_user → running → succeeded | failed | cancelled |
handed_over`。這張票（#27）只會用到 queued、running、succeeded、failed；`not_implemented` 是
尚未實作的階段的固定狀態，不參與彙總。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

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
)
TERMINAL_STATUSES: frozenset[str] = frozenset({"succeeded", "failed", "cancelled", "handed_over"})

# 允許的狀態轉換；worker／api 轉換前都要檢查
TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"running", "failed", "cancelled", "handed_over"}),
    "running": frozenset({"waiting_user", "succeeded", "failed", "cancelled", "handed_over"}),
    # 使用者回覆釐清後子任務改回 queued 等 worker 接手（#28）；父任務由 worker 轉 running
    "waiting_user": frozenset({"queued", "running", "failed", "cancelled", "handed_over"}),
    "succeeded": frozenset(),
    # 重新執行（#29 `POST /ai/tasks/{id}/retry`）：失敗的任務與子任務回到 queued
    "failed": frozenset({"queued"}),
    "cancelled": frozenset(),
    "handed_over": frozenset(),
    "not_implemented": frozenset(),
}

GENERATE_TASK_TYPE = "generate"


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
        return tuple(stage for stage in self.stages if stage.implemented)


def plan_generation(stages: Sequence[StageDefinition] = STAGES) -> TaskPlan:
    """一句話需求 → 完整任務樹（父任務 A01＋全部階段）。

    第一版不依需求內容調整階段（新應用、修改、問答的判斷由 Requirement Agent 之後的票處理）。
    """
    return TaskPlan(
        task_type=GENERATE_TASK_TYPE,
        agent_code=ORCHESTRATOR_CODE,
        stages=tuple(
            PlannedStage(s.key, s.agent_code, s.name, index, s.implemented)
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
        if not child.implemented or child.status == "not_implemented":
            continue
        if child.status == "succeeded":
            continue
        return child if child.status == "queued" else None
    return None


def aggregate_status(statuses: Sequence[str]) -> TaskStatus:
    """父任務狀態由子任務彙總（`not_implemented` 不計）。"""
    active = [s for s in statuses if s != "not_implemented"]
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
