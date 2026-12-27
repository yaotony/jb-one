"""Metadata 階段（#86）：四個 DSL Agent（A03 應用架構、A05 資料模型、A04 UI、A08 流程）的共用生成
子圖、片段驗證與組裝、產出卡、唯讀 DSL Schema 工具，與 `app_release` 平台階段。"""

from __future__ import annotations

import copy
import dataclasses
import uuid
from typing import Any

import pytest

from jb_one_agents.agents import (
    AGENT_DEFINITIONS,
    READ_DSL_SCHEMA_TOOL_NAME,
    AgentError,
    GenerationInputs,
    agent_for_stage,
    assemble_dsl,
    run_app_release,
    run_app_skeleton_agent,
    run_data_model_agent,
    run_ui_agent,
    run_workflow_agent,
    stage_issues,
)
from jb_one_agents.agents.generation import (
    DSL_SCHEMA_SECTIONS,
    GENERATION_MAX_TURNS,
    AppReleaseInputs,
    DeployOutcome,
    DryRunOutcome,
    build_artifact,
    read_dsl_schema,
)
from jb_one_agents.agents.generation.core import GENERATION_GRAPH
from jb_one_agents.agents.generation.fragments import example_dsl
from jb_one_agents.testing import (
    SAMPLE_GENERATION_STAGES,
    DemoProvider,
    InMemoryAgentRuntime,
    InMemoryAppReleaseRuntime,
    sample_fragments,
    sample_generation_inputs,
    sample_stored_fragments,
    sample_submit_step,
)
from jb_one_agents.tools import AGENT_TOOLS, GENERATION_TOOLS, READ_DSL_SCHEMA, RELEASE_TOOLS, TOOLS
from jb_one_dsl import mvp_example, validate
from jb_one_llm import GatewayRequest, Message, ToolDefinition, ToolResultBlock
from jb_one_llm.testing import FakeProvider, FakeStep, make_test_gateway

RUNNERS = {
    "app_skeleton": run_app_skeleton_agent,
    "data_model": run_data_model_agent,
    "ui": run_ui_agent,
    "workflow": run_workflow_agent,
}
AGENT_CODES = {"app_skeleton": "A03", "data_model": "A05", "ui": "A04", "workflow": "A08"}
SUBMIT_TOOLS = {
    "app_skeleton": "submit_app_skeleton",
    "data_model": "submit_data_model",
    "ui": "submit_pages",
    "workflow": "submit_approvals",
}


def _runtime(
    fake: FakeProvider, stage: str, *, inputs: GenerationInputs | None = None, **kwargs: Any
) -> InMemoryAgentRuntime:
    return InMemoryAgentRuntime(
        make_test_gateway(providers=[fake]),
        agent_code=AGENT_CODES[stage],
        stage=stage,
        generation_inputs=inputs or sample_generation_inputs(stage),
        **kwargs,
    )


def _results(fake: FakeProvider, index: int) -> list[ToolResultBlock]:
    content = fake.requests[index].messages[-1].content
    assert isinstance(content, list)
    return [b for b in content if isinstance(b, ToolResultBlock)]


def _read_call(section: str, call_id: str = "toolu_read") -> FakeStep:
    return FakeStep.reply(
        "", tool_calls=[(call_id, READ_DSL_SCHEMA_TOOL_NAME, {"section": section})]
    )


def _issue_paths(stage: str, fragment: dict[str, Any], **kwargs: Any) -> list[str]:
    inputs = sample_generation_inputs(stage, **kwargs)
    body = {k: v for k, v in fragment.items() if k != "summary"}
    return [i.path for i in stage_issues(stage, inputs, body)]


# ---- 範例資料 ----


def test_sample_fragments_assemble_into_a_valid_dsl() -> None:
    fragments = sample_fragments()
    assert set(fragments) == set(SAMPLE_GENERATION_STAGES)
    dsl = assemble_dsl(fragments, app_code="demo_app", previous_dsl=None)
    result = validate(dsl)
    assert result.ok, result.issues
    assert dsl["app"]["code"] == "demo_app" and dsl["services"] == []
    # 範例的實質內容沒有被拆壞（P6-g2 #72 起 A04 產生報表，樣本就是完整的 MVP 範例）
    example = example_dsl()
    assert dsl["reports"] == example["reports"] and len(dsl["reports"]) == 3
    assert dsl == example | {"app": dsl["app"]}
    assert dsl["entities"] == example["entities"]
    assert dsl["menu"] == example["menu"]
    assert dsl["approvals"] == example["approvals"]
    # 穩定：每次都是新的、內容相同的 dict
    again = sample_fragments()
    assert again == fragments and again is not fragments
    again["data_model"]["entities"].clear()
    assert sample_fragments()["data_model"]["entities"]
    # skeleton 由範例推導
    skeleton = fragments["app_skeleton"]["skeleton"]
    assert [m["name"] for m in skeleton["modules"]] == ["需求管理", "需求總覽", "報表"]
    assert skeleton["modules"][2]["code"] == "reports"
    report_pages = [p for p in skeleton["pages"] if p["type"] == "report"]
    assert [p["report"] for p in report_pages] == [
        "requests_by_department",
        "monthly_trend",
        "closed_requests",
    ]
    states = skeleton["entities"][0]["approval_states"]
    assert [s["code"] for s in states][:2] == ["draft", "pending_manager"]
    assert {s["role"]: s["scope"] for s in skeleton["row_scopes"]} == {
        "applicant": "own",
        "manager": "department",
        "it_staff": "all",
    }
    # 每一頁都在某個模組裡
    in_modules = {p for m in skeleton["modules"] for p in m["pages"]}
    assert in_modules == {p["code"] for p in skeleton["pages"]}


