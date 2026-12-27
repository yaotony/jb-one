"""自動化流程階段（P6-g2 #72）：生成任務裡 A08 產生 n8n 流程草稿、修改指令產新版本、沒有需求時略過。

連真的 PostgreSQL／Redis；模型用 FakeProvider；runtime 內部介面是假的（`runtime_ok()`）；
沿用 `test_generation_flow` 的測試世界（owner、member、專案與應用）。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.models import AgentExecution, AuditLog, AutomationFlow, AutomationFlowVersion
from jb_one_agents.agents.workflow.automation import sample_automation_fragment
from jb_one_agents.testing import sample_automation_step
from jb_one_llm.testing import FakeProvider
from tests.task_helpers import (
    confirm_and_continue,
    contract_step,
    generation_steps,
    submit_step,
    summary_step,
)
from tests.test_generation_flow import World, _child, _scalars, _stages, world

pytestmark = pytest.mark.integration

__all__ = ["world"]

RULES = (
    "# 業務規則\n\n- 需求單送出後 Email 通知主管簽核\n- 簽核逾期要提醒核准人\n"
    "- 每月 1 日寄送各部門需求統計報表給主管"
)
REVISED_RULES = RULES + "\n- 逾期三天後再提醒一次"


async def _flows(world: World) -> list[AutomationFlow]:
    return await _scalars(
        world.database_url,
        select(AutomationFlow)
        .where(AutomationFlow.project_id == uuid.UUID(world.project_id))
        .order_by(AutomationFlow.created_at),
    )


async def _versions(world: World, flow_id: uuid.UUID) -> list[AutomationFlowVersion]:
    return await _scalars(
        world.database_url,
        select(AutomationFlowVersion)
        .where(AutomationFlowVersion.flow_id == flow_id)
        .order_by(AutomationFlowVersion.version),
    )


async def test_automation_stage_writes_drafts_then_revision_creates_new_version(
    world: World,
) -> None:
    fake = FakeProvider(
        [
            submit_step(business_rules=RULES),
            summary_step(),
            *generation_steps(world.app_code),
            sample_automation_step(),
            contract_step(),
        ]
    )
    with world.worker(fake):
        first = await world.generate()
        await confirm_and_continue(world.owner, first["task_id"])
        task = await world.task(first["task_id"])

    assert task["status"] == "succeeded", task["error"]
    stages = _stages(task)
    assert stages["app_release"] == stages["automation"] == stages["architecture"] == "succeeded"
    automation = _child(task, "automation")
    assert automation["agent_code"] == "A08" and automation["name"] == "自動化流程"
    result = automation["result"]
    assert [f["change"] for f in result["flows"]] == ["created"] * 4
    assert result["artifact"]["kind"] == "automation_flows"
    # 流程清單留在子任務，不合併進父任務
    assert "flows" not in task["result"] and "manual_inputs" not in task["result"]

    # 寫進 automation_flows：草稿、AI 來源、記錄來源任務；沒有推送到 n8n
    flows = await _flows(world)
    assert len(flows) == 4
    for flow in flows:
        assert (flow.status, flow.source, flow.current_version) == ("draft", "agent", 1)
        assert flow.source_task_id == uuid.UUID(first["task_id"])
        assert flow.n8n_workflow_id is None and flow.active_version is None
        assert flow.agent_key and flow.agent_spec and flow.agent_spec["key"] == flow.agent_key
    overdue = next(f for f in flows if f.agent_key == "approval_overdue_reminder")
    assert overdue.trigger_event_type == "approval.overdue" and overdue.cron is None
    report = next(f for f in flows if f.agent_key == "monthly_department_report")
    assert (report.trigger_event_type, report.cron) == ("schedule.tick", "0 8 1 * *")
    [v1] = await _versions(world, overdue.id)
    types = {node["type"] for node in v1.definition["nodes"]}
    assert "n8n-nodes-base.code" not in types and "n8n-nodes-jb-one.jbOneEventTrigger" in types
    # 平台稽核：系統建立（不是使用者）
    audits = await _scalars(
        world.database_url,
        select(AuditLog).where(
            AuditLog.action == "automation.flow.create", AuditLog.resource_id == str(overdue.id)
        ),
    )
    assert len(audits) == 1 and audits[0].user_id is None
    assert audits[0].details["source"] == "agent"

    # 對話：A08 說明產出與需人工提供
    a08 = [m for m in await world.messages(first["conversation_id"]) if m["agent_code"] == "A08"]
    assert a08 and "已產生 4 條自動化流程草稿" in a08[-1]["content"]
    assert "需人工提供" in a08[-1]["content"]
    # 產出卡與執行日誌（檢索的文件、寫入的流程）
    events = await world.events(first["task_id"])
    kinds = [p["artifact"]["kind"] for k, p in events if k == "artifact.created"]
    assert kinds[-1] == "automation_flows"
    [execution] = await _scalars(
        world.database_url,
        select(AgentExecution).where(AgentExecution.task_id == uuid.UUID(automation["id"])),
    )
    tools = [e.get("tool") for e in execution.log if e.get("type") == "tool"]
    assert "knowledge_search" not in tools or tools.index("knowledge_search") < tools.index(
        "save_automation_drafts"
    )
    saved = next(e for e in execution.log if e.get("tool") == "save_automation_drafts")
    assert [f["change"] for f in saved["flows"]] == ["created"] * 4

    # ---- 修改指令：「逾期三天後再提醒一次」→ 同一條流程產新版本，其他不動 ----
    fake.script.extend(
        [
            submit_step(business_rules=REVISED_RULES),
            summary_step(),
            *generation_steps(world.app_code),
            sample_automation_step(sample_automation_fragment(remind_again_days=3)),
            contract_step(change_summary="只調整自動化流程"),
        ]
    )
    with world.worker(fake):
        second = await world.generate(
            conversation_id=first["conversation_id"], request="逾期三天後再提醒一次"
        )
        await confirm_and_continue(world.owner, second["task_id"])
        revised = await world.task(second["task_id"])

    assert revised["status"] == "succeeded", revised["error"]
    changes = {
        f["key"]: (f["change"], f["version"])
        for f in _child(revised, "automation")["result"]["flows"]
    }
    assert changes["approval_overdue_reminder"] == ("updated", 2)
    assert {v for k, v in changes.items() if k != "approval_overdue_reminder"} == {("unchanged", 1)}
    flows = await _flows(world)
    assert len(flows) == 4  # 沒有多建流程
    overdue = next(f for f in flows if f.agent_key == "approval_overdue_reminder")
    assert overdue.current_version == 2 and overdue.status == "draft"
    assert overdue.source_task_id == uuid.UUID(second["task_id"])
    old, new = await _versions(world, overdue.id)
    assert old.definition != new.definition
    assert "等待 3 天" in {n["name"] for n in new.definition["nodes"]}
    # 修改時給模型看上一版的規格與這次的指令；對話說明差異
    automation_requests = [
        r.model_dump_json()
        for r in fake.requests
        if "submit_automation_flows" in r.model_dump_json()
    ]
    assert len(automation_requests) == 2
    assert "Agent 先前產生的流程" in automation_requests[1]
    a08 = [m for m in await world.messages(first["conversation_id"]) if m["agent_code"] == "A08"]
    assert "更新「簽核逾期提醒」v1 → v2" in a08[-1]["content"]
    assert "新增節點「等待 3 天」" in a08[-1]["content"]


async def test_requirements_without_automation_skip_the_stage(world: World) -> None:
    fake = world.script(contract_step())
    with world.worker(fake):
        data = await world.generate()
        await confirm_and_continue(world.owner, data["task_id"])
        task = await world.task(data["task_id"])

    assert task["status"] == "succeeded", task["error"]
    automation = _child(task, "automation")
    assert automation["status"] == "skipped"
    assert automation["result"]["stage_status"] == "skipped"
    assert "不需要自動化流程" in automation["result"]["summary"]
    assert "stage_status" not in task["result"]
    assert await _flows(world) == []
    # 沒有呼叫模型：需求分析 2 次＋四個 DSL 階段＋服務合約
    assert not any("submit_automation_flows" in r.model_dump_json() for r in fake.requests)
    # 之後的階段照常執行
    assert _stages(task)["architecture"] == "succeeded"
