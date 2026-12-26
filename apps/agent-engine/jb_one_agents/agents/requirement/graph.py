"""Requirement Agent 的 LangGraph 流程（#27 一次到底；#28 加釐清、修改指令、專案上下文）。

    START ─┬─ context（讀對話、附件、專案上下文）→ vision（圖片附件辨識）─┐
           └─ resume（等待釐清後接續：還原 checkpoint，只處理新附件）────────┤
                                                                            ↓
           retrieve（#64：以使用者最新訊息檢索知識庫；失敗只記警告、沒命中就是空）
                ↓
           generate（組裝上下文，必要時先重摘要；模型選 submit_requirements、ask_clarification
                     或 answer_question）
             ├─ ask_clarification → clarify（Agent 訊息列出問題）→ END（子任務轉 waiting_user）
             ├─ answer_question → answer（純問答：依知識庫回答並附來源，查不到回固定訊息）→ END
             └─ submit_requirements → documents（寫 specifications 新版本、回覆摘要；
                                       末尾加「## 引用來源」）
                                       → summary（第二次模型呼叫更新專案摘要）→ END

接續執行（checkpoint）：暫停時把 LangGraph state 中已完成步驟的結果（附件文字、釐清紀錄）序列化，
由 worker 存在子任務的 `agent_tasks.result.checkpoint`；回覆後重新執行時從 `resume` 進入，
已辨識的附件不再呼叫模型，`context`／`vision` 的模型呼叫不重跑；知識庫檢索結果不存進 checkpoint，
接續時用最新訊息重新檢索（`resume` → `retrieve`）。

依賴（AgentRuntime）以 LangGraph 的 runtime context 注入，不放進 graph state。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import ValidationError

from jb_one_agents.agents.base import (
    DOCUMENT_FILENAMES,
    MARKDOWN_DOCUMENTS,
    AgentError,
    AgentResult,
    AgentRuntime,
    AttachmentInput,
    ContextDocument,
    ConversationMessage,
    DocumentRef,
    KnowledgePassage,
    KnowledgeSearchError,
    ProjectContext,
)
from jb_one_agents.agents.context import (
    RESUMMARIZE_STEP,
    SUMMARY_STEP,
    build_summary_request,
    clean_summary,
)
from jb_one_agents.agents.requirement.knowledge import (
    CITATION_HEADING,
    NO_KNOWLEDGE_ANSWER,
    NO_KNOWLEDGE_HINT,
    CitedSource,
    build_query,
    citation_lines,
    citations_of,
    resolve_sources,
    with_citations,
)
from jb_one_agents.agents.requirement.prompt import (
    CALL_TOOL_REMINDER,
    CHOOSE_TOOL_REMINDER,
    MAX_DOCUMENT_CHARS,
    MIN_DOCUMENT_CHARS,
    SYSTEM_PROMPT,
    AssembledPrompt,
    Clarification,
    assemble_user_prompt,
)
from jb_one_agents.agents.requirement.schema import (
    ANSWER_QUESTION_TOOL,
    ANSWER_TOOL_NAME,
    ASK_CLARIFICATION_TOOL,
    ASK_TOOL_NAME,
    SUBMIT_REQUIREMENTS_TOOL,
    SUBMIT_TOOL_NAME,
    AnswerOutput,
    ClarificationRequest,
    RequirementOutput,
)
from jb_one_agents.orchestrator import REMAINING_STAGES_KEY, REMAINING_STAGES_SKIPPED
from jb_one_agents.tools.attachments import AttachmentText, read_attachment_text
from jb_one_agents.tools.documents import write_document
from jb_one_agents.tools.knowledge import knowledge_search
from jb_one_llm import (
    GatewayError,
    GatewayRequest,
    GatewayResponse,
    Message,
    ToolChoice,
    ToolResultBlock,
)
from jb_one_llm.types import ContentBlock, ToolCall

REQUIREMENT_AGENT_CODE = "A02"
GENERATE_MAX_TOKENS = 32_000
MAX_GENERATE_ATTEMPTS = 3
# 同一個任務最多問幾輪；問滿後只給 submit_requirements（強制產出，缺的列進 open_issues）
MAX_CLARIFICATION_ROUNDS = 2
# 檢索知識庫最多取幾個段落（工具上限 8；放進 prompt 的量要在上下文預算內）
KNOWLEDGE_LIMIT = 5
CHECKPOINT_VERSION = 1
_ERROR_DETAIL_LIMIT = 20


@dataclass(frozen=True)
class RequirementContext:
    runtime: AgentRuntime


@dataclass(frozen=True)
class QaReply:
    """純問答的回覆（#64）：`answered` 為 False 表示知識庫查不到，`message` 是固定訊息。"""

    message: str
    answered: bool
    sources: tuple[CitedSource, ...] = ()


