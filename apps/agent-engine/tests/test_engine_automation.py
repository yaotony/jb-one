"""A08 自動化流程子圖（P6-g2 #72）：假 Provider 腳本、驗證規則、編譯結果與工具邊界。"""

from __future__ import annotations

import copy
import uuid
from typing import Any

import pytest

from jb_one_agents.agents import AgentError
from jb_one_agents.agents.base import KnowledgePassage, KnowledgeSearchError
from jb_one_agents.agents.registry import AGENT_DEFINITIONS
from jb_one_agents.agents.workflow.automation import (
    AGENT_NODE_TYPES,
    COMPILED_NODE_TYPES,
    CONNECTION_PLACEHOLDER_RE,
    SUBMIT_AUTOMATION_TOOL_NAME,
    AutomationFragment,
    compile_flow,
    flow_issues,
    run_automation_agent,
    sample_automation_fragment,
)
from jb_one_agents.agents.workflow.automation import catalog as c
from jb_one_agents.agents.workflow.automation.examples import overdue_flow
from jb_one_agents.agents.workflow.automation.validate import cron_problem
from jb_one_agents.orchestrator import (
    AUTOMATION_STAGE_KEY,
    STAGES,
    check_transition,
    stage_skipped,
)
from jb_one_agents.testing import (
    InMemoryAutomationRuntime,
    sample_automation_inputs,
    sample_automation_step,
)
from jb_one_agents.tools import AGENT_TOOLS, AUTOMATION_TOOLS, TOOLS
from jb_one_llm import ToolResultBlock
from jb_one_llm.testing import FakeProvider, make_test_gateway


def _runtime(fake: FakeProvider, **kwargs: Any) -> InMemoryAutomationRuntime:
    return InMemoryAutomationRuntime(
        make_test_gateway(providers=[fake]), stage="automation", **kwargs
    )


def _issues(fragment: dict[str, Any], **inputs: Any) -> list[tuple[str, str]]:
    model = AutomationFragment.model_validate(fragment)
    found = flow_issues(
        model.model_dump(mode="json", exclude_none=True), sample_automation_inputs(**inputs)
    )
    return [(i.path, i.code) for i in found]


def _one(flow: dict[str, Any]) -> dict[str, Any]:
    return {"summary": "測試", "flows": [flow]}


def _results(fake: FakeProvider, index: int) -> list[ToolResultBlock]:
    content = fake.requests[index].messages[-1].content
    assert isinstance(content, list)
    return [b for b in content if isinstance(b, ToolResultBlock)]


# ---- 階段位置與工具邊界 ----


def test_stage_runs_after_app_release_before_code_and_testing() -> None:
    keys = [s.key for s in STAGES]
    assert AUTOMATION_STAGE_KEY == "automation"
    assert keys.index("automation") == keys.index("app_release") + 1
    assert keys.index("automation") < keys.index("architecture") < keys.index("testing")
    stage = next(s for s in STAGES if s.key == "automation")
    assert (stage.agent_code, stage.name, stage.kind) == ("A08", "自動化流程", "agent")
    # 自己判斷不需要時 running → skipped
    check_transition("running", "skipped")
    assert stage_skipped({"stage_status": "skipped"}) and not stage_skipped({"summary": "x"})


def test_a08_has_two_subgraphs_and_only_knowledge_search_as_internal_tool() -> None:
    automation = AGENT_DEFINITIONS["automation"]
    assert automation.code == AGENT_DEFINITIONS["workflow"].code == "A08"
    assert automation.automation_stage and automation.uses_model
    assert automation.model_tools == (SUBMIT_AUTOMATION_TOOL_NAME,)
    assert automation.tools == AUTOMATION_TOOLS == ("knowledge_search",)
    assert set(AGENT_TOOLS["A08"]) == {"read_dsl_schema", "knowledge_search"}
    # 沒有任何能碰 n8n、外部連線、資料庫或網路的工具
    assert all(TOOLS[t].category in {"knowledge", "dsl_schema"} for t in AGENT_TOOLS["A08"])


# ---- 樣本與編譯 ----