@pytest.mark.parametrize("stage", SAMPLE_GENERATION_STAGES)
def test_sample_fragment_passes_its_stage_validation(stage: str) -> None:
    assert _issue_paths(stage, sample_fragments()[stage]) == []


def test_assemble_dsl_keeps_services_of_previous_version() -> None:
    service = {"code": "report", "name": "報表", "kind": "api", "endpoints": []}
    previous = {**mvp_example(), "services": [service]}
    dsl = assemble_dsl(sample_fragments(), app_code="it_request_a1b2c3", previous_dsl=previous)
    assert dsl["services"] == [service]
    # 報表（P6-e）也沿用上一版，組好的 DSL 照樣通過驗證
    assert dsl["reports"] == mvp_example()["reports"]
    assert validate(dsl).ok
    assert dsl["app"]["code"] == "it_request_a1b2c3"
    # 模型即使多寫了 app.code，一律以 applications.code 為準
    fragments = sample_fragments()
    fragments["app_skeleton"]["app"]["code"] = "model_made_up"
    assert assemble_dsl(fragments, app_code="real", previous_dsl=None)["app"]["code"] == "real"
    # 欄位順序同 ApplicationDsl
    assert list(dsl) == [
        "dsl_version",
        "app",
        "roles",
        "entities",
        "pages",
        "menu",
        "permissions",
        "approvals",
        "dashboards",
        "reports",
        "services",
    ]


def test_ui_stage_reports_come_from_fragment_or_previous_version() -> None:
    """P6-g2 #72：報表由 A04 產生；UI 片段沒有 `reports` 鍵（#72 之前的舊片段）才沿用上一版。"""
    from jb_one_agents.agents.generation.fragments import provisional_dsl, stage_reports
    from jb_one_agents.agents.generation.schema_tool import read_dsl_schema

    previous = mvp_example()
    inputs = dataclasses.replace(sample_generation_inputs("ui"), previous_dsl=previous)
    # 舊片段（沒有 reports 鍵）：沿用上一版，報表頁的引用不會被當成錯誤
    legacy = {"pages": previous["pages"], "dashboards": previous["dashboards"]}
    dsl = provisional_dsl("ui", inputs, legacy)
    assert dsl["reports"] == previous["reports"]
    assert [i for i in validate(dsl).issues if i.path.startswith(("$.pages", "$.dashboards"))] == []
    # 新片段：用片段自己的 reports（給空陣列就沒有報表）
    assert stage_reports({"ui": {**legacy, "reports": []}}, previous) == []
    own = [{**previous["reports"][0], "name": "新名稱"}]
    assert stage_reports({"ui": {**legacy, "reports": own}}, previous) == own
    # 報表頁引用不存在的報表：錯誤落在 A04 的段落（$.pages／$.reports），模型會被要求重交
    issues = stage_issues("ui", inputs, {**legacy, "reports": []})
    assert any(i.path.startswith("$.pages") for i in issues)
    # Schema 查詢工具列出報表頁、報表 widget 與 reports 段落
    assert "ReportPage" in read_dsl_schema("pages")
    assert "ReportWidget" in read_dsl_schema("dashboards")
    assert "ReportMeasure" in read_dsl_schema("reports")


def test_skeleton_report_page_needs_a_report_code() -> None:
    fragment = sample_fragments()["app_skeleton"]
    page = next(p for p in fragment["skeleton"]["pages"] if p["type"] == "report")
    page.pop("report")
    issues = stage_issues("app_skeleton", sample_generation_inputs(None), fragment)
    assert [i.code for i in issues if i.path.endswith(".report")] == ["skeleton.required"]


# ---- 四個 Agent 一次通過 ----


