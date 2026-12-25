"""Requirement Agent（#28）：釐清問答與接續、修改指令產新版、專案上下文組裝（假 Provider）。"""

from __future__ import annotations

import base64
import uuid
from typing import Any

from jb_one_agents.agents import (
    AttachmentInput,
    ContextDocument,
    ContextLimits,
    ConversationMessage,
    ProjectContext,
)
from jb_one_agents.agents.context import clip_to_tokens, estimate_tokens
from jb_one_agents.agents.requirement import (
    ASK_TOOL_NAME,
    SUBMIT_TOOL_NAME,
    Clarification,
    assemble_user_prompt,
    run_requirement_agent,
)
from jb_one_agents.testing import InMemoryAgentRuntime, sample_requirements
from jb_one_llm import ToolResultBlock
from jb_one_llm.testing import FakeProvider, FakeStep, make_test_gateway

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
QUESTIONS = [
    "設備要管理哪些類別？",
    "誰可以核准借用？",
    "借用期限上限是幾天？",
    "逾期要通知誰？",
    "需要和既有的資產系統串接嗎？",
]


def _ask(questions: list[str], call_id: str = "toolu_ask") -> FakeStep:
    return FakeStep.reply(
        "",
        tool_calls=[(call_id, ASK_TOOL_NAME, {"questions": questions, "reason": "範圍不明"})],
        input_tokens=500,
        output_tokens=80,
    )


def _submit(call_id: str = "toolu_submit", **overrides: Any) -> FakeStep:
    return FakeStep.reply(
        "",
        tool_calls=[(call_id, SUBMIT_TOOL_NAME, sample_requirements(**overrides))],
        input_tokens=1200,
        output_tokens=3400,
    )


def _runtime(fake: FakeProvider, **kwargs: Any) -> InMemoryAgentRuntime:
    messages = kwargs.pop("messages", [ConversationMessage("user", "幫我建一套設備管理系統")])
    return InMemoryAgentRuntime(make_test_gateway(providers=[fake]), messages=messages, **kwargs)


def _prompt(fake: FakeProvider, index: int) -> str:
    content = fake.requests[index].messages[0].content
    assert isinstance(content, str)
    return content


# ---- 釐清 → 回覆 → 接續 ----


async def test_clarification_pauses_then_resumes_without_rerunning_finished_steps() -> None:
    image = AttachmentInput(uuid.uuid4(), "借用單.png", "image/png", None)
    fake = FakeProvider([FakeStep.reply("欄位：設備編號、借用日期"), _ask(QUESTIONS)])
    runtime = _runtime(fake, attachments=[image], files={image.id: PNG})

    paused = await run_requirement_agent(runtime)

    assert paused.waiting_user is True
    assert paused.data["questions"] == QUESTIONS
    [question] = runtime.posted
    for number, text in enumerate(QUESTIONS, start=1):
        assert f"{number}. {text}" in question
    assert runtime.documents == [] and runtime.summaries == []
    assert fake.calls == 2  # 辨識圖片＋產生（選擇提問）
    checkpoint = paused.data["checkpoint"]
    assert checkpoint["resume_at"] == "generate"
    assert checkpoint["texts"][0]["recognized"] is True
    assert checkpoint["clarifications"][0]["questions"] == QUESTIONS
    assert checkpoint["clarifications"][0]["message_index"] == 2
    first_request = fake.requests[1]
    assert first_request.tool_choice is not None and first_request.tool_choice.type == "any"

    # 使用者回覆後，worker 帶 checkpoint 重新執行
    runtime.checkpoint = checkpoint
    await runtime.post_user_message("1. 筆電與投影機 2. 部門主管 3. 14 天 4. 借用人 5. 不用")
    fake.script += [_submit(), FakeStep.reply("專案摘要：設備借用")]
    done = await run_requirement_agent(runtime)

    assert done.waiting_user is False and done.data["version"] == 1
    assert done.data["clarification_rounds"] == 1
    # 圖片辨識沒有重跑：總共只多了「產生」與「摘要」兩次呼叫
    assert fake.calls == 4
    assert [step for step, _ in runtime.calls] == ["vision", "generate", "generate", "summary"]
    prompt = _prompt(fake, 2)
    assert "幫我建一套設備管理系統" in prompt
    assert "你先前提出的釐清問題與使用者的回覆" in prompt
    assert "1. 設備要管理哪些類別？" in prompt and "部門主管" in prompt
    assert "借用單.png（圖片辨識結果）" in prompt and "欄位：設備編號" in prompt
    resumed_steps = [e for e in runtime.logs if e["type"] == "step" and e.get("resumed")]
    assert [e["status"] for e in resumed_steps] == ["started", "completed"]
    assert len(runtime.documents) == 6
    assert runtime.summaries[-1][0] == "專案摘要：設備借用"