def test_sample_passes_schema_and_compiles_to_whitelisted_nodes() -> None:
    fragment = sample_automation_fragment(remind_again_days=3)
    assert _issues(fragment) == []
    model = AutomationFragment.model_validate(fragment)
    for spec in model.model_dump(mode="json", exclude_none=True)["flows"]:
        definition = compile_flow(spec, app_code="demo_app")
        types = [n["type"] for n in definition["nodes"]]
        assert set(types) <= COMPILED_NODE_TYPES
        assert "n8n-nodes-base.code" not in types and "n8n-nodes-base.httpRequest" not in types
        assert types.count(c.EVENT_TRIGGER_NODE) == 1 and types[-1] == c.REPORT_RUN_NODE
        # 同樣的規格編出同樣的定義（判斷「沒有變更」靠它）
        assert compile_flow(spec, app_code="demo_app") == definition
        names = {n["name"] for n in definition["nodes"]}
        for source, outputs in definition["connections"].items():
            assert source in names
            assert all(link["node"] in names for branch in outputs["main"] for link in branch)


def test_compile_fills_platform_parameters_and_connection_placeholders() -> None:
    flow = sample_automation_fragment()["flows"][3]  # 每月報表
    definition = compile_flow(flow, app_code="demo_app")
    by_name = {n["name"]: n for n in definition["nodes"]}
    # 排程不是應用事件：沒有篩選節點
    assert c.FILTER_NAME not in by_name
    recipients = by_name["找出主管"]["parameters"]
    assert recipients["rules"] == {
        "rule": [
            {
                "type": "app_role",
                "applicationCode": "demo_app",
                "appEnvironment": "production",
                "roleCode": "manager",
            }
        ]
    }
    assert recipients["internalSecret"] == c.INTERNAL_SECRET_PLACEHOLDER
    export = by_name["匯出部門統計"]["parameters"]
    assert export["operation"] == "reportExport" and export["range"] == "last_month"
    assert export["userId"] == "={{ $json.recipient.user_id }}"
    email = by_name["寄報表"]["parameters"]
    assert email["connectionId"] == "__JB_ONE_CONNECTION_MAIL__"
    assert email["attachments"] == "={{ $json.attachments }}"
    assert CONNECTION_PLACEHOLDER_RE.fullmatch(email["connectionId"])
    report = by_name[c.REPORT_NAME]["parameters"]
    assert (
        report["flowId"] == c.FLOW_ID_PLACEHOLDER
        and report["secret"] == c.WEBHOOK_SECRET_PLACEHOLDER
    )


def test_app_event_flows_filter_entity_and_environment() -> None:
    definition = compile_flow(overdue_flow(remind_again_days=3), app_code="demo_app")
    by_name = {n["name"]: n for n in definition["nodes"]}
    conditions = by_name[c.FILTER_NAME]["parameters"]["conditions"]["conditions"]
    assert [(x["leftValue"], x["rightValue"]) for x in conditions] == [
        ("={{ $json.data.entity.code }}", "work_request"),
        ("={{ $json.data.environment }}", "production"),
    ]
    # 觸發 → 篩選 → 兩條分支（立即提醒、等待 3 天再提醒），兩個葉節點都接回報
    roots = [link["node"] for link in definition["connections"][c.FILTER_NAME]["main"][0]]
    assert roots == ["找出目前簽核人", "等待 3 天"]
    assert by_name["等待 3 天"]["parameters"] == {
        "resume": "timeInterval",
        "amount": 3,
        "unit": "days",
    }
    reporters = [
        source
        for source, outputs in definition["connections"].items()
        if any(link["node"] == c.REPORT_NAME for link in outputs["main"][0])
    ]
    assert sorted(reporters) == ["再提醒一次", "寄逾期提醒"]


# ---- 驗證規則 ----