@pytest.mark.parametrize("stage", SAMPLE_GENERATION_STAGES)
async def test_each_agent_accepts_the_sample_fragment_in_one_attempt(stage: str) -> None:
    fake = FakeProvider([sample_submit_step(stage)])
    runtime = _runtime(fake, stage)
    result = await RUNNERS[stage](runtime)

    assert result.waiting_user is False
    assert result.data["attempts"] == 1 and result.data["mode"] == "new"
    assert result.data["summary"] == result.summary == sample_fragments()[stage]["summary"]
    # dsl_fragment 不含 summary，其餘與提交內容一致
    expected = {k: v for k, v in sample_fragments()[stage].items() if k != "summary"}
    assert result.data["dsl_fragment"] == expected
    artifact = result.data["artifact"]
    assert (
        artifact["kind"]
        == {
            "app_skeleton": "app_skeleton",
            "data_model": "data_model",
            "ui": "pages",
            "workflow": "approvals",
        }[stage]
    )
    assert artifact["summary"] == result.summary and artifact["link"] is None
    assert artifact["items"]
    # 不寫文件、不發訊息
    assert runtime.documents == [] and runtime.posted == []

    # 強制用工具：提交工具＋唯讀的 read_dsl_schema，tool_choice=any
    request = fake.requests[0]
    assert [t.name for t in request.tools] == [SUBMIT_TOOLS[stage], READ_DSL_SCHEMA_TOOL_NAME]
    assert request.tool_choice is not None and request.tool_choice.type == "any"
    assert request.metadata.agent_code == AGENT_CODES[stage]
    assert request.max_tokens == (32_000 if stage in ("data_model", "ui") else 16_000)
    prompt = request.messages[0].content
    assert isinstance(prompt, str)
    assert "demo_app" in prompt and "IT 工作需求管理系統 PRD" in prompt


async def test_ui_agent_can_reference_state_field_and_status_values() -> None:
    """ui 階段的簽核是 stub（由 skeleton 的 approval_states 組），state 欄位與狀態值可被引用。"""
    fragment = sample_fragments()["ui"]
    pages_text = str(fragment["pages"]) + str(fragment["dashboards"])
    assert "'state'" in pages_text and "'closed'" in pages_text  # 範例本身就用到
    assert _issue_paths("ui", fragment) == []
    # stub 的 zz_ 代碼、approvals 的錯誤不會漏出來
    issues = stage_issues(
        "ui", sample_generation_inputs("ui"), {k: v for k, v in fragment.items() if k != "summary"}
    )
    assert issues == []

    # 狀態值不在 skeleton 規劃的狀態裡 → 退回
    bad = copy.deepcopy(fragment)
    widget = bad["dashboards"][0]["widgets"][2]
    widget["condition"]["and"][0]["value"] = "no_such_state"
    assert any(p.startswith("$.dashboards[0].widgets[2]") for p in _issue_paths("ui", bad))

    # skeleton 沒規劃簽核狀態時，state 欄位不存在 → 引用會被擋
    inputs = sample_generation_inputs("ui")
    for entity in inputs.fragments["app_skeleton"]["skeleton"]["entities"]:
        entity["approval_states"] = []
    body = {k: v for k, v in fragment.items() if k != "summary"}
    paths = [i.path for i in stage_issues("ui", inputs, body)]
    assert any(p.startswith("$.pages[0].columns") for p in paths)
    assert not any(p.startswith("$.approvals") for p in paths)


def test_data_model_detects_missing_skeleton_entity() -> None:
    fragment = sample_fragments()["data_model"]
    fragment["entities"] = []
    fragment["permissions"] = []
    inputs = sample_generation_inputs("data_model")
    issues = stage_issues("data_model", inputs, {"entities": [], "permissions": []})
    codes = {i.code for i in issues}
    assert "skeleton.missing_entity" in codes
    missing = next(i for i in issues if i.code == "skeleton.missing_entity")
    assert missing.path == "$.entities" and "work_request" in missing.message
    # 少一個實體時，只有那個被點名
    second = copy.deepcopy(inputs)
    second.fragments["app_skeleton"]["skeleton"]["entities"].append(
        {"code": "asset", "name": "資產", "purpose": "資產", "approval_states": []}
    )
    full = {k: v for k, v in sample_fragments()["data_model"].items() if k != "summary"}
    found = [i for i in stage_issues("data_model", second, full) if i.code.startswith("skeleton.")]
    assert [i.message for i in found] == ["缺少應用架構（skeleton）規劃的實體 'asset'"]


def test_data_model_stage_validation_hides_stub_errors_but_keeps_own_errors() -> None:
    fragment = sample_fragments()["data_model"]
    fragment["permissions"][0]["role"] = "ghost"
    field = fragment["entities"][0]["fields"][0]
    field.pop("max_length")
    field["type"] = "reference"
    field["entity"] = "no_such_entity"
    paths = _issue_paths("data_model", fragment)
    assert "$.permissions[0].role" in paths
    assert "$.entities[0].fields[0].entity" in paths
    assert all(p.startswith(("$.entities", "$.permissions")) for p in paths)