class RequirementState(TypedDict, total=False):
    checkpoint: dict[str, Any] | None
    messages: list[ConversationMessage]
    attachments: list[AttachmentInput]
    texts: list[AttachmentText]
    project: ProjectContext
    summary: str | None
    knowledge: list[KnowledgePassage]
    clarifications: list[Clarification]
    clarification: ClarificationRequest
    qa: QaReply
    output: RequirementOutput
    version: int
    documents: list[DocumentRef]
    summary_updated: bool


async def _step(runtime: AgentRuntime, step: str, status: str, **data: Any) -> None:
    await runtime.log("step", step=step, status=status, **data)


# ---- checkpoint（序列化 LangGraph state 中已完成的步驟）----


def _text_to_json(item: AttachmentText) -> dict[str, Any]:
    return {
        "attachment_id": str(item.attachment.id),
        "filename": item.attachment.filename,
        "mime": item.attachment.mime,
        "text": item.text,
        "recognized": item.recognized,
        "note": item.note,
    }


def _clarification_to_json(item: Clarification) -> dict[str, Any]:
    return {
        "questions": list(item.questions),
        "reason": item.reason,
        "message_index": item.message_index,
    }


def _clarifications_from(checkpoint: dict[str, Any] | None) -> list[Clarification]:
    return [
        Clarification(
            questions=tuple(str(q) for q in raw.get("questions", [])),
            reason=str(raw.get("reason") or ""),
            message_index=int(raw.get("message_index") or 0),
        )
        for raw in (checkpoint or {}).get("clarifications", [])
    ]


def build_checkpoint(state: RequirementState) -> dict[str, Any]:
    return {
        "version": CHECKPOINT_VERSION,
        "resume_at": "generate",
        "texts": [_text_to_json(t) for t in state.get("texts", [])],
        "clarifications": [_clarification_to_json(c) for c in state.get("clarifications", [])],
    }


# ---- 節點 ----


def route_start(state: RequirementState) -> str:
    return "resume" if state.get("checkpoint") else "context"


async def _load_inputs(
    rt: AgentRuntime,
) -> tuple[list[ConversationMessage], list[AttachmentInput], ProjectContext]:
    messages = await rt.load_messages()
    attachments = await rt.load_attachments()
    if not any(m.role == "user" and m.content.strip() for m in messages) and not attachments:
        raise AgentError("AI_EMPTY_REQUEST", "對話裡沒有可以分析的需求內容，請先描述想要的系統")
    return messages, attachments, await rt.load_project_context()