def test_node_outside_the_agent_whitelist_is_rejected() -> None:
    flow = overdue_flow()
    flow["nodes"].insert(
        1,
        {
            "name": "自己寫程式",
            "type": "n8n-nodes-base.code",
            "parameters": {"jsCode": "return []"},
        },
    )
    assert ("$.flows[0].nodes[1].type", "automation.node_not_allowed") in _issues(_one(flow))
    for platform_only in (
        "n8n-nodes-base.webhook",
        "n8n-nodes-base.httpRequest",
        "n8n-nodes-base.set",
    ):
        flow = overdue_flow()
        flow["nodes"][1]["type"] = platform_only
        assert ("$.flows[0].nodes[1].type", "automation.node_not_allowed") in _issues(_one(flow))
    flow = overdue_flow()
    flow["nodes"].append({"name": "觸發", "type": c.EVENT_TRIGGER_NODE})
    assert ("$.flows[0].nodes[2].type", "automation.platform_node") in _issues(_one(flow))
    assert set(AGENT_NODE_TYPES) < COMPILED_NODE_TYPES


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (
            lambda f: f["trigger"].update(event_type="approval.exploded"),
            ("$.flows[0].trigger.event_type", "automation.unknown_event"),
        ),
        (lambda f: f["trigger"].pop("entity"), ("$.flows[0].trigger.entity", "automation.entity")),
        (
            lambda f: f["trigger"].update(entity="ghost"),
            ("$.flows[0].trigger.entity", "automation.entity"),
        ),
        (
            lambda f: f["trigger"].update(cron="0 8 * * 1"),
            ("$.flows[0].trigger.cron", "automation.cron"),
        ),
        (
            lambda f: f["nodes"][0]["parameters"].update(rules=[{"type": "users", "role": None}]),
            ("$.flows[0].nodes[0].parameters.rules[0].type", "automation.recipients"),
        ),
        (
            lambda f: f["nodes"][0]["parameters"].update(
                rules=[{"type": "app_role", "role": "ceo"}]
            ),
            ("$.flows[0].nodes[0].parameters.rules[0].role", "automation.recipients"),
        ),
        (
            lambda f: f["nodes"][0]["parameters"].update(
                rules=[{"type": "role", "role": "manager"}]
            ),
            ("$.flows[0].nodes[0].parameters.rules[0].role", "automation.recipients"),
        ),
        (lambda f: f["nodes"].pop(0), ("$.flows[0].nodes[0]", "automation.graph")),
        (
            lambda f: f["nodes"][1]["parameters"].update(connection="teams"),
            ("$.flows[0].nodes[1].parameters.connection", "automation.connection"),
        ),
        (
            lambda f: f["connections"].append(
                {"key": "spare", "type": "http", "purpose": "沒用到"}
            ),
            ("$.flows[0].connections[1]", "automation.connection"),
        ),
        (
            lambda f: f["nodes"][1].update(name=c.REPORT_NAME),
            ("$.flows[0].nodes[1].name", "automation.graph"),
        ),
        (
            lambda f: f["nodes"][1].update(after="不存在"),
            ("$.flows[0].nodes[1].after", "automation.graph"),
        ),
        (
            lambda f: f["nodes"].__setitem__(slice(None), [f["nodes"][0]]),
            ("$.flows[0].nodes", "automation.graph"),
        ),
    ],
)
def test_flow_issues_catch_invalid_references(mutate: Any, expected: tuple[str, str]) -> None:
    flow = overdue_flow()
    mutate(flow)
    assert expected in _issues(_one(flow))


def test_schedule_and_report_and_condition_checks() -> None:
    fragment = sample_automation_fragment()
    report = fragment["flows"][3]
    report["trigger"]["cron"] = "0 25 * * *"
    report["nodes"][1]["parameters"]["report"] = "no_such_report"
    report["nodes"][0]["parameters"]["rules"] = [{"type": "current_approver"}]
    found = _issues(_one(report))
    assert ("$.flows[0].trigger.cron", "automation.cron") in found
    assert ("$.flows[0].nodes[1].parameters.report", "automation.report") in found
    assert ("$.flows[0].nodes[0].parameters.rules[0].type", "automation.recipients") in found

    flow = overdue_flow()
    flow["nodes"].insert(
        0,
        {
            "name": "只看待主管核准",
            "type": c.IF_NODE,
            "parameters": {"field": "to_state", "value": "nope"},
        },
    )
    flow["nodes"][1]["branch"] = "true"
    found = _issues(_one(flow))
    assert ("$.flows[0].nodes[0].parameters.value", "automation.condition") in found
    flow["nodes"][0]["parameters"]["value"] = "pending_manager"
    assert _issues(_one(flow)) == []
    flow["nodes"][1].pop("branch")
    assert ("$.flows[0].nodes[1].branch", "automation.graph") in _issues(_one(flow))


def test_cron_problem() -> None:
    assert cron_problem("0 8 1 * *") is None and cron_problem("*/15 9-18 * * 1-5") is None
    assert cron_problem("@daily") and cron_problem("0 8 * *") and cron_problem("60 * * * *")


def test_duplicate_keys_and_names() -> None:
    fragment = {"summary": "x", "flows": [overdue_flow(), overdue_flow()]}
    found = _issues(fragment)
    assert ("$.flows[1].key", "automation.duplicate") in found
    assert ("$.flows[1].name", "automation.duplicate") in found