def test_workflow_detects_missing_skeleton_state_and_approval() -> None:
    fragment = sample_fragments()["workflow"]
    # 少一個 skeleton 規劃的狀態
    short = copy.deepcopy(fragment)
    short["approvals"][0]["states"] = [
        s for s in short["approvals"][0]["states"] if s["code"] != "pending_manager"
    ]
    issues = stage_issues(
        "workflow",
        sample_generation_inputs("workflow"),
        {k: v for k, v in short.items() if k != "summary"},
    )
    assert any(
        i.code == "skeleton.missing_state" and "pending_manager" in i.message for i in issues
    )
    # 整份流程都沒有
    none = stage_issues("workflow", sample_generation_inputs("workflow"), {"approvals": []})
    missing = [i for i in none if i.code == "skeleton.missing_approval"]
    assert [i.path for i in missing] == ["$.approvals"]
    assert any(i.code == "ref.unknown_field" for i in none)  # state 欄位沒了，頁面引用也被點名
    # 其餘整份 validate 的錯誤也回給 A08
    broken = copy.deepcopy(fragment)
    broken["approvals"][0]["transitions"][0]["roles"] = ["ghost"]
    assert "$.approvals[0].transitions[0].roles[0]" in _issue_paths("workflow", broken)


def test_skeleton_validation_reports_json_paths() -> None:
    fragment = sample_fragments()["app_skeleton"]
    fragment["roles"][0]["code"] = "Bad Code"
    fragment["menu"][0]["children"][1]["page"] = "no_such_page"
    fragment["skeleton"]["pages"][2]["entity"] = "no_such_entity"
    fragment["skeleton"]["pages"][3]["roles"] = ["ghost"]
    fragment["skeleton"]["entities"][0]["approval_states"].append({"code": "draft", "name": "重複"})
    paths = _issue_paths("app_skeleton", fragment)
    assert "$.roles[0].code" in paths  # Code pattern（DSL Schema）
    assert "$.menu[0].children[1].page" in paths
    assert "$.skeleton.pages[2].entity" in paths
    assert "$.skeleton.pages[3].roles[0]" in paths
    assert "$.skeleton.entities[0].approval_states[8].code" in paths
    # 沒有整份 validate：entities／pages 的 minItems 不會被拿來擋 skeleton
    assert not any(p.startswith(("$.entities", "$.pages")) for p in paths)


# ---- 重交、上限、Schema 工具 ----


async def test_invalid_fragment_comes_back_as_tool_error_with_path_then_succeeds() -> None:
    bad = sample_fragments()["data_model"]
    bad["permissions"][0]["role"] = "ghost"
    fake = FakeProvider(
        [
            sample_submit_step("data_model", bad, call_id="toolu_bad"),
            sample_submit_step("data_model", call_id="toolu_good"),
        ]
    )
    runtime = _runtime(fake, "data_model")
    result = await run_data_model_agent(runtime)

    assert result.data["attempts"] == 2
    [feedback] = _results(fake, 1)
    assert feedback.tool_use_id == "toolu_bad" and feedback.is_error is True
    text = feedback.content if isinstance(feedback.content, str) else str(feedback.content)
    assert "提交的資料模型不合格" in text and "submit_data_model" in text
    assert "$.permissions[0].role" in text and "ref.unknown_role" in text
    assert fake.calls == 2


async def test_pydantic_errors_are_reported_with_json_path() -> None:
    bad = sample_fragments()["app_skeleton"]
    bad["skeleton"]["pages"][0]["type"] = "gallery"
    del bad["app"]["name"]
    fake = FakeProvider(
        [sample_submit_step("app_skeleton", bad), sample_submit_step("app_skeleton")]
    )
    runtime = _runtime(fake, "app_skeleton")
    result = await run_app_skeleton_agent(runtime)
    assert result.data["attempts"] == 2
    [feedback] = _results(fake, 1)
    text = str(feedback.content)
    assert "$.skeleton.pages[0].type" in text and "$.app.name" in text


async def test_gives_up_after_max_retries_plus_one_with_paths_in_message() -> None:
    bad = sample_fragments()["ui"]
    bad["pages"][0]["columns"] = ["no_such_field"]
    fake = FakeProvider([sample_submit_step("ui", bad)])
    fake.default = sample_submit_step("ui", bad)
    runtime = _runtime(fake, "ui", retries=1)
    with pytest.raises(AgentError) as caught:
        await run_ui_agent(runtime)
    assert caught.value.code == "AI_DSL_INVALID"
    assert caught.value.message.startswith("UI 生成連續 2 次交出的應用定義沒有通過驗證：")
    assert "$.pages[0].columns[0]" in caught.value.message
    assert fake.calls == 2  # max_retries + 1 次

    # max_retries 為 0：只交一次
    fake = FakeProvider([], default=sample_submit_step("ui", bad))
    with pytest.raises(AgentError, match="連續 1 次"):
        await run_ui_agent(_runtime(fake, "ui", retries=0))
    assert fake.calls == 1


