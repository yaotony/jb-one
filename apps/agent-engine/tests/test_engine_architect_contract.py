"""Architect Agent（A03）服務合約子圖（#52）：假 Provider 腳本跑完整 LangGraph 圖。"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from jb_one_agents.agents import (
    AGENT_DEFINITIONS,
    AgentError,
    ContextDocument,
    ContractInputs,
    ConversationMessage,
    ExistingService,
    ProjectContext,
    agent_for_stage,
)
from jb_one_agents.agents.architect.contract import (
    SUBMIT_CONTRACT_TOOL,
    SUBMIT_CONTRACT_TOOL_NAME,
    parse_service_contract,
    run_contract_agent,
)
from jb_one_agents.agents.generation import READ_DSL_SCHEMA_TOOL_NAME
from jb_one_agents.testing import (
    InMemoryAgentRuntime,
    StoredDocument,
    sample_api_service,
    sample_contract,
    sample_page_service,
)
from jb_one_agents.tools import TOOLS
from jb_one_codegen import MANIFEST_FILENAME, render_repo
from jb_one_llm import ToolResultBlock
from jb_one_llm.testing import FakeProvider, FakeStep, make_test_gateway


def _submit(contract: dict[str, Any], call_id: str = "toolu_contract") -> FakeStep:
    return FakeStep.reply(
        "",
        tool_calls=[(call_id, SUBMIT_CONTRACT_TOOL_NAME, contract)],
        input_tokens=2000,
        output_tokens=900,
    )


def _requirements() -> tuple[ContextDocument, ...]:
    return (
        ContextDocument(
            uuid.uuid4(),
            "prd",
            1,
            "draft",
            content="# 工時管理 PRD\n\n- 每週自動依規則計算各部門工時並產出可下載的 Excel",
        ),
        ContextDocument(uuid.uuid4(), "structured", 1, "draft", structured={"summary": "工時統計"}),
    )


def _runtime(fake: FakeProvider, **kwargs: Any) -> InMemoryAgentRuntime:
    project = kwargs.pop("project_context", ProjectContext(previous=_requirements()))
    messages = kwargs.pop(
        "messages",
        [
            ConversationMessage("user", "每週自動算各部門工時並產出 Excel"),
            ConversationMessage("agent", "需求分析完成"),
        ],
    )
    return InMemoryAgentRuntime(
        make_test_gateway(providers=[fake]),
        messages=messages,
        agent_code="A03",
        project_context=project,
        **kwargs,
    )


def _tool_results(fake: FakeProvider, index: int) -> list[ToolResultBlock]:
    content = fake.requests[index].messages[-1].content
    assert isinstance(content, list)
    return [b for b in content if isinstance(b, ToolResultBlock)]


async def test_contract_with_services_waits_for_owner_and_matches_codegen() -> None:
    fake = FakeProvider([_submit(sample_contract(sample_api_service(), sample_page_service()))])
    runtime = _runtime(fake)
    result = await run_contract_agent(runtime)

    # 有服務：子任務等 Project Owner 確認
    assert result.waiting_user is True
    assert result.data["waiting_reason"] == "confirm_contract"
    assert result.data["services"] == 2
    assert result.data["contract_version"] == 1
    assert result.data["checkpoint"]["message_index"] == len(runtime.messages)

    [doc] = runtime.documents
    assert doc.document_type == "service_contract" and doc.version == 1
    assert str(doc.id) == result.data["contract_id"]
    assert doc.content is not None and doc.content.startswith("# 服務合約 v1")
    assert "`workhour_report`" in doc.content and "| GET | `/reports/weekly` |" in doc.content
    assert "HR_API_KEY" in doc.content
    # structured 通過 schema，而且能直接交給 jb_one_codegen 渲染
    assert doc.structured is not None and doc.structured["schema_version"] == 1
    contract = parse_service_contract(doc.structured)
    files = render_repo(contract.codegen_services())
    assert MANIFEST_FILENAME in files
    assert any(path.startswith("workhour_report/") for path in files)
    assert any(path.startswith("workhour_page/") for path in files)
    assert contract.services[0].to_codegen().endpoints[0].path == "/reports/weekly"

    # 對話有 Agent 摘要
    [summary] = runtime.posted
    assert "服務合約 v1" in summary and "程式碼服務：2 個" in summary
    assert "`workhour_report`（api，新增）" in summary and "Project Owner" in summary

    # 強制呼叫唯一的提交工具；metadata 帶 A03
    request = fake.requests[0]
    assert request.tool_choice is not None and request.tool_choice.type == "tool"
    assert request.tool_choice.name == SUBMIT_CONTRACT_TOOL_NAME
    assert [t.name for t in request.tools] == [SUBMIT_CONTRACT_TOOL_NAME]
    assert request.metadata.agent_code == "A03"
    prompt = request.messages[0].content
    assert isinstance(prompt, str) and "每週自動依規則計算各部門工時" in prompt


async def test_contract_without_services_skips_code_stages() -> None:
    fake = FakeProvider([_submit(sample_contract())])
    runtime = _runtime(fake)
    result = await run_contract_agent(runtime)

    assert result.waiting_user is False
    assert result.data["code_stages"] == "skipped"
    assert result.data["services"] == 0
    [doc] = runtime.documents
    assert doc.structured is not None and doc.structured["services"] == []
    assert doc.content is not None and "不需要程式碼服務" in doc.content
    assert "程式碼階段" in runtime.posted[0] and "已略過" in runtime.posted[0]


async def test_invalid_contract_is_sent_back_as_tool_result_then_accepted() -> None:
    bad = sample_contract(
        sample_api_service(endpoints=[{"method": "GET", "path": "/healthz", "summary": "健康檢查"}])
    )
    fake = FakeProvider([_submit(bad, "toolu_bad"), _submit(sample_contract(sample_api_service()))])
    runtime = _runtime(fake)
    result = await run_contract_agent(runtime)

    assert result.data["contract_attempts"] == 2
    [feedback] = _tool_results(fake, 1)
    assert feedback.tool_use_id == "toolu_bad" and feedback.is_error is True
    assert "/healthz" in str(feedback.content) and "保留" in str(feedback.content)
    assert any(log.get("reason") == "invalid_output" for log in runtime.logs)


async def test_retry_limit_follows_agent_max_retries() -> None:
    page_with_table = sample_page_service(tables=[{"name": "t1", "purpose": "x"}])
    bad = sample_contract(sample_api_service(), page_with_table)
    fake = FakeProvider([_submit(bad), _submit(bad), _submit(bad)])
    runtime = _runtime(fake, retries=1)
    with pytest.raises(AgentError) as caught:
        await run_contract_agent(runtime)
    assert caught.value.code == "AI_INVALID_OUTPUT"
    assert "2 次" in caught.value.message
    assert fake.calls == 2  # max_retries=1 → 最多交 2 次
    assert runtime.documents == []


async def test_existing_services_must_be_marked_and_checked() -> None:
    existing = (ExistingService("workhour_report", "api", "工時統計"),)
    clash = sample_contract(sample_api_service())  # change=new 但名稱和既有服務一樣
    fixed = sample_contract(sample_api_service(change="existing"))
    fake = FakeProvider([_submit(clash, "toolu_clash"), _submit(fixed)])
    runtime = _runtime(fake, contract_inputs=ContractInputs(existing_services=existing))
    result = await run_contract_agent(runtime)

    [feedback] = _tool_results(fake, 1)
    assert "既有服務同名" in str(feedback.content)
    assert result.data["services"] == 1
    structured = runtime.documents[0].structured
    assert structured is not None and structured["services"][0]["change"] == "existing"
    assert "修改既有" in runtime.posted[0]
    prompt = fake.requests[0].messages[0].content
    assert isinstance(prompt, str) and "`workhour_report`（api）：工時統計" in prompt


async def test_revision_after_owner_feedback_produces_v2() -> None:
    previous = ContextDocument(
        uuid.uuid4(),
        "service_contract",
        1,
        "draft",
        content="# 服務合約 v1",
        structured={"schema_version": 1, **sample_contract(sample_api_service())},
    )
    messages = [
        ConversationMessage("user", "每週自動算各部門工時並產出 Excel"),
        ConversationMessage("agent", "架構設計完成，已產出服務合約 v1"),
        ConversationMessage("user", "Excel 之外也要能下載 PDF"),
    ]
    no_summary = sample_contract(sample_api_service(), mode="revision")
    revised = sample_contract(
        sample_api_service(
            endpoints=[
                {"method": "GET", "path": "/reports/weekly", "summary": "取得週工時統計"},
                {"method": "GET", "path": "/reports/weekly/{week}/pdf", "summary": "下載 PDF"},
            ]
        ),
        change_summary="workhour_report 新增 PDF 下載端點",
    )
    fake = FakeProvider([_submit(no_summary, "toolu_v2a"), _submit(revised)])
    runtime = _runtime(
        fake,
        messages=messages,
        contract_inputs=ContractInputs(previous_contract=previous),
        checkpoint={"version": 1, "message_index": 2, "contract_version": 1},
    )
    runtime.documents.append(_stored(previous))  # v1 已存在，新版是 v2
    result = await run_contract_agent(runtime)

    prompt = fake.requests[0].messages[0].content
    assert isinstance(prompt, str)
    assert "本對話上一版服務合約" in prompt and "Excel 之外也要能下載 PDF" in prompt
    [feedback] = _tool_results(fake, 1)
    assert "change_summary 必填" in str(feedback.content)
    assert result.data["contract_version"] == 2 and result.data["contract_mode"] == "revision"
    new = runtime.documents[-1]
    assert new.version == 2 and new.structured is not None
    assert new.structured["mode"] == "revision"
    assert "這一版改了什麼" in (new.content or "")
    assert "服務合約 v2（上一版 v1" in runtime.posted[0]


def _stored(document: ContextDocument) -> StoredDocument:
    return StoredDocument(
        document.id,
        document.document_type,
        document.version,
        document.content,
        document.structured,
    )


async def test_missing_requirements_fails_without_calling_model() -> None:
    fake = FakeProvider([])
    runtime = _runtime(fake, project_context=ProjectContext())
    with pytest.raises(AgentError) as caught:
        await run_contract_agent(runtime)
    assert caught.value.code == "AI_NO_REQUIREMENTS"
    assert fake.calls == 0


def test_architect_has_no_database_http_or_shell_tools() -> None:
    """ADR-0004／0005：A03 只有寫文件的內部工具與提交合約的結構化輸出。"""
    definition = agent_for_stage("architecture")
    assert definition is not None and definition.code == "A03"
    assert definition.tools == ("write_document",)
    assert definition.model_tools == (SUBMIT_CONTRACT_TOOL_NAME,)
    assert set(definition.tools) <= set(TOOLS)
    forbidden = ("db", "sql", "database", "http", "fetch", "shell", "exec", "query", "schema")
    for definition in AGENT_DEFINITIONS.values():
        for name in (*definition.tools, *definition.model_tools):
            # `read_dsl_schema`（#86）查的是 Application DSL 的 JSON Schema（純函式、沒有 IO），
            # 不是應用的資料庫 schema；其餘名稱逐片段比對（sandbox 不是 db）
            if name == READ_DSL_SCHEMA_TOOL_NAME:
                continue
            tokens = name.lower().replace(".", "_").split("_")
            assert not any(word in tokens for word in forbidden), name
    assert SUBMIT_CONTRACT_TOOL.name == SUBMIT_CONTRACT_TOOL_NAME
    assert "$ref" not in str(SUBMIT_CONTRACT_TOOL.input_schema)
    properties = SUBMIT_CONTRACT_TOOL.input_schema["properties"]
    service = properties["services"]["items"]["properties"]
    assert {"name", "kind", "change", "purpose", "rationale", "endpoints", "routes"} <= set(service)
    assert "title" in service  # 名為 title 的屬性不能被當成 schema 註記拿掉