async def test_invalid_clarification_is_sent_back_and_rounds_are_capped() -> None:
    too_many = [*QUESTIONS, "第六題？"]
    fake = FakeProvider([_ask(too_many, "toolu_bad"), _ask(QUESTIONS[:2])])
    runtime = _runtime(fake)
    paused = await run_requirement_agent(runtime)
    assert paused.waiting_user and paused.data["questions"] == QUESTIONS[:2]
    feedback = fake.requests[1].messages[-1].content
    assert isinstance(feedback, list) and isinstance(feedback[0], ToolResultBlock)
    assert feedback[0].is_error and ASK_TOOL_NAME in feedback[0].content

    # 已問滿兩輪：只給 submit_requirements 並強制呼叫
    checkpoint = dict(paused.data["checkpoint"])
    checkpoint["clarifications"] = [*checkpoint["clarifications"]] * 2
    runtime.checkpoint = checkpoint
    fake.script += [_submit()]
    await run_requirement_agent(runtime)
    forced = fake.requests[2]
    assert [t.name for t in forced.tools] == [SUBMIT_TOOL_NAME]
    assert forced.tool_choice is not None and forced.tool_choice.name == SUBMIT_TOOL_NAME


# ---- 修改指令 ----


def _previous(version: int = 1) -> tuple[ContextDocument, ...]:
    sample = sample_requirements()
    docs = [
        ContextDocument(uuid.uuid4(), t, version, "draft", content=sample[t])
        for t in ("prd", "srs", "user_stories", "acceptance_criteria", "business_rules")
    ]
    docs.append(
        ContextDocument(
            uuid.uuid4(), "structured", version, "draft", structured=sample["structured"]
        )
    )
    return tuple(docs)


async def test_revision_uses_previous_version_and_reports_changes() -> None:
    change = "- PRD.md「流程」：報名改為需主管核准\n- BUSINESS_RULES.md：新增 BR-002"
    fake = FakeProvider(
        [
            _submit("toolu_no_summary", mode="revision"),
            _submit(
                "toolu_ok",
                mode="revision",
                change_summary=change,
                business_rules="# 業務規則\n\n- BR-002 報名需主管核准",
            ),
        ]
    )
    runtime = _runtime(
        fake,
        messages=[
            ConversationMessage("user", "幫我建一套教育訓練管理系統"),
            ConversationMessage("agent", "需求分析完成"),
            ConversationMessage("user", "把報名改成要主管核准"),
        ],
        existing_version=1,
        project_context=ProjectContext(previous=_previous()),
    )
    result = await run_requirement_agent(runtime)

    prompt = _prompt(fake, 0)
    assert "本對話目前的文件（v1）" in prompt and "BR-001 借用超過 7 天需主管核准" in prompt
    assert '"code": "equipment"' in prompt  # 上一版結構化 JSON
    # 第一次沒附 change_summary → 退回補上
    feedback = fake.requests[1].messages[-1].content
    assert isinstance(feedback, list) and isinstance(feedback[0], ToolResultBlock)
    assert "change_summary 必填" in feedback[0].content
    assert result.data["mode"] == "revision" and result.data["version"] == 2
    assert result.data["change_summary"] == change
    assert {d.version for d in runtime.documents} == {2}
    rules = next(d for d in runtime.documents if d.document_type == "business_rules")
    assert rules.content is not None and "BR-002" in rules.content
    [message] = runtime.posted
    assert "v2，上一版 v1" in message and "這一版改了什麼" in message and "BR-002" in message