async def test_read_dsl_schema_is_answered_and_the_loop_continues() -> None:
    fake = FakeProvider(
        [
            _read_call("entities"),
            _read_call("bogus", "toolu_bogus"),
            sample_submit_step("data_model"),
        ]
    )
    runtime = _runtime(fake, "data_model")
    result = await run_data_model_agent(runtime)

    assert result.data["attempts"] == 1  # 查 Schema 不算提交次數
    [ok] = _results(fake, 1)
    assert ok.tool_use_id == "toolu_read" and not ok.is_error
    assert '"section": "entities"' in str(ok.content) and "$defs" in str(ok.content)
    [bad] = _results(fake, 2)
    assert bad.is_error is True and "沒有 'bogus' 這個段落" in str(bad.content)
    assert fake.calls == 3


async def test_turn_limit_includes_schema_lookups() -> None:
    fake = FakeProvider([], default=_read_call("app"))
    runtime = _runtime(fake, "app_skeleton")
    with pytest.raises(AgentError) as caught:
        await run_app_skeleton_agent(runtime)
    assert caught.value.code == "AI_DSL_INVALID"
    assert f"{GENERATION_MAX_TURNS} 回合" in caught.value.message
    assert fake.calls == GENERATION_MAX_TURNS == 12


async def test_text_reply_without_tool_is_reminded() -> None:
    fake = FakeProvider([FakeStep.reply("我先想想"), sample_submit_step("workflow")])
    result = await run_workflow_agent(_runtime(fake, "workflow"))
    assert result.data["attempts"] == 1
    last = fake.requests[1].messages[-1]
    assert isinstance(last.content, str) and "submit_approvals" in last.content


async def test_truncated_output_without_usable_submission_is_reported() -> None:
    cut = FakeStep(kind="reply", text="{", stop_reason="max_tokens")
    with pytest.raises(AgentError) as caught:
        await run_ui_agent(_runtime(FakeProvider([cut]), "ui"))
    assert caught.value.code == "AI_OUTPUT_TRUNCATED"
    # 被截斷的提交（不合格）也是 truncated，不是 dsl_invalid
    step = sample_submit_step("ui", {"pages": [], "dashboards": [], "summary": "x"})
    cut_submit = dataclasses.replace(step, stop_reason="max_tokens")
    with pytest.raises(AgentError) as caught:
        await run_ui_agent(_runtime(FakeProvider([cut_submit]), "ui"))
    assert caught.value.code == "AI_OUTPUT_TRUNCATED"


async def test_missing_previous_stage_or_documents_stop_early() -> None:
    inputs = dataclasses.replace(sample_generation_inputs("ui"), fragments={})
    fake = FakeProvider([sample_submit_step("ui")])
    with pytest.raises(AgentError) as caught:
        await run_ui_agent(_runtime(fake, "ui", inputs=inputs))
    assert caught.value.code == "AI_NO_PREVIOUS_STAGE" and "應用架構" in caught.value.message
    assert fake.calls == 0
    empty = dataclasses.replace(
        sample_generation_inputs("app_skeleton"), documents=(), structured=None
    )
    with pytest.raises(AgentError) as caught:
        await run_app_skeleton_agent(_runtime(fake, "app_skeleton", inputs=empty))
    assert caught.value.code == "AI_NO_REQUIREMENTS"


async def test_revision_puts_previous_dsl_in_prompt_and_marks_mode() -> None:
    previous = mvp_example()
    previous["entities"][0]["fields"][0]["name"] = "上一版獨有的欄位名稱"
    inputs = sample_generation_inputs("data_model", previous_dsl=previous, previous_version=3)
    fake = FakeProvider([sample_submit_step("data_model")])
    result = await run_data_model_agent(_runtime(fake, "data_model", inputs=inputs))
    assert result.data["mode"] == "revision"
    prompt = fake.requests[0].messages[0].content
    assert isinstance(prompt, str)
    assert "上一版獨有的欄位名稱" in prompt and "v3" in prompt
    # 沿用上一版的 services 做暫時 DSL
    assert "services" in str(previous)


async def test_stage_prompts_carry_rules_and_examples_from_the_package() -> None:
    for stage in SAMPLE_GENERATION_STAGES:
        fake = FakeProvider([sample_submit_step(stage)])
        await RUNNERS[stage](_runtime(fake, stage))
        system = fake.requests[0].system
        assert isinstance(system, str)
        assert "^[a-z][a-z0-9_]*$" in system  # Code pattern
        assert "只做加法" in system  # 修改版規則（ADR-0015）
        assert "read_dsl_schema" in system
        if stage != "app_skeleton":
            assert '{"field"' in system  # 條件只能用結構化物件
    # 範例來自 mvp_example（不是複製進程式碼）
    fake = FakeProvider([sample_submit_step("workflow")])
    await run_workflow_agent(_runtime(fake, "workflow"))
    assert "pending_it_review" in str(fake.requests[0].system)


