"""Orchestrator：任務樹、下一個可執行的階段、父任務狀態彙總、狀態轉換規則。"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from jb_one_agents.agents import agent_for_stage
from jb_one_agents.orchestrator import (
    CODE_STAGE_KEYS,
    DEFERRED_STAGES,
    STAGES,
    STAGES_BY_KEY,
    InvalidTransitionError,
    aggregate_status,
    check_transition,
    next_runnable,
    plan_generation,
    skips_remaining_stages,
    stages_after,
)


@dataclass
class Child:
    status: str
    order_index: int
    implemented: bool


def test_plan_lists_phase4_stages() -> None:
    plan = plan_generation()
    assert [s.name for s in plan.stages] == [
        "需求分析",
        "架構設計",
        "資料庫設計",
        "後端",
        "前端",
        "建置與檢查",
        "測試環境部署",
    ]
    assert [s.agent_code for s in plan.stages] == ["A02", "A03", "A05", "A06", "A07", "A11", "A11"]
    assert plan.agent_code == "A01"
    # 建立任務時只要求需求分析與架構設計；程式碼階段在任務樹上 queued，等合約決定（#52）
    assert [s.stage for s in plan.runnable_stages] == ["requirement", "architecture"]
    assert {s.initial_status for s in plan.stages} == {"queued"}
    assert all(s.implemented for s in plan.stages)
    assert {s.stage for s in plan.stages if not s.runnable} == set(CODE_STAGE_KEYS)
    # 每個可執行的階段都要有對應的 Agent 實作；程式碼階段除了部署（#54）都已實作（#53）
    assert all(agent_for_stage(s.stage) for s in plan.runnable_stages)
    code_stages = [s.stage for s in plan.stages if s.stage in CODE_STAGE_KEYS]
    assert [stage for stage in code_stages if agent_for_stage(stage)] == [
        "database",
        "backend",
        "frontend",
        "build",
    ]
    assert agent_for_stage("deployment") is None
    assert len(STAGES) == 7


def test_deferred_stages_keep_keys_for_old_task_trees() -> None:
    """UI／流程（Phase 3 #86 接回）與測試／安全（Phase 5）不在新任務樹上，但 key 與名稱還查得到。"""
    planned = {s.stage for s in plan_generation().stages}
    for key, note in [
        ("ui", "Phase 3"),
        ("workflow", "Phase 3"),
        ("testing", "Phase 5"),
        ("security", "Phase 5"),
    ]:
        assert key not in planned
        stage = STAGES_BY_KEY[key]
        assert stage.note is not None and note in stage.note
        assert not stage.implemented
    assert {s.key for s in DEFERRED_STAGES} == {"ui", "workflow", "testing", "security"}


def test_next_runnable_stops_after_failure() -> None:
    children = [Child("queued", 0, True), Child("not_implemented", 1, False)]
    assert next_runnable(children) is children[0]
    children[0].status = "succeeded"
    assert next_runnable(children) is None
    failed = [Child("failed", 0, True), Child("queued", 1, True)]
    assert next_runnable(failed) is None
    running = [Child("running", 0, True)]
    assert next_runnable(running) is None
    skipped = [Child("succeeded", 0, True), Child("skipped", 1, True)]
    assert next_runnable(skipped) is None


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
        # #52：合約沒有服務，程式碼階段 skipped，不參與彙總
        (["succeeded", "succeeded", "skipped", "skipped"], "succeeded"),
        (["succeeded", "waiting_user", "queued", "queued"], "waiting_user"),
    ],
)
def test_aggregate_status(statuses: list[str], expected: str) -> None:
    assert aggregate_status(statuses) == expected


def test_qa_result_skips_every_later_queued_stage() -> None:
    """#64：需求階段是純問答時，之後還在 queued 的階段（架構設計、程式碼階段）全部要略過。"""
    assert skips_remaining_stages({"mode": "qa", "remaining_stages": "skipped"})
    assert not skips_remaining_stages({"mode": "new_app", "version": 1})
    assert not skips_remaining_stages(None)
    children = [
        Child("succeeded", 0, True),  # 需求分析
        Child("queued", 1, True),  # 架構設計
        Child("queued", 3, True),
        Child("skipped", 2, True),  # 已略過的不再處理
        Child("not_implemented", 4, False),
    ]
    assert [c.order_index for c in stages_after(children, 0)] == [1, 3]
    assert stages_after(children, 3) == []


def test_transitions() -> None:
    check_transition("queued", "running")
    check_transition("running", "succeeded")
    check_transition("running", "waiting_user")
    check_transition("waiting_user", "running")
    check_transition("failed", "queued")  # 重新執行
    check_transition("queued", "skipped")  # 合約沒有服務（#52）
    check_transition("waiting_user", "succeeded")  # Owner 確認合約（#52）
    for current, target in [
        ("cancelled", "queued"),
        ("handed_over", "queued"),
        ("succeeded", "running"),
        ("not_implemented", "running"),
        ("queued", "succeeded"),
        ("skipped", "queued"),
        ("running", "skipped"),
    ]:
        with pytest.raises(InvalidTransitionError):
            check_transition(current, target)