async def test_revision_without_previous_documents_is_treated_as_new() -> None:
    fake = FakeProvider([_submit(mode="revision")])
    runtime = _runtime(fake)
    result = await run_requirement_agent(runtime)
    assert result.data["mode"] == "new"
    assert runtime.posted[0].startswith("需求分析完成")


# ---- 上下文組裝 ----


async def test_context_over_limit_trims_old_messages_and_resummarizes() -> None:
    old = [ConversationMessage("user", f"舊訊息{n}：" + "細節" * 400) for n in range(4)]
    latest = ConversationMessage("user", "最新的需求：加上盤點功能")
    confirmed = ContextDocument(uuid.uuid4(), "prd", 3, "confirmed", content="# 已確認的 PRD")
    limits = ContextLimits(max_messages=30, max_tokens=3500, summary_max_tokens=200)
    fake = FakeProvider(
        [
            FakeStep.reply("重摘要：設備借用、需主管核准"),
            _submit(),
            FakeStep.reply("更新後的專案摘要"),
        ]
    )
    runtime = _runtime(
        fake,
        messages=[*old, latest],
        project_context=ProjectContext(summary="舊摘要", documents=(confirmed,), limits=limits),
    )
    await run_requirement_agent(runtime)

    assert [step for step, _ in runtime.calls] == ["summarize", "generate", "summary"]
    # 重摘要的輸入：舊摘要＋被截掉的舊訊息
    resummarize = _prompt(fake, 0)
    assert "舊摘要" in resummarize and "舊訊息0" in resummarize
    # 產生文件的 prompt：最舊的訊息被截掉，換成新摘要；已確認文件與最新訊息還在
    prompt = _prompt(fake, 1)
    assert "舊訊息0" not in prompt
    assert "重摘要：設備借用、需主管核准" in prompt and "舊摘要" not in prompt
    assert "PRD.md v3（已確認）" in prompt and "最新的需求：加上盤點功能" in prompt
    assert "較早的" in prompt and "則訊息已省略" in prompt
    assert runtime.summaries[0][0] == "重摘要：設備借用、需主管核准"
    assert runtime.summaries[-1][0] == "更新後的專案摘要"
    action = next(e for e in runtime.logs if e.get("action") == "resummarize")
    assert action["dropped_messages"] >= 1


def test_assemble_prompt_order_and_message_limit() -> None:
    messages = [ConversationMessage("user", f"第{n}則") for n in range(1, 6)]
    messages.insert(2, ConversationMessage("agent", "請問：誰核准？"))
    assembled = assemble_user_prompt(
        messages,
        [],
        summary="專案摘要內容",
        documents=(ContextDocument(uuid.uuid4(), "srs", 2, "confirmed", content="SRS 內容"),),
        clarifications=(Clarification(("誰核准？",), "", message_index=3),),
        limits=ContextLimits(max_messages=1),
    )
    text = assembled.text
    assert text.index("專案摘要內容") < text.index("SRS 內容") < text.index("第2則")
    # 第 3 則之後的使用者訊息是釐清回覆，列在釐清段落；對話紀錄只取最近 1 則（第 2 則）
    assert "第1則" not in text and assembled.included_messages == 1
    assert "第3則" in text and "第5則" in text and "1. 誰核准？" in text
    assert not assembled.needs_resummarize  # 只因為 N 截掉不算超過 token 上限
    assert [m.content for m in assembled.dropped_messages] == ["第1則"]


def test_token_estimate_and_clip() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("中文字") == 4
    clipped = clip_to_tokens("摘要" * 500, 50)
    assert estimate_tokens(clipped) <= 50 and clipped.endswith("已截斷）")