def test_read_dsl_schema_returns_section_with_transitive_defs() -> None:
    import json

    assert set(DSL_SCHEMA_SECTIONS) == {
        "app", "roles", "menu", "entities", "fields", "permissions",
        "pages", "dashboards", "approvals", "reports", "conditions",
    }  # fmt: skip
    pages = json.loads(read_dsl_schema("pages"))
    assert pages["section"] == "pages"
    assert {"ListPage", "FormPage", "Code"} <= set(pages["$defs"])
    fields = json.loads(read_dsl_schema("fields"))
    assert "StringField" in fields["$defs"] and "EnumField" in fields["$defs"]
    conditions = json.loads(read_dsl_schema("conditions"))
    assert "FieldCondition" in conditions["$defs"] and "AndCondition" in conditions["$defs"]
    with pytest.raises(ValueError, match="沒有 'x' 這個段落"):
        read_dsl_schema("x")


# ---- 工具邊界 ----


def test_generation_stage_tools_are_only_submit_and_dsl_schema() -> None:
    assert READ_DSL_SCHEMA == READ_DSL_SCHEMA_TOOL_NAME == "read_dsl_schema"
    forbidden_categories = {
        "repo", "sandbox", "logs", "metrics", "task_records",
        "deployments", "remediation", "documents", "attachments",
    }  # fmt: skip
    for stage in SAMPLE_GENERATION_STAGES:
        definition = agent_for_stage(stage)
        assert definition is not None and definition.code == AGENT_CODES[stage]
        assert definition is AGENT_DEFINITIONS[stage]
        assert set(definition.tools) <= {READ_DSL_SCHEMA_TOOL_NAME}
        assert definition.tools == GENERATION_TOOLS
        assert definition.model_tools == (SUBMIT_TOOLS[stage], READ_DSL_SCHEMA_TOOL_NAME)
        assert definition.uses_model and not definition.release_stage and not definition.code_stage
        for name in definition.tools:
            assert TOOLS[name].category not in forbidden_categories
            assert TOOLS[name].category == "dsl_schema" and TOOLS[name].read_only
    release = agent_for_stage("app_release")
    assert release is not None and release.code == "A11"
    assert release.tools == RELEASE_TOOLS == () and release.model_tools == ()
    assert release.release_stage and not release.uses_model and not release.code_stage
    # AGENT_TOOLS（資安邊界）：A03 合約工具＋DSL Schema、A05 程式碼工具＋DSL Schema
    assert AGENT_TOOLS["A04"] == (READ_DSL_SCHEMA,)
    # A08 另有自動化流程子圖（P6-g2 #72）的知識庫檢索
    assert AGENT_TOOLS["A08"] == (READ_DSL_SCHEMA, "knowledge_search")
    assert AGENT_TOOLS["A03"] == ("write_document", READ_DSL_SCHEMA)
    assert READ_DSL_SCHEMA in AGENT_TOOLS["A05"]


def test_generation_inputs_have_no_application_rows() -> None:
    assert [f.name for f in dataclasses.fields(GenerationInputs)] == [
        "app_code",
        "app_name",
        "project_summary",
        "documents",
        "structured",
        "fragments",
        "previous_dsl",
        "previous_version",
    ]
    assert [f.name for f in dataclasses.fields(AppReleaseInputs)] == [
        "application_id",
        "app_code",
        "first_generation",
        "fragments",
        "summaries",
        "previous_dsl",
        "source_specification_id",
        "documents_version",
    ]
    # 提交工具的 input_schema 不內嵌整份 DSL $defs
    for stage in SAMPLE_GENERATION_STAGES:
        tool = next(t for t in (_tool_definitions(stage)) if t.name == SUBMIT_TOOLS[stage])
        assert "$defs" not in tool.input_schema and "$ref" not in str(tool.input_schema)


def _tool_definitions(stage: str) -> list[ToolDefinition]:
    """從假 Provider 收到的請求取出工具定義。"""
    import asyncio

    fake = FakeProvider([sample_submit_step(stage)])
    asyncio.run(RUNNERS[stage](_runtime(fake, stage)))
    return fake.requests[0].tools


def test_generation_graph_is_a_single_shared_flow() -> None:
    nodes = set(GENERATION_GRAPH.get_graph().nodes)
    assert {"context", "generate", "finish"} <= nodes


# ---- 產出卡 ----