# ---- 假 Provider 腳本 ----


async def test_generates_drafts_and_explains_manual_inputs() -> None:
    fake = FakeProvider([sample_automation_step()])
    passage = KnowledgePassage(
        uuid.uuid4(), uuid.uuid4(), "簽核作業規定", 0, "逾期 24 小時提醒核准人", 0.82
    )
    runtime = _runtime(fake, knowledge=[passage])
    result = await run_automation_agent(runtime)

    assert result.waiting_user is False and "stage_status" not in result.data
    flows = result.data["flows"]
    assert [f["change"] for f in flows] == ["created"] * 4
    assert {f["status"] for f in flows} == {"draft"} and all(f["version"] == 1 for f in flows)
    assert flows[1]["trigger_label"] == "簽核逾期（work_request）"
    assert flows[3]["cron"] == "0 8 1 * *"
    assert result.data["attempts"] == 1 and result.data["mode"] == "new"
    assert result.data["knowledge"] == [
        {"document_id": str(passage.document_id), "title": "簽核作業規定"}
    ]
    artifact = result.data["artifact"]
    assert artifact["kind"] == "automation_flows" and artifact["counts"]["flows"] == 4
    assert any("SMTP 寄信連線" in m["item"] for m in result.data["manual_inputs"])
    # 寫進 runtime 的是編好的 n8n 定義（草稿 v1）
    stored = runtime.flows["approval_overdue_reminder"]
    assert stored.status == "draft" and len(stored.versions) == 1
    assert stored.versions[0]["definition"]["nodes"][0]["type"] == c.EVENT_TRIGGER_NODE
    # 對話說明產出與需人工提供
    [message] = runtime.posted
    assert (
        "已產生 4 條自動化流程草稿" in message and "需人工提供" in message and "確認啟用" in message
    )
    # 執行日誌：檢索到的文件與寫入的流程
    tools = {entry.get("tool"): entry for entry in runtime.logs if entry["type"] == "tool"}
    assert tools["knowledge_search"]["hits"][0]["title"] == "簽核作業規定"
    assert [f["change"] for f in tools["save_automation_drafts"]["flows"]] == ["created"] * 4
    # 強制用提交工具；prompt 帶檢索結果、DSL 的代碼與事件型別
    request = fake.requests[0]
    assert [t.name for t in request.tools] == [SUBMIT_AUTOMATION_TOOL_NAME]
    assert request.tool_choice is not None and request.tool_choice.type == "any"
    assert request.metadata.agent_code == "A08"
    prompt = request.messages[0].content
    assert isinstance(prompt, str)
    assert (
        "簽核作業規定" in prompt
        and "requests_by_department" in prompt
        and "approval.overdue" in prompt
    )


async def test_node_outside_whitelist_is_sent_back_and_resubmitted() -> None:
    bad = sample_automation_fragment()
    bad["flows"][1]["nodes"][1] = {
        "name": "寄逾期提醒",
        "type": "n8n-nodes-base.code",
        "parameters": {"jsCode": "await fetch('https://example.com')"},
    }
    fake = FakeProvider(
        [sample_automation_step(bad, call_id="toolu_bad"), sample_automation_step()]
    )
    runtime = _runtime(fake)
    result = await run_automation_agent(runtime)

    assert result.data["attempts"] == 2 and len(result.data["flows"]) == 4
    [feedback] = _results(fake, 1)
    assert feedback.tool_use_id == "toolu_bad" and feedback.is_error is True
    assert "不在 Agent 可用的白名單" in str(feedback.content)
    assert "$.flows[1].nodes[1].type" in str(feedback.content)
    warning = next(e for e in runtime.logs if e["type"] == "warning")
    assert warning["reason"] == "invalid_output" and warning["attempt"] == 1
    # 不合格的那一版沒有寫進去
    assert all(
        n["type"] != "n8n-nodes-base.code"
        for f in runtime.flows.values()
        for n in f.versions[-1]["definition"]["nodes"]
    )


async def test_gives_up_after_max_retries_plus_one() -> None:
    bad = sample_automation_fragment()
    bad["flows"][0]["trigger"]["event_type"] = "approval.exploded"
    fake = FakeProvider([sample_automation_step(bad, call_id=f"toolu_{i}") for i in range(3)])
    runtime = _runtime(fake, retries=1)
    with pytest.raises(AgentError) as error:
        await run_automation_agent(runtime)
    assert error.value.code == "AI_AUTOMATION_INVALID"
    assert "連續 2 次" in error.value.message and "trigger.event_type" in error.value.message
    assert runtime.flows == {} and runtime.posted == []


