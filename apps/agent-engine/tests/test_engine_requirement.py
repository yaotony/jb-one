"""Requirement Agent：假 Provider 腳本跑完整 LangGraph 圖（不連真模型、不需要資料庫）。"""

from __future__ import annotations

import base64
import uuid

import pytest

from jb_one_agents import engine_version
from jb_one_agents.agents import AgentError, AttachmentInput, ConversationMessage
from jb_one_agents.agents.requirement import (
    SUBMIT_TOOL_NAME,
    build_user_prompt,
    run_requirement_agent,
)
from jb_one_agents.testing import InMemoryAgentRuntime, sample_requirements
from jb_one_agents.tools import AttachmentText
from jb_one_agents.version import ENV_NAME
from jb_one_llm import ImageBlock, ProviderUnavailableError, ToolResultBlock
from jb_one_llm.testing import FakeProvider, FakeStep, gateway_test_settings, make_test_gateway

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


def _submit(call_id: str = "toolu_1", **overrides: object) -> FakeStep:
    return FakeStep.reply(
        "",
        tool_calls=[(call_id, SUBMIT_TOOL_NAME, sample_requirements(**overrides))],
        input_tokens=1200,
        output_tokens=3400,
    )


def _runtime(fake: FakeProvider, **kwargs: object) -> InMemoryAgentRuntime:
    gateway = make_test_gateway(providers=[fake])
    messages = kwargs.pop("messages", [ConversationMessage("user", "幫我建一套設備管理系統")])
    return InMemoryAgentRuntime(gateway, messages=messages, **kwargs)  # type: ignore[arg-type]


async def test_full_graph_produces_five_documents_and_json() -> None:
    fake = FakeProvider([_submit()])
    runtime = _runtime(fake)
    result = await run_requirement_agent(runtime)

    types = [d.document_type for d in runtime.documents]
    assert types == [
        "prd",
        "srs",
        "user_stories",
        "acceptance_criteria",
        "business_rules",
        "structured",
    ]
    assert {d.version for d in runtime.documents} == {1}
    assert runtime.documents[0].content and runtime.documents[0].content.startswith("# 設備管理")
    structured = runtime.documents[-1].structured
    assert structured is not None and len(structured["modules"]) == 2
    assert result.data["counts"] == {
        "modules": 2,
        "roles": 3,
        "processes": 1,
        "entities": 1,
        "open_issues": 1,
        "conflicts": 0,
    }

    [summary] = runtime.posted
    assert "功能模組：2 個" in summary and "角色：3 個" in summary
    assert "待釐清問題：1 個" in summary and "PRD.md" in summary
    # 一定要呼叫工具（submit_requirements 或 ask_clarification），metadata 帶任務資訊
    request = fake.requests[0]
    assert request.tool_choice is not None and request.tool_choice.type == "any"
    assert [t.name for t in request.tools] == [
        SUBMIT_TOOL_NAME,
        "ask_clarification",
        "answer_question",
    ]
    assert request.metadata.task_id == runtime.task_id
    assert request.metadata.agent_code == "A02"
    assert request.metadata.task_budget_remaining_tokens == 300_000
    assert request.temperature is None
    steps = [entry["step"] for entry in runtime.logs if entry["type"] == "step"]
    assert steps == [
        "context",
        "context",
        "vision",
        "vision",
        "retrieve",
        "retrieve",
        "generate",
        "generate",
        "documents",
        "documents",
        "summary",
        "summary",
    ]
    # 第二次模型呼叫更新專案摘要（假 Provider 預設回 "OK"）
    assert [step for step, _ in runtime.calls] == ["generate", "summary"]
    assert runtime.summaries == [("OK", 1)]
    assert result.data["project_summary_updated"] is True