def test_artifacts_summarize_fragments_without_the_model() -> None:
    fragments = sample_fragments()
    names = {"work_request": "需求單"}
    skeleton = build_artifact("app_skeleton", fragments["app_skeleton"], "摘要")
    assert (skeleton["kind"], skeleton["title"]) == ("app_skeleton", "模組與選單")
    assert skeleton["counts"] == {"modules": 3, "menu_items": 6, "roles": 3, "pages": 7}
    assert skeleton["items"][0]["label"] == "需求管理"
    assert skeleton["items"][0]["detail"].startswith("實體：需求單；頁面：")
    assert {"label": "角色：申請人", "detail": "資料列範圍：本人"} in skeleton["items"]
    assert {"label": "角色：主管", "detail": "資料列範圍：本部門"} in skeleton["items"]

    data = build_artifact("data_model", fragments["data_model"], "摘要")
    assert (data["kind"], data["title"]) == ("data_model", "資料模型")
    assert data["counts"] == {"entities": 1, "fields": 11, "permissions": 3}
    assert data["items"] == [
        {"label": "需求單（work_request）", "detail": "11 個欄位、0 個參照、2 個索引"}
    ]

    pages = build_artifact("ui", fragments["ui"], "摘要")
    assert (pages["kind"], pages["title"]) == ("pages", "頁面")
    assert pages["counts"] == {
        "list": 1,
        "form": 1,
        "detail": 1,
        "dashboard": 1,
        "report": 3,
        "dashboards": 1,
        "reports": 3,
    }
    assert {"label": "需求單列表", "detail": "列表 · work_request"} in pages["items"]
    assert {"label": "各部門需求統計", "detail": "報表頁 · requests_by_department"} in pages[
        "items"
    ]
    assert {
        "label": "報表：各部門需求統計（requests_by_department）",
        "detail": "work_request · 統計 · bar",
    } in pages["items"]
    assert {"label": "需求總覽", "detail": "儀表板 · overview"} in pages["items"]

    approvals = build_artifact("workflow", fragments["workflow"], "摘要", entity_names=names)
    assert (approvals["kind"], approvals["title"]) == ("approvals", "簽核流程")
    assert approvals["counts"] == {"approvals": 1, "states": 8, "transitions": 5}
    [item] = approvals["items"]
    assert item["label"] == "需求單（work_request）"
    assert item["detail"].startswith("狀態：草稿 → 待主管核准")
    assert item["detail"].endswith("；5 個動作、2 關簽核")

    version = build_artifact(
        "app_release",
        {},
        "x" * 600,
        version=2,
        stage_summaries=[("應用架構", "a")],
        link="/apps/demo_app/test",
    )
    assert version["kind"] == "app_version" and version["counts"] == {"version": 2}
    assert version["link"] == "/apps/demo_app/test" and len(version["summary"]) == 500
    assert version["items"] == [{"label": "應用架構", "detail": "a"}]


# ---- app_release ----


def _release_runtime(**kwargs: Any) -> InMemoryAppReleaseRuntime:
    return InMemoryAppReleaseRuntime(
        make_test_gateway(providers=[FakeProvider()]), stage="app_release", **kwargs
    )


async def test_release_assembles_versions_dry_runs_deploys_and_reports() -> None:
    runtime = _release_runtime()
    result = await run_app_release(runtime)

    [version] = runtime.versions
    assert validate(version["dsl"]).ok and version["dsl"]["app"]["code"] == "demo_app"
    assert version["app_name"] == "IT 工作需求管理系統"  # 第一次生成才帶名稱
    assert version["change_summary"].splitlines()[0].startswith("應用架構：")
    assert [line.split("：")[0] for line in version["change_summary"].splitlines()] == [
        "應用架構",
        "資料模型",
        "UI 生成",
        "流程",
    ]
    assert runtime.deployed == [version["id"]] and runtime.rejected == []

    assert result.summary == "已部署 v1 到測試環境"
    data = result.data
    assert data["app_version"] == 1 and data["app_version_id"] == str(version["id"])
    assert data["app_code"] == "demo_app" and data["app_url"] == "/apps/demo_app/test"
    assert uuid.UUID(data["deployment_id"])
    assert (
        data["artifact"]["kind"] == "app_version"
        and data["artifact"]["link"] == "/apps/demo_app/test"
    )
    assert len(data["artifact"]["items"]) == 4

    [message] = runtime.posted
    assert message.startswith(
        "應用「IT 工作需求管理系統」v1 已部署到測試環境。\n這一版：\n- 應用架構："
    )
    assert "- 流程：" in message and message.endswith("開啟測試環境：/apps/demo_app/test")
    steps = [(e["step"], e["status"]) for e in runtime.logs if e["type"] == "step"]
    assert steps == [
        ("assemble", "started"),
        ("assemble", "completed"),
        ("version", "started"),
        ("version", "completed"),
        ("dry_run", "started"),
        ("dry_run", "completed"),
        ("deploy", "started"),
        ("deploy", "completed"),
    ]


async def test_release_of_a_revision_keeps_name_and_services() -> None:
    previous = {**mvp_example(), "services": [{"code": "svc", "name": "S", "kind": "api"}]}
    runtime = _release_runtime(base_version=1)
    inputs = await runtime.load_release_inputs()
    runtime.release_inputs = dataclasses.replace(
        inputs, first_generation=False, previous_dsl=previous
    )
    result = await run_app_release(runtime)
    [version] = runtime.versions
    assert version["app_name"] is None and version["version"] == 2
    assert version["dsl"]["services"] == previous["services"]
    assert result.data["app_version"] == 2 and "v2" in runtime.posted[0]