async def test_revision_creates_new_version_and_explains_the_difference() -> None:
    first = _runtime(FakeProvider([sample_automation_step()]))
    await run_automation_agent(first)

    # 修改指令：逾期三天再提醒一次 → 同一個 key 產新版本，其他流程沒變
    revised = sample_automation_fragment(remind_again_days=3)
    runtime = _runtime(
        FakeProvider([sample_automation_step(revised)]),
        flows=first.flows,
        automation_inputs=sample_automation_inputs(latest_request="逾期三天再提醒一次"),
    )
    result = await run_automation_agent(runtime)

    changes = {f["key"]: (f["change"], f["version"]) for f in result.data["flows"]}
    assert changes["approval_overdue_reminder"] == ("updated", 2)
    assert {v for k, v in changes.items() if k != "approval_overdue_reminder"} == {("unchanged", 1)}
    assert result.data["mode"] == "revision"
    assert len(runtime.flows["approval_overdue_reminder"].versions) == 2
    [message] = runtime.posted
    assert "更新「簽核逾期提醒」v1 → v2" in message
    assert "新增節點「等待 3 天」、「再找一次目前簽核人」、「再提醒一次」" in message
    assert "「送簽通知主管」沒有變更" in message
    # 沒變更的流程不再列需人工提供
    assert "「送簽通知主管」：SMTP" not in message


async def test_revision_prompt_contains_previous_specs_and_request() -> None:
    first = _runtime(FakeProvider([sample_automation_step()]))
    await run_automation_agent(first)
    fake = FakeProvider([sample_automation_step()])
    runtime = _runtime(
        fake,
        flows=first.flows,
        automation_inputs=sample_automation_inputs(latest_request="逾期三天再提醒一次"),
    )
    await run_automation_agent(runtime)
    prompt = fake.requests[0].messages[0].content
    assert isinstance(prompt, str)
    assert "Agent 先前產生的流程" in prompt and "approval_overdue_reminder" in prompt
    assert "逾期三天再提醒一次" in prompt


async def test_requirements_without_automation_signal_skip_without_calling_the_model() -> None:
    fake = FakeProvider([])
    runtime = _runtime(fake, automation_inputs=sample_automation_inputs(with_signal=False))
    result = await run_automation_agent(runtime)
    assert result.data["stage_status"] == "skipped" and result.data["skip_reason"] == "no_signal"
    assert "不需要自動化流程" in result.summary
    assert fake.requests == [] and runtime.flows == {} and runtime.posted == []
    assert stage_skipped(result.data)


async def test_model_returning_no_flows_skips_the_stage() -> None:
    fake = FakeProvider(
        [sample_automation_step({"summary": "只有資料維護，沒有通知需求", "flows": []})]
    )
    runtime = _runtime(fake)
    result = await run_automation_agent(runtime)
    assert result.data["stage_status"] == "skipped" and result.data["skip_reason"] == "no_flows"
    assert "沒有通知需求" in result.summary
    assert runtime.flows == {} and runtime.posted == []


async def test_knowledge_search_failure_only_warns() -> None:
    fake = FakeProvider([sample_automation_step()])
    runtime = _runtime(
        fake, knowledge_error=KnowledgeSearchError("KNOWLEDGE_SEARCH_FAILED", "失敗")
    )
    result = await run_automation_agent(runtime)
    assert len(result.data["flows"]) == 4 and result.data["knowledge"] == []
    assert any(
        e["type"] == "warning" and e.get("reason") == "knowledge_search_failed"
        for e in runtime.logs
    )


async def test_save_error_fails_the_stage() -> None:
    runtime = _runtime(
        FakeProvider([sample_automation_step()]),
        save_error=AgentError("AI_AUTOMATION_INVALID", "定義沒有通過平台驗證"),
    )
    with pytest.raises(AgentError, match="定義沒有通過平台驗證"):
        await run_automation_agent(runtime)


def test_sample_fragment_is_fresh_each_time() -> None:
    first = sample_automation_fragment()
    second = sample_automation_fragment()
    assert first == second and first is not second
    copy.deepcopy(first)["flows"].clear()
    assert sample_automation_fragment()["flows"]