async def load_context(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    rt = runtime.context.runtime
    await _step(rt, "context", "started")
    messages, attachments, project = await _load_inputs(rt)
    await _step(
        rt,
        "context",
        "completed",
        messages=len(messages),
        attachments=len(attachments),
        summary=bool(project.summary),
        documents=len(project.documents),
        previous_version=project.previous_version,
    )
    return {
        "messages": messages,
        "attachments": attachments,
        "project": project,
        "summary": project.summary,
        "clarifications": [],
    }


async def recognize_attachments(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    rt = runtime.context.runtime
    await _step(rt, "vision", "started")
    texts = [await read_attachment_text(rt, a) for a in state.get("attachments", [])]
    await _step(rt, "vision", "completed", recognized=sum(1 for t in texts if t.recognized))
    return {"texts": texts}


async def resume_from_checkpoint(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    """等待釐清後接續：附件文字從 checkpoint 還原，只處理回覆時新附上的附件。"""
    rt = runtime.context.runtime
    checkpoint = state.get("checkpoint") or {}
    await _step(rt, "context", "started", resumed=True)
    messages, attachments, project = await _load_inputs(rt)
    saved = {raw.get("attachment_id"): raw for raw in checkpoint.get("texts", [])}
    texts: list[AttachmentText] = []
    new_attachments = 0
    for attachment in attachments:
        raw = saved.get(str(attachment.id))
        if raw is None:
            new_attachments += 1
            texts.append(await read_attachment_text(rt, attachment))
            continue
        texts.append(
            AttachmentText(
                attachment,
                raw.get("text"),
                recognized=bool(raw.get("recognized")),
                note=raw.get("note"),
            )
        )
    clarifications = _clarifications_from(checkpoint)
    await _step(
        rt,
        "context",
        "completed",
        resumed=True,
        messages=len(messages),
        new_attachments=new_attachments,
        clarifications=len(clarifications),
    )
    return {
        "messages": messages,
        "attachments": attachments,
        "texts": texts,
        "project": project,
        "summary": project.summary,
        "clarifications": clarifications,
    }


def _latest_user_message(messages: list[ConversationMessage]) -> str:
    return next(
        (m.content for m in reversed(messages) if m.role == "user" and m.content.strip()), ""
    )


async def retrieve_knowledge(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    """檢索知識庫（#64）：以任務發起者的可見範圍與專案查詢；失敗只記警告，不讓任務失敗。"""
    rt = runtime.context.runtime
    await _step(rt, "retrieve", "started")
    query = build_query(_latest_user_message(state.get("messages", [])), state.get("summary"))
    passages: list[KnowledgePassage] = []
    try:
        passages = await knowledge_search(rt, query, limit=KNOWLEDGE_LIMIT)
    except (GatewayError, KnowledgeSearchError) as exc:
        await rt.log("warning", step="retrieve", reason="knowledge_search_failed", code=exc.code)
    await _step(rt, "retrieve", "completed", hits=len(passages))
    return {"knowledge": passages}


def _validation_summary(exc: ValidationError, tool: str) -> str:
    lines = [
        f"- {'.'.join(str(p) for p in error['loc'])}：{error['msg']}"
        for error in exc.errors()[:_ERROR_DETAIL_LIMIT]
    ]
    return f"提交的內容不完整或格式不符，請修正後重新呼叫 {tool}：\n" + "\n".join(lines)


def _assistant_turn(response: GatewayResponse) -> Message:
    content: list[ContentBlock] = [*response.content]
    return Message(role="assistant", content=content)


def _truncated() -> AgentError:
    return AgentError(
        "AI_OUTPUT_TRUNCATED",
        "需求內容太多，模型回覆在完成前就達到長度上限；請把需求拆成較小的範圍再送出",
    )


def _tool_feedback(calls: list[ToolCall], chosen: ToolCall | None, feedback: str) -> Message:
    """每個 tool_use 都要有對應的 tool_result：選中的那個回饋錯誤原因，其餘提醒用哪個工具。"""
    return Message(
        role="user",
        content=[
            ToolResultBlock(
                tool_use_id=c.id,
                content=feedback
                if chosen is not None and c.id == chosen.id
                else CALL_TOOL_REMINDER,
                is_error=True,
            )
            for c in calls
        ],
    )


def _can_ask(state: RequirementState) -> bool:
    return len(state.get("clarifications", [])) < MAX_CLARIFICATION_ROUNDS


async def _resummarize(
    rt: AgentRuntime, state: RequirementState, assembled: AssembledPrompt
) -> str | None:
    """上下文超過上限：把截掉的舊訊息併進專案摘要（模型呼叫），失敗時沿用舊摘要。"""
    project = state["project"]
    await rt.log(
        "context",
        step="generate",
        action="resummarize",
        dropped_messages=len(assembled.dropped_messages),
        token_estimate=assembled.token_estimate,
        max_tokens=project.limits.max_tokens,
    )
    request = build_summary_request(
        current_summary=state.get("summary"),
        documents=[*project.documents, *project.previous],
        messages=assembled.dropped_messages,
        limits=project.limits,
        note=(
            "上面的對話內容是因為上下文長度限制、這次無法直接交給 AI 的較舊訊息，"
            "請把其中的需求重點併進專案摘要。"
        ),
    )
    try:
        response = await rt.complete(request, step=RESUMMARIZE_STEP)
    except GatewayError as exc:
        await rt.log("warning", step=RESUMMARIZE_STEP, reason="resummarize_failed", code=exc.code)
        return state.get("summary")
    summary, tokens = clean_summary(response.text, project.limits)
    if not summary:
        return state.get("summary")
    await rt.save_project_summary(summary, tokens)
    return summary


async def _assemble(rt: AgentRuntime, state: RequirementState) -> tuple[str, str | None]:
    """組裝 user prompt；超過上限時先截舊訊息，有截（或仍超過）就重摘要再組一次。"""
    project = state["project"]
    reminder = CHOOSE_TOOL_REMINDER if _can_ask(state) else CALL_TOOL_REMINDER

    def build(summary: str | None, chars: int) -> AssembledPrompt:
        return assemble_user_prompt(
            state.get("messages", []),
            state.get("texts", []),
            summary=summary,
            documents=project.documents,
            previous=project.previous,
            clarifications=state.get("clarifications", []),
            knowledge=state.get("knowledge", []),
            limits=project.limits,
            document_chars=chars,
            reminder=reminder,
        )

    summary = state.get("summary")
    assembled = build(summary, MAX_DOCUMENT_CHARS)
    if assembled.needs_resummarize:
        summary = await _resummarize(rt, state, assembled)
        chars = MAX_DOCUMENT_CHARS
        assembled = build(summary, chars)
        while assembled.over_limit and chars > MIN_DOCUMENT_CHARS:
            chars = max(chars // 2, MIN_DOCUMENT_CHARS)
            assembled = build(summary, chars)
    await rt.log(
        "context",
        step="generate",
        token_estimate=assembled.token_estimate,
        messages=assembled.included_messages,
        dropped_messages=len(assembled.dropped_messages),
        over_limit=assembled.over_limit,
    )
    return assembled.text, summary


def _check_answer(output: AnswerOutput, passages: list[KnowledgePassage]) -> QaReply | str:
    """純問答的回答。沒有檢索結果或答不出來 → 固定訊息；有答案必須附有效來源（字串＝退回原因）。"""
    if not passages or not output.answerable:
        return QaReply(f"{NO_KNOWLEDGE_ANSWER}\n\n{NO_KNOWLEDGE_HINT}", answered=False)
    sources, invalid = resolve_sources(passages, output.cited_sources)
    if not output.answer.strip():
        return "answer 不可空白：請依知識庫檢索結果回答，或把 answerable 填 false。"
    if not sources:
        labels = "、".join(f"K{i}" for i in range(1, len(passages) + 1))
        rejected = f"（{'、'.join(invalid)} 不是檢索結果的編號）" if invalid else ""
        return (
            f"cited_sources 沒有有效的來源編號{rejected}。可用的編號：{labels}。"
            "請在 cited_sources 填入實際引用的編號；檢索結果沒有答案時改填 answerable=false。"
        )
    lines = ["", CITATION_HEADING, "", *citation_lines(sources)]
    return QaReply(
        "\n".join([output.answer.strip(), *lines]), answered=True, sources=tuple(sources)
    )


async def _apply_citations(
    rt: AgentRuntime, output: RequirementOutput, passages: list[KnowledgePassage]
) -> tuple[RequirementOutput, list[CitedSource]]:
    """依模型回報的編號對應檢索結果：五份文件末尾換成程式產生的「## 引用來源」，
    `structured.citations` 同步。沒有有效來源時不留任何引用區塊（模型自己寫的也移除）。"""
    sources, invalid = resolve_sources(passages, output.cited_sources)
    if invalid:
        await rt.log(
            "warning", step="generate", reason="invalid_citation", sources=list(invalid)[:10]
        )
    updates: dict[str, Any] = {
        doc: with_citations(output.markdown(doc), sources) for doc in MARKDOWN_DOCUMENTS
    }
    updates["structured"] = output.structured.model_copy(
        update={"citations": citations_of(sources)}
    )
    return output.model_copy(update=updates), sources


async def generate_documents(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    """模型選一個工具：`submit_requirements`（產出文件）或 `ask_clarification`（提問）。

    沒呼叫工具或內容不合格時把原因回給模型再交一次（最多 3 次）；多輪時 assistant 的 content
    （含 thinking 區塊）原樣帶回，每個 tool_use 都要有對應的 tool_result。
    釐清已問滿 `MAX_CLARIFICATION_ROUNDS` 輪時只給 `submit_requirements` 並強制呼叫。
    """
    rt = runtime.context.runtime
    await _step(rt, "generate", "started")
    prompt, summary = await _assemble(rt, state)
    can_ask = _can_ask(state)
    has_previous = bool(state["project"].previous)
    passages = state.get("knowledge", [])
    if can_ask:
        tools = [SUBMIT_REQUIREMENTS_TOOL, ASK_CLARIFICATION_TOOL, ANSWER_QUESTION_TOOL]
        choice = ToolChoice(type="any")
        reminder = CHOOSE_TOOL_REMINDER
    else:
        tools = [SUBMIT_REQUIREMENTS_TOOL]
        choice = ToolChoice(type="tool", name=SUBMIT_TOOL_NAME)
        reminder = CALL_TOOL_REMINDER
    conversation: list[Message] = [Message(role="user", content=prompt)]
    for attempt in range(1, MAX_GENERATE_ATTEMPTS + 1):
        response = await rt.stream_complete(
            GatewayRequest(
                system=SYSTEM_PROMPT,
                messages=conversation,
                tools=tools,
                tool_choice=choice,
                max_tokens=GENERATE_MAX_TOKENS,
            ),
            step="generate",
        )
        truncated = response.stop_reason == "max_tokens"
        calls = response.tool_calls
        submit = next((c for c in calls if c.name == SUBMIT_TOOL_NAME), None)
        ask = answer = None
        if submit is None and can_ask:
            ask = next((c for c in calls if c.name == ASK_TOOL_NAME), None)
            if ask is None:
                answer = next((c for c in calls if c.name == ANSWER_TOOL_NAME), None)
        chosen = submit or ask or answer
        if chosen is None:
            if truncated:
                raise _truncated()
            await rt.log("warning", step="generate", attempt=attempt, reason="no_tool_call")
            conversation.append(_assistant_turn(response))
            conversation.append(
                _tool_feedback(calls, None, "") if calls else Message(role="user", content=reminder)
            )
            continue
        try:
            if ask is not None:
                clarification = ClarificationRequest.model_validate(ask.input)
                await _step(rt, "generate", "completed", attempts=attempt, clarification=True)
                return {"clarification": clarification, "summary": summary}
            if answer is not None:
                checked = _check_answer(AnswerOutput.model_validate(answer.input), passages)
                if isinstance(checked, str):
                    await rt.log(
                        "warning", step="generate", attempt=attempt, reason="invalid_answer"
                    )
                    conversation += [
                        _assistant_turn(response),
                        _tool_feedback(calls, chosen, checked),
                    ]
                    continue
                await _step(rt, "generate", "completed", attempts=attempt, qa=True)
                return {"qa": checked, "summary": summary}
            output = RequirementOutput.model_validate(chosen.input)
        except ValidationError as exc:
            if truncated:
                raise _truncated() from None
            await rt.log(
                "warning",
                step="generate",
                attempt=attempt,
                reason="invalid_output",
                tool=chosen.name,
                errors=len(exc.errors()),
            )
            conversation += [
                _assistant_turn(response),
                _tool_feedback(calls, chosen, _validation_summary(exc, chosen.name)),
            ]
            continue
        if not has_previous and output.mode != "new":
            output = output.model_copy(update={"mode": "new"})
        if output.mode == "revision" and not output.change_summary.strip():
            await rt.log(
                "warning", step="generate", attempt=attempt, reason="missing_change_summary"
            )
            conversation += [
                _assistant_turn(response),
                _tool_feedback(
                    calls,
                    chosen,
                    "mode 為 revision 時 change_summary 必填：請依文件與段落說明這版改了什麼，"
                    "並重新呼叫 submit_requirements 提交完整內容。",
                ),
            ]
            continue
        output, sources = await _apply_citations(rt, output, passages)
        await _step(
            rt, "generate", "completed", attempts=attempt, mode=output.mode, citations=len(sources)
        )
        return {"output": output, "summary": summary}
    raise AgentError(
        "AI_INVALID_OUTPUT",
        f"模型連續 {MAX_GENERATE_ATTEMPTS} 次沒有交出完整的需求文件；"
        "請稍後重試，或把需求描述得更具體",
    )


def route_after_generate(state: RequirementState) -> str:
    if state.get("output") is not None:
        return "documents"
    return "answer" if state.get("qa") is not None else "clarify"


def clarification_message(clarification: ClarificationRequest) -> str:
    lines = ["在產出需求文件之前，有幾個關鍵問題需要你先確認："]
    if clarification.reason.strip():
        lines += ["", clarification.reason.strip()]
    lines.append("")
    lines += [f"{i}. {q}" for i, q in enumerate(clarification.questions, start=1)]
    lines += ["", "請直接在這段對話回覆（可以依編號逐題回答），我會接著完成需求文件。"]
    return "\n".join(lines)


async def ask_user(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    """把問題寫成 Agent 訊息；checkpoint 記下目前的釐清紀錄，等使用者回覆後從 resume 接續。"""
    rt = runtime.context.runtime
    clarification = state["clarification"]
    await rt.post_message(clarification_message(clarification))
    asked = Clarification(
        questions=tuple(clarification.questions),
        reason=clarification.reason,
        message_index=len(state.get("messages", [])) + 1,
    )
    await rt.log("tool", tool=ASK_TOOL_NAME, questions=len(asked.questions))
    return {"clarifications": [*state.get("clarifications", []), asked]}


async def answer_from_knowledge(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    """純問答（#64）：把依知識庫產生的回答（或「知識庫沒有相關文件」）寫成 Agent 訊息，不產文件。"""
    rt = runtime.context.runtime
    qa = state["qa"]
    await rt.post_message(qa.message)
    await rt.log(
        "tool",
        tool=ANSWER_TOOL_NAME,
        answered=qa.answered,
        sources=[
            {"document_id": str(s.passage.document_id), "chunk_id": str(s.passage.chunk_id)}
            for s in qa.sources
        ],
    )
    return {}


def _names(items: list[Any]) -> str:
    return "、".join(str(item.name) for item in items)


def summary_message(
    output: RequirementOutput,
    version: int,
    texts: list[AttachmentText],
    previous_version: int | None = None,
) -> str:
    structured = output.structured
    files = "、".join(DOCUMENT_FILENAMES[t] for t in MARKDOWN_DOCUMENTS)
    if output.mode == "revision":
        since = f"，上一版 v{previous_version}" if previous_version else ""
        first = f"已依你的修改更新需求文件（v{version}{since}）：{files}。"
    else:
        first = f"需求分析完成，已產出 {len(MARKDOWN_DOCUMENTS)} 份文件（v{version}）：{files}。"
    lines = [first]
    if output.mode == "revision" and output.change_summary.strip():
        lines += ["", "這一版改了什麼：", output.change_summary.strip()]
    cited = {c.document_id: c.title for c in structured.citations}
    lines += [
        "",
        f"- 功能模組：{len(structured.modules)} 個（{_names(structured.modules)}）",
        f"- 角色：{len(structured.roles)} 個（{_names(structured.roles)}）",
        f"- 業務流程：{len(structured.processes)} 個",
        f"- 待釐清問題：{len(structured.open_issues)} 個",
        f"- 需求衝突：{len(structured.conflicts)} 個",
    ]
    if cited:
        lines.append(f"- 引用知識庫：{len(cited)} 份文件（{'、'.join(cited.values())}）")
    if structured.open_issues:
        lines += ["", "需要你確認的問題："]
        lines += [f"{i}. {issue.question}" for i, issue in enumerate(structured.open_issues, 1)]
    recognized = [t for t in texts if t.recognized and t.text]
    if recognized:
        lines += ["", "圖片附件辨識結果（摘要）："]
        for item in recognized:
            excerpt = (item.text or "").replace("\n", " ")[:120]
            lines.append(f"- {item.attachment.filename}：{excerpt}")
    lines += ["", "文件在右欄「產出文件」可以點開預覽，舊版本可以在預覽中切換。"]
    return "\n".join(lines)


async def save_documents(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    rt = runtime.context.runtime
    await _step(rt, "documents", "started")
    output = state["output"]
    version = await rt.next_document_version()
    documents = [
        await write_document(rt, doc_type, version=version, content=output.markdown(doc_type))
        for doc_type in MARKDOWN_DOCUMENTS
    ]
    documents.append(
        await write_document(
            rt,
            "structured",
            version=version,
            structured=output.structured.model_dump(mode="json"),
        )
    )
    previous_version = state["project"].previous_version
    await rt.post_message(
        summary_message(output, version, state.get("texts", []), previous_version)
    )
    await _step(rt, "documents", "completed", version=version, documents=len(documents))
    return {"version": version, "documents": documents}


def _new_documents(output: RequirementOutput, refs: list[DocumentRef]) -> list[ContextDocument]:
    structured = output.structured.model_dump(mode="json")
    return [
        ContextDocument(
            id=ref.id,
            document_type=ref.document_type,
            version=ref.version,
            status="draft",
            content=None
            if ref.document_type == "structured"
            else output.markdown(ref.document_type),
            structured=structured if ref.document_type == "structured" else None,
        )
        for ref in refs
    ]


async def update_project_summary(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    """任務成功後以第二次模型呼叫更新專案摘要；失敗只記警告，不影響任務結果。"""
    rt = runtime.context.runtime
    await _step(rt, SUMMARY_STEP, "started")
    project = state["project"]
    fresh = _new_documents(state["output"], state.get("documents", []))
    confirmed = [d for d in project.documents if d.status == "confirmed"]
    request = build_summary_request(
        current_summary=state.get("summary"),
        documents=[*confirmed, *fresh],
        messages=state.get("messages", []),
        limits=project.limits,
        note=f"本次任務剛產出需求文件 v{state.get('version')}，請據此更新摘要。",
    )
    try:
        response = await rt.complete(request, step=SUMMARY_STEP)
    except GatewayError as exc:
        await rt.log("warning", step=SUMMARY_STEP, reason="summary_failed", code=exc.code)
        await _step(rt, SUMMARY_STEP, "completed", updated=False)
        return {"summary_updated": False}
    summary, tokens = clean_summary(response.text, project.limits)
    if summary:
        await rt.save_project_summary(summary, tokens)
    await _step(rt, SUMMARY_STEP, "completed", updated=bool(summary), token_estimate=tokens)
    return {"summary_updated": bool(summary)}


def build_requirement_graph() -> Any:
    builder = StateGraph(RequirementState, context_schema=RequirementContext)
    builder.add_node("context", load_context)
    builder.add_node("vision", recognize_attachments)
    builder.add_node("resume", resume_from_checkpoint)
    builder.add_node("retrieve", retrieve_knowledge)
    builder.add_node("generate", generate_documents)
    builder.add_node("clarify", ask_user)
    builder.add_node("answer", answer_from_knowledge)
    builder.add_node("documents", save_documents)
    builder.add_node(SUMMARY_STEP, update_project_summary)
    builder.add_conditional_edges(START, route_start, ["context", "resume"])
    builder.add_edge("context", "vision")
    builder.add_edge("vision", "retrieve")
    builder.add_edge("resume", "retrieve")
    builder.add_edge("retrieve", "generate")
    builder.add_conditional_edges(
        "generate", route_after_generate, ["clarify", "documents", "answer"]
    )
    builder.add_edge("clarify", END)
    builder.add_edge("answer", END)
    builder.add_edge("documents", SUMMARY_STEP)
    builder.add_edge(SUMMARY_STEP, END)
    return builder.compile()


REQUIREMENT_GRAPH = build_requirement_graph()


async def run_requirement_agent(runtime: AgentRuntime) -> AgentResult:
    checkpoint = await runtime.load_checkpoint()
    initial: RequirementState = {"checkpoint": checkpoint} if checkpoint else {}
    final: RequirementState = await REQUIREMENT_GRAPH.ainvoke(
        initial, context=RequirementContext(runtime=runtime)
    )
    if final.get("output") is None and final.get("qa") is not None:
        qa = final["qa"]
        return AgentResult(
            summary="已依知識庫回答" if qa.answered else NO_KNOWLEDGE_ANSWER,
            data={
                "mode": "qa",
                "answered": qa.answered,
                "citations": [c.model_dump() for c in citations_of(qa.sources)],
                # 純問答沒有需求文件：之後的生成、架構設計與程式碼階段由 worker 改成 skipped，
                # 任務直接成功
                REMAINING_STAGES_KEY: REMAINING_STAGES_SKIPPED,
            },
        )
    if final.get("output") is None:
        clarification = final["clarification"]
        return AgentResult(
            summary="等待使用者回覆釐清問題",
            waiting_user=True,
            data={
                "questions": list(clarification.questions),
                "reason": clarification.reason,
                "checkpoint": build_checkpoint(final),
            },
        )
    output = final["output"]
    structured = output.structured
    version = final["version"]
    return AgentResult(
        summary=f"已產出需求文件 v{version}",
        data={
            "version": version,
            "mode": output.mode,
            "change_summary": output.change_summary.strip() or None,
            "clarification_rounds": len(final.get("clarifications", [])),
            "knowledge_hits": len(final.get("knowledge", [])),
            "citations": [c.model_dump() for c in structured.citations],
            "project_summary_updated": bool(final.get("summary_updated")),
            "documents": [
                {"id": str(d.id), "document_type": d.document_type, "version": d.version}
                for d in final["documents"]
            ],
            "counts": {
                "modules": len(structured.modules),
                "roles": len(structured.roles),
                "processes": len(structured.processes),
                "entities": len(structured.entities),
                "open_issues": len(structured.open_issues),
                "conflicts": len(structured.conflicts),
            },
        },
    )
