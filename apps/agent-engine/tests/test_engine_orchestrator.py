"""Orchestrator：任務樹、下一個可執行的階段、父任務狀態彙總、狀態轉換規則。"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from jb_one_agents.agents import agent_for_stage
from jb_one_agents.orchestrator import (
    CODE_STAGE_KEYS,
    CONTINUE_INPUT_KEY,
    DEFERRED_STAGES,
    DOCUMENTS_WAITING_REASON,
    GENERATION_STAGE_KEYS,
    METADATA_STAGE_KEYS,
    RELEASE_STAGE_KEY,
    STAGES,
    STAGES_BY_KEY,
    InvalidTransitionError,
    aggregate_status,
    check_transition,
    documents_gate_pending,
    has_metadata_stages,
    is_continued,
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


def test_plan_lists_metadata_then_code_stages() -> None:
    """#86：需求分析後面插入 5 個 Metadata 階段，服務合約與程式碼階段整段往後移；
    P6-g2 #72：自動化流程（A08）接在產生版本與測試部署之後。"""
    plan = plan_generation()
    assert [s.stage for s in plan.stages] == [
        "requirement",
        "app_skeleton",
        "data_model",
        "ui",
        "workflow",
        "app_release",
        "automation",
        "architecture",
        "database",
        "backend",
        "frontend",
        "build",
        "deployment",
        "testing",
    ]
    assert [s.name for s in plan.stages] == [
        "需求分析",
        "應用架構",
        "資料模型",
        "UI 生成",
        "流程",
        "產生版本與測試部署",
        "自動化流程",
        "架構設計",
        "資料庫設計",
        "後端",
        "前端",
        "建置與檢查",
        "測試環境部署",
        "測試",
    ]
    assert [s.agent_code for s in plan.stages] == [
        "A02",
        "A03",
        "A05",
        "A04",
        "A08",
        "A11",
        "A08",
        "A03",
        "A05",
        "A06",
        "A07",
        "A11",
        "A11",
        "A09",
    ]
    assert plan.agent_code == "A01"
    # 建立任務時要求需求分析、五個 Metadata 階段、架構設計與測試（P5-b1 #75）；程式碼階段在任務樹上
    # queued，等服務合約決定（#52）
    assert [s.stage for s in plan.runnable_stages] == [
        "requirement",
        *GENERATION_STAGE_KEYS,
        RELEASE_STAGE_KEY,
        "automation",
        "architecture",
        "testing",
    ]
    assert {s.initial_status for s in plan.stages} == {"queued"}
    assert all(s.implemented for s in plan.stages)
    assert {s.stage for s in plan.stages if not s.runnable} == set(CODE_STAGE_KEYS)
    # 每個可執行的階段都要有對應的 Agent 實作；程式碼階段全部有執行者（#53、部署 P4-f #54）
    assert all(agent_for_stage(s.stage) for s in plan.runnable_stages)
    code_stages = [s.stage for s in plan.stages if s.stage in CODE_STAGE_KEYS]
    assert [stage for stage in code_stages if agent_for_stage(stage)] == [
        "database",
        "backend",
        "frontend",
        "build",
        "deployment",
    ]
    deployment = agent_for_stage("deployment")
    assert deployment is not None and deployment.code == "A11"
    assert deployment.code_stage and not deployment.uses_model
    assert len(STAGES) == 14
    # Metadata 階段的 Agent 與 registry 的階段代碼一致（同一個 Agent 代碼可以有多個階段）
    for stage in plan.stages:
        definition = agent_for_stage(stage.stage)
        if definition is not None:
            assert definition.code == stage.agent_code, stage.stage
    release = agent_for_stage(RELEASE_STAGE_KEY)
    assert release is not None and release.release_stage and not release.uses_model
    assert {*GENERATION_STAGE_KEYS, RELEASE_STAGE_KEY} == METADATA_STAGE_KEYS


