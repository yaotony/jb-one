"""Orchestrator：任務樹、下一個可執行的階段、父任務狀態彙總、狀態轉換規則。"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from jb_one_agents.agents import agent_for_stage
from jb_one_agents.orchestrator import (
    STAGES,
    InvalidTransitionError,
    aggregate_status,
    check_transition,
    next_runnable,
    plan_generation,
)


@dataclass
class Child:
    status: str
    order_index: int
    implemented: bool


def test_plan_lists_all_stages_but_only_requirement_runs() -> None:
    plan = plan_generation()
    assert [s.name for s in plan.stages] == [
        "需求分析",
        "架構設計",
        "資料庫設計",
        "UI 生成",
        "後端",
        "前端",
        "流程",
        "測試",
        "安全檢查",
        "部署",
    ]
    assert plan.agent_code == "A01"
    assert [s.stage for s in plan.runnable_stages] == ["requirement"]
    assert {s.initial_status for s in plan.stages[1:]} == {"not_implemented"}
    assert plan.stages[0].initial_status == "queued"
    # 每個可執行的階段都要有對應的 Agent 實作
    assert all(agent_for_stage(s.stage) for s in plan.runnable_stages)
    assert len(STAGES) == 10


def test_next_runnable_stops_after_failure() -> None:
    children = [Child("queued", 0, True), Child("not_implemented", 1, False)]
    assert next_runnable(children) is children[0]
    children[0].status = "succeeded"
    assert next_runnable(children) is None
    failed = [Child("failed", 0, True), Child("queued", 1, True)]
    assert next_runnable(failed) is None
    running = [Child("running", 0, True)]
    assert next_runnable(running) is None


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        (["queued", "not_implemented"], "queued"),
        (["running", "not_implemented"], "running"),
        (["succeeded", "not_implemented", "not_implemented"], "succeeded"),
        (["succeeded", "queued"], "running"),
        (["failed", "not_implemented"], "failed"),
        (["succeeded", "waiting_user"], "waiting_user"),
        (["cancelled", "queued"], "cancelled"),
        (["not_implemented"], "succeeded"),
    ],
)
def test_aggregate_status(statuses: list[str], expected: str) -> None:
    assert aggregate_status(statuses) == expected


def test_transitions() -> None:
    check_transition("queued", "running")
    check_transition("running", "succeeded")
    check_transition("running", "waiting_user")
    check_transition("waiting_user", "running")
    check_transition("failed", "queued")  # 重新執行
    for current, target in [
        ("cancelled", "queued"),
        ("handed_over", "queued"),
        ("succeeded", "running"),
        ("not_implemented", "running"),
        ("queued", "succeeded"),
    ]:
        with pytest.raises(InvalidTransitionError):
            check_transition(current, target)