async def test_retries_when_model_skips_tool_or_sends_invalid_output() -> None:
    invalid = sample_requirements(prd="  ", structured={"modules": []})
    fake = FakeProvider(
        [
            FakeStep.reply("我先說明一下"),
            FakeStep.reply("", tool_calls=[("toolu_bad", SUBMIT_TOOL_NAME, invalid)]),
            _submit("toolu_ok"),
        ]
    )
    runtime = _runtime(fake)
    await run_requirement_agent(runtime)
    assert fake.calls == 4  # 3 次產生文件＋1 次更新摘要
    # 第三次請求：assistant 的 tool_use 後面接著 is_error 的 tool_result
    third = fake.requests[2].messages
    assert [m.role for m in third] == ["user", "assistant", "user", "assistant", "user"]
    last = third[-1].content
    assert isinstance(last, list) and isinstance(last[0], ToolResultBlock)
    assert last[0].tool_use_id == "toolu_bad" and last[0].is_error
    warnings = [e["reason"] for e in runtime.logs if e["type"] == "warning"]
    assert warnings == ["no_tool_call", "invalid_output"]


async def test_gives_up_after_three_invalid_attempts() -> None:
    fake = FakeProvider(default=FakeStep.reply("沒有工具呼叫"))
    with pytest.raises(AgentError) as info:
        await run_requirement_agent(_runtime(fake))
    assert info.value.code == "AI_INVALID_OUTPUT"
    assert fake.calls == 3


async def test_provider_error_propagates_as_gateway_error() -> None:
    fake = FakeProvider(default=FakeStep.error(503))
    runtime = InMemoryAgentRuntime(
        make_test_gateway(providers=[fake], settings=gateway_test_settings(ai_max_retries=1)),
        messages=[ConversationMessage("user", "設備管理")],
    )
    with pytest.raises(ProviderUnavailableError):
        await run_requirement_agent(runtime)
    assert runtime.documents == []


async def test_empty_conversation_is_rejected() -> None:
    with pytest.raises(AgentError) as info:
        await run_requirement_agent(_runtime(FakeProvider(), messages=[]))
    assert info.value.code == "AI_EMPTY_REQUEST"


async def test_image_attachment_is_recognized_masked_and_saved() -> None:
    image = AttachmentInput(uuid.uuid4(), "表單.png", "image/png", None)
    doc = AttachmentInput(uuid.uuid4(), "說明.pdf", "application/pdf", "借用需主管簽核")
    fake = FakeProvider(
        [
            FakeStep.reply(
                "申請人手機 0912345678，Email a@b.com\n欄位：設備編號", input_tokens=800
            ),
            _submit(),
        ]
    )
    runtime = _runtime(fake, attachments=[image, doc], files={image.id: PNG})
    await run_requirement_agent(runtime)

    vision = fake.requests[0].messages[0].content
    assert isinstance(vision, list) and isinstance(vision[0], ImageBlock)
    assert vision[0].media_type == "image/png"
    assert base64.b64decode(vision[0].data) == PNG
    saved = runtime.saved_texts[image.id]
    assert "0912345678" not in saved and "a@b.com" not in saved
    assert "欄位：設備編號" in saved
    # 辨識結果（已遮罩）與 PDF 文字都進了產生文件的 prompt
    prompt = fake.requests[1].messages[0].content
    assert isinstance(prompt, str)
    assert "表單.png（圖片辨識結果）" in prompt and "借用需主管簽核" in prompt
    assert "0912345678" not in prompt
    assert [step for step, _ in runtime.calls] == ["vision", "generate", "summary"]
    assert "圖片附件辨識結果" in runtime.posted[0]


def test_user_prompt_only_uses_user_messages_and_notes_unreadable_files() -> None:
    messages = [
        ConversationMessage("user", "要有借用流程", author="alice"),
        ConversationMessage("agent", "（上一輪摘要）"),
    ]
    unreadable = AttachmentText(
        AttachmentInput(uuid.uuid4(), "大圖.png", "image/png", None), None, note="圖片超過 5 MB"
    )
    prompt = build_user_prompt(messages, [unreadable])
    assert "要有借用流程" in prompt and "（alice）" in prompt
    assert "上一輪摘要" not in prompt
    assert "大圖.png（圖片超過 5 MB）" in prompt


def test_engine_version_prefers_env(monkeypatch: pytest.MonkeyPatch) -> None:
    engine_version.cache_clear()
    monkeypatch.setenv(ENV_NAME, "abc1234")
    try:
        assert engine_version() == "abc1234"
        engine_version.cache_clear()
        monkeypatch.delenv(ENV_NAME)
        value = engine_version()
        assert value == "unknown" or len(value) == 40
    finally:
        engine_version.cache_clear()
