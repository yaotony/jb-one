"""Maintenance Agent（A12）：假 Provider 腳本跑完整 LangGraph 圖，與工具邊界（ADR-0004）。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from jb_one_agents.agents import MAINTENANCE_AGENT, agent_tools
from jb_one_agents.agents.maintenance import (
    SUBMIT_DIAGNOSIS_TOOL_NAME,
    ActionOutcome,
    LogLine,
    MetricPoint,
    run_maintenance_agent,
)
from jb_one_agents.agents.maintenance.graph import MAX_ROUNDS
from jb_one_agents.testing import (
    InMemoryMaintenanceRuntime,
    sample_actions,
    sample_diagnosis,
    sample_incident,
)
from jb_one_agents.tools import AGENT_TOOLS, MAINTENANCE_TOOLS, TOOLS
from jb_one_agents.tools.ops import READ_ONLY_TOOL_DEFINITIONS
from jb_one_llm import BudgetExceededError, ToolResultBlock
from jb_one_llm.testing import FakeProvider, FakeStep, make_test_gateway

MOMENT = datetime(2026, 12, 25, 1, 0, tzinfo=UTC)


def _submit(call_id: str = "toolu_submit", **overrides: object) -> FakeStep:
    return FakeStep.reply(
        "",
        tool_calls=[(call_id, SUBMIT_DIAGNOSIS_TOOL_NAME, sample_diagnosis(**overrides))],
        input_tokens=900,
        output_tokens=300,
    )


def _query(name: str, args: dict[str, object], call_id: str = "toolu_q1") -> FakeStep:
    return FakeStep.reply(
        "", tool_calls=[(call_id, name, args)], input_tokens=500, output_tokens=60
    )


def _runtime(fake: FakeProvider, **kwargs: object) -> InMemoryMaintenanceRuntime:
    target = str(uuid.uuid4())
    kwargs.setdefault("incident", sample_incident(target=target, details={"task_id": target}))
    kwargs.setdefault("actions", sample_actions(suggested_target=target))
    return InMemoryMaintenanceRuntime(make_test_gateway(providers=[fake]), **kwargs)  # type: ignore[arg-type]


async def test_diagnose_then_whitelist_action_executed() -> None:
    fake = FakeProvider(
        [
            _query("query_logs", {"service": "worker", "contains": "timeout", "minutes": 60}),
            _submit(),
        ]
    )
    runtime = _runtime(
        fake,
        logs_by_service={
            "worker": [LogLine(MOMENT, "worker", "error", "agent stage timeout after 600s")]
        },
        metrics={'up{job="worker"}': [MetricPoint({"job": "worker"}, 1.0)]},
    )
    result = await run_maintenance_agent(runtime)

    # 固定的第一輪查詢：日誌、up 指標、相關任務、部署
    sources = [q[0] for q in runtime.queries]
    assert sources[:4] == ["logs", "metrics", "tasks", "deployments"]
    # 模型自己補查一次日誌
    assert ("logs", {"service": "worker", "contains": "timeout", "level": None}) in runtime.queries
    [report] = runtime.reports
    assert report["status"] == "completed"
    assert report["decision"] == "remediate"
    assert report["auto_remediation"] == "executed"
    assert report["diagnosis"]["category"] == "platform"
    assert report["diagnosis"]["confidence"] == 0.8
    assert report["recommended_actions"][0]["action_code"] == "rerun_task"
    # 只執行一個白名單動作，target 用這筆異常建議的
    [(code, target, _reason)] = runtime.executed
    assert code == "rerun_task" and target == runtime.incident.target
    assert result.data["executed_action"]["status"] == "succeeded"
    assert result.data["decision"] == "remediate"
    assert "平台" in result.summary and "80%" in result.summary

    # 第二次請求帶回查詢結果，工具只有四個唯讀查詢＋submit_diagnosis
    first, second = fake.requests
    assert [t.name for t in first.tools] == [
        "query_logs",
        "query_metrics",
        "query_task_records",
        "query_deployments",
        SUBMIT_DIAGNOSIS_TOOL_NAME,
    ]
    assert first.metadata.agent_code == "A12"
    assert first.tool_choice is not None and first.tool_choice.type == "any"
    last = second.messages[-1].content
    assert isinstance(last, list) and isinstance(last[0], ToolResultBlock)
    assert "agent stage timeout" in str(last[0].content)
    assert not last[0].is_error


async def test_needs_data_reports_without_any_action() -> None:
    fake = FakeProvider(
        [
            _submit(
                decision="needs_data",
                needs_data_reason="懷疑某筆業務資料欄位格式錯誤，要看實際資料才能確認",
                recommended_actions=[
                    {
                        "action_code": None,
                        "reason": "請資料負責人確認",
                        "manual_steps": ["檢查資料"],
                    }
                ],
            )
        ]
    )
    runtime = _runtime(fake)
    result = await run_maintenance_agent(runtime)
    assert runtime.executed == []
    [report] = runtime.reports
    assert report["decision"] == "needs_data"
    assert report["needs_data_reason"].startswith("懷疑")
    assert report["auto_remediation"] == "not_applicable"
    assert result.data["executed_action"] is None


async def test_auto_remediation_paused_only_diagnoses() -> None:
    runtime = _runtime(FakeProvider([_submit()]), auto_enabled=False)
    await run_maintenance_agent(runtime)
    assert runtime.executed == []
    assert runtime.reports[0]["auto_remediation"] == "paused"
    prompt = runtime.calls and str(runtime.calls[0])
    assert prompt


async def test_unknown_action_code_is_sent_back_to_model() -> None:
    bad = sample_diagnosis(
        recommended_actions=[{"action_code": "restart_database", "reason": "重開資料庫"}]
    )
    fake = FakeProvider(
        [
            FakeStep.reply("", tool_calls=[("toolu_bad", SUBMIT_DIAGNOSIS_TOOL_NAME, bad)]),
            _submit(),
        ]
    )
    runtime = _runtime(fake)
    await run_maintenance_agent(runtime)
    feedback = fake.requests[1].messages[-1].content
    assert isinstance(feedback, list) and isinstance(feedback[0], ToolResultBlock)
    assert feedback[0].is_error and "不在白名單" in str(feedback[0].content)
    assert [code for code, _t, _r in runtime.executed] == ["rerun_task"]


async def test_action_outcome_is_returned() -> None:
    runtime = _runtime(FakeProvider([_submit()]))
    runtime.action_outcomes["rerun_task"] = ActionOutcome(
        uuid.uuid4(), "rerun_task", "x", "verification_failed", "驗證沒通過", "waiting_human"
    )
    result = await run_maintenance_agent(runtime)
    assert result.data["executed_action"]["status"] == "verification_failed"
    assert result.data["executed_action"]["incident_status"] == "waiting_human"


async def test_budget_exhausted_stops_the_agent() -> None:
    fake = FakeProvider([_query("query_logs", {"service": "worker"}), _submit()])
    runtime = _runtime(fake, budget_tokens=400)
    with pytest.raises(BudgetExceededError):
        await run_maintenance_agent(runtime)
    assert runtime.reports == []
    assert runtime.executed == []


async def test_unavailable_sources_do_not_block_diagnosis() -> None:
    fake = FakeProvider([_query("query_metrics", {"promql": "up"}), _submit()])
    runtime = _runtime(fake, unavailable={"logs", "metrics"})
    await run_maintenance_agent(runtime)
    assert runtime.reports and runtime.executed
    prompt = fake.requests[0].messages[0].content
    assert isinstance(prompt, str) and "查詢失敗" in prompt
    tool_result = fake.requests[1].messages[-1].content
    assert isinstance(tool_result, list) and tool_result[0].is_error  # type: ignore[union-attr]


async def test_invalid_tool_input_is_reported_to_model() -> None:
    fake = FakeProvider(
        [
            _query("query_logs", {"service": "../etc/passwd", "minutes": 9999}),
            _query("query_task_records", {}, call_id="toolu_q2"),
            _submit(),
        ]
    )
    runtime = _runtime(fake)
    await run_maintenance_agent(runtime)
    for request in fake.requests[1:]:
        result = request.messages[-1].content
        assert isinstance(result, list) and result[0].is_error  # type: ignore[union-attr]
    # 模型給的不合法輸入沒有送到資料來源
    assert all(q[1].get("service") != "../etc/passwd" for q in runtime.queries)


async def test_final_round_forces_submit() -> None:
    script = [_query("query_logs", {"service": "worker"}, call_id=f"q{i}") for i in range(10)]
    fake = FakeProvider([*script[: MAX_ROUNDS - 1], _submit()])
    runtime = _runtime(fake)
    await run_maintenance_agent(runtime)
    final = fake.requests[MAX_ROUNDS - 1]
    assert [t.name for t in final.tools] == [SUBMIT_DIAGNOSIS_TOOL_NAME]
    assert final.tool_choice is not None and final.tool_choice.name == SUBMIT_DIAGNOSIS_TOOL_NAME


# ---- 工具邊界（ADR-0004、0005）----


def test_maintenance_tools_have_no_database_tool() -> None:
    tools = agent_tools("A12")
    assert tools == MAINTENANCE_TOOLS == MAINTENANCE_AGENT.tools == AGENT_TOOLS["A12"]
    specs = [TOOLS[name] for name in tools]
    # 沒有任何資料庫查詢類工具：分類只會是日誌、指標、任務中繼資料、部署、白名單動作
    assert {s.category for s in specs} == {
        "logs",
        "metrics",
        "task_records",
        "deployments",
        "remediation",
    }
    assert not any("database" in s.category for s in specs)
    forbidden = ("sql", "database", "db_", "query_data", "production", "records_of")
    assert not any(word in s.name for s in specs for word in forbidden)
    # 交給模型自由呼叫的只有四個唯讀查詢
    callable_tools = {s.name for s in specs if s.model_callable}
    assert callable_tools == {t.name for t in READ_ONLY_TOOL_DEFINITIONS}
    assert all(TOOLS[name].read_only for name in callable_tools)
    # 白名單動作的執行器不交給模型
    assert not TOOLS["execute_remediation"].model_callable


def test_tool_categories_are_closed_set() -> None:
    assert "database" not in {s.category for s in TOOLS.values()}