async def test_release_rejected_marks_version_and_lists_destructive_changes() -> None:
    destructive = tuple(
        {
            "entity": "work_request",
            "field": f"f{i}",
            "message": f"移除欄位 f{i}",
            "suggestion": "改成新增欄位、保留舊欄位",
        }
        for i in range(7)
    )
    runtime = _release_runtime(dry_run_outcome=DryRunOutcome("rejected", destructive))
    with pytest.raises(AgentError) as caught:
        await run_app_release(runtime)
    assert caught.value.code == "APP_DEPLOY_REJECTED"
    message = caught.value.message
    assert "有 7 個破壞性變更" in message
    assert "work_request.f0：移除欄位 f0（建議：改成新增欄位、保留舊欄位）" in message
    assert "f4" in message and "f5" not in message and message.endswith("…")  # 最多 5 條
    assert runtime.rejected == [runtime.versions[0]["id"]]
    assert runtime.deployed == [] and runtime.posted == []


async def test_release_deploy_failure_and_invalid_dsl() -> None:
    failed = DeployOutcome(uuid.uuid4(), "failed", "runtime 連線逾時")
    runtime = _release_runtime(deploy_outcome=failed)
    with pytest.raises(AgentError) as caught:
        await run_app_release(runtime)
    assert caught.value.code == "APP_DEPLOY_FAILED"
    assert caught.value.message == "部署到測試環境失敗：runtime 連線逾時"
    assert runtime.posted == [] and runtime.rejected == []

    # 組裝後的 DSL 不合格：不建版本
    runtime = _release_runtime()
    inputs = await runtime.load_release_inputs()
    broken = copy.deepcopy(inputs.fragments)
    broken["data_model"]["permissions"][0]["role"] = "ghost"
    runtime.release_inputs = dataclasses.replace(inputs, fragments=broken)
    with pytest.raises(AgentError) as caught:
        await run_app_release(runtime)
    assert caught.value.code == "AI_DSL_INVALID" and "$.permissions[0].role" in caught.value.message
    assert runtime.versions == []

    # 缺階段片段
    runtime = _release_runtime()
    inputs = await runtime.load_release_inputs()
    runtime.release_inputs = dataclasses.replace(
        inputs, fragments={k: v for k, v in inputs.fragments.items() if k != "ui"}
    )
    with pytest.raises(AgentError) as caught:
        await run_app_release(runtime)
    assert caught.value.code == "AI_NO_PREVIOUS_STAGE" and "UI 生成" in caught.value.message


# ---- DemoProvider ----


async def test_demo_provider_completes_all_four_dsl_stages_and_release() -> None:
    demo = DemoProvider()
    gateway = make_test_gateway(providers=[demo])
    fragments: dict[str, dict[str, Any]] = {}
    for stage in SAMPLE_GENERATION_STAGES:
        inputs = dataclasses.replace(sample_generation_inputs(stage), fragments=dict(fragments))
        runtime = InMemoryAgentRuntime(
            gateway, agent_code=AGENT_CODES[stage], stage=stage, generation_inputs=inputs
        )
        result = await RUNNERS[stage](runtime)
        assert result.data["attempts"] == 1
        fragments[stage] = result.data["dsl_fragment"]
    assert fragments == sample_stored_fragments()
    dsl = assemble_dsl(fragments, app_code="demo_app", previous_dsl=None)
    assert validate(dsl).ok
    assert demo.calls == 4

    # 不是 DSL 提交工具時仍回固定摘要文字
    request = GatewayRequest(
        model="demo", messages=[Message(role="user", content="hi")], max_tokens=10
    )
    response = await demo.complete(request, timeout=1.0)
    assert response.content[0].type == "text"


def test_stub_approvals_pass_approval_schema_and_references() -> None:
    """ui 階段用的 stub 簽核（由 skeleton 的 approval_states 產生）本身要通過 `$.approvals` 的
    Schema 與引用檢查，不然 stub 的錯誤會擋住 state 欄位的引用。改 Approval Schema 時要同步改
    `fragments._stub_approvals`（#84 交接）。"""
    from jb_one_agents.agents.generation.fragments import _stub_approvals, provisional_dsl
    from jb_one_agents.testing import sample_generation_inputs, sample_stored_fragments
    from jb_one_dsl import validate_sections

    inputs = sample_generation_inputs("ui")
    skeleton = inputs.fragments["app_skeleton"]
    stubs = _stub_approvals(skeleton["skeleton"], skeleton["roles"])
    assert stubs, "MVP 範例的 skeleton 有簽核狀態，應該產生 stub"
    assert validate_sections({"approvals": stubs}) == ()

    fragment = sample_stored_fragments(upto="workflow")["ui"]
    dsl = provisional_dsl("ui", inputs, fragment)
    assert dsl["approvals"] == stubs
    result = validate(dsl)
    assert [i for i in result.issues if i.path.startswith("$.approvals")] == []
    assert result.ok, result.issues