def test_deferred_stages_keep_keys_for_old_task_trees() -> None:
    """安全檢查（Phase 5）不在新任務樹上，但 key 與名稱還查得到；UI／流程已由 #86 接回，
    測試由 P5-b1（#75）接回成最後一個階段（舊任務樹的 not_implemented 測試子任務照樣顯示）。"""
    planned = [s.stage for s in plan_generation().stages]
    security = STAGES_BY_KEY["security"]
    assert "security" not in planned
    assert security.note is not None and "Phase 5" in security.note
    assert not security.implemented
    assert {s.key for s in DEFERRED_STAGES} == {"security"}
    assert planned[-1] == "testing" and STAGES_BY_KEY["testing"].implemented
    assert STAGES_BY_KEY["testing"].kind == "agent"
    for key in ("ui", "workflow"):
        assert key in planned and STAGES_BY_KEY[key].implemented
        assert STAGES_BY_KEY[key].kind == "agent"


def test_testing_runs_after_deployment_or_after_skipped_code_stages() -> None:
    """`next_runnable` 依順序：deployment 成功後輪到 testing；

    程式碼階段全部 skipped 時接在架構設計之後。
    """
    stages = [s.stage for s in plan_generation().stages]

    @dataclass
    class Child:
        stage: str
        order_index: int
        status: str
        implemented: bool = True

    def tree(statuses: dict[str, str]) -> list[Child]:
        return [Child(stage, i, statuses.get(stage, "succeeded")) for i, stage in enumerate(stages)]

    code = ("database", "backend", "frontend", "build", "deployment")
    after_deploy = tree({"testing": "queued"})
    found = next_runnable(after_deploy)
    assert found is not None and found.stage == "testing"
    skipped = tree({**dict.fromkeys(code, "skipped"), "testing": "queued"})
    found = next_runnable(skipped)
    assert found is not None and found.stage == "testing"
    # deployment 還沒好：不會跳過它先跑 testing
    waiting = tree({"deployment": "queued", "testing": "queued"})
    found = next_runnable(waiting)
    assert found is not None and found.stage == "deployment"
    # QA 失敗：父任務彙總成 failed
    assert aggregate_status([c.status for c in tree({"testing": "failed"})]) == "failed"


@dataclass
class Staged:
    stage: str | None


def test_documents_gate_waits_for_continue_only_on_metadata_task_trees() -> None:
    new_tree = [Staged(s.stage) for s in plan_generation().stages]
    old_tree = [Staged(s) for s in ("requirement", "architecture", "database")]
    assert has_metadata_stages(new_tree) and not has_metadata_stages(old_tree)
    # 需求分析本身不擋；之後的階段在 continue 之前都擋
    assert not documents_gate_pending({}, new_tree, new_tree[0])
    assert documents_gate_pending({}, new_tree, new_tree[1])
    assert documents_gate_pending(None, new_tree, new_tree[6])
    assert not documents_gate_pending({}, new_tree, None)
    # continue 之後（重新執行也一樣）不再擋
    continued = {
        CONTINUE_INPUT_KEY: {"at": "2026-12-26T00:00:00+00:00", "by": "u", "documents_version": 1}
    }
    assert is_continued(continued) and not is_continued({})
    assert not documents_gate_pending(continued, new_tree, new_tree[1])
    # 舊任務樹（沒有 Metadata 階段）不受影響
    assert not documents_gate_pending({}, old_tree, old_tree[1])
    assert DOCUMENTS_WAITING_REASON == "confirm_documents"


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
    """#64：需求階段是純問答時，之後還在 queued 的階段全部要略過。

    包括 Metadata 生成、發布、架構設計與程式碼階段。
    """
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
    check_transition("running", "skipped")  # 自動化流程判斷不需要（P6-g2 #72）
    for current, target in [
        ("cancelled", "queued"),
        ("handed_over", "queued"),
        ("succeeded", "running"),
        ("not_implemented", "running"),
        ("queued", "succeeded"),
        ("skipped", "queued"),
        ("skipped", "running"),
    ]:
        with pytest.raises(InvalidTransitionError):
            check_transition(current, target)
