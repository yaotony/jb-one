"""Maintenance Agent（A12）的 LangGraph 流程（#57）。

    START → context（讀異常紀錄、白名單動作、總開關）
          → collect（固定的唯讀查詢：該服務的錯誤日誌、up 指標、相關任務、部署紀錄）
          → diagnose（模型可呼叫四個唯讀工具補查，最後一定要 submit_diagnosis）
          → report（診斷寫進異常紀錄與時間軸）
          ├─ decision＝remediate、總開關開、有白名單動作 → remediate（execute_remediation）→ END
          └─ 其他 → END（worker 把異常轉 waiting_human）

- 一筆異常最多自動執行一個白名單動作（recommended_actions 第一個有 action_code 的）。
- 白名單、啟用、每小時上限、前置檢查、驗證、稽核都在 runtime 另一側（apps/api
  `app.services.remediation`），Agent 不能繞過；模型拿不到 `execute_remediation`，只能建議。
- Token 預算、逾時、取消由 runtime 與 worker 處理（Phase 2 任務機制）：預算用完時
  `complete` 丟 `BudgetExceededError`，worker 以「診斷未完成」結案。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import ValidationError

from jb_one_agents.agents.base import AgentError
from jb_one_agents.agents.maintenance.base import (
    ActionInfo,
    ActionOutcome,
    IncidentContext,
    MaintenanceRuntime,
    SourceUnavailableError,
)
from jb_one_agents.agents.maintenance.prompt import (
    CALL_SUBMIT_REMINDER,
    FINAL_ROUND_REMINDER,
    SYSTEM_PROMPT,
    build_user_prompt,
)
from jb_one_agents.agents.maintenance.schema import (
    CATEGORY_LABELS,
    DECISION_LABELS,
    SUBMIT_DIAGNOSIS_TOOL,
    SUBMIT_DIAGNOSIS_TOOL_NAME,
    AutoRemediation,
    DiagnosisSubmission,
    MaintenanceReport,
    report_dict,
)
from jb_one_agents.tools.ops import (
    LOG_LINE_CHARS,
    READ_ONLY_TOOL_DEFINITIONS,
    READ_ONLY_TOOL_RUNNERS,
    ToolInputError,
)
from jb_one_llm import GatewayRequest, GatewayResponse, Message, ToolChoice, ToolResultBlock
from jb_one_llm.types import ContentBlock, ToolCall

MAINTENANCE_AGENT_CODE = "A12"
DIAGNOSE_MAX_TOKENS = 8_000
# 模型回合上限（含最後一回合只給 submit_diagnosis）；每回合最多執行幾個唯讀查詢
MAX_ROUNDS = 6
MAX_TOOL_CALLS_PER_ROUND = 4
MAX_INVALID_SUBMISSIONS = 3
COLLECT_LOG_LINES = 30
COLLECT_LOG_MINUTES = 30
_TRUNCATED = "…（已截斷）"
_RESULT_CHARS = 12_000


@dataclass(frozen=True)
class MaintenanceContext:
    runtime: MaintenanceRuntime


class MaintenanceState(TypedDict, total=False):
    incident: IncidentContext
    actions: list[ActionInfo]
    auto_enabled: bool
    evidence: list[tuple[str, str]]
    submission: DiagnosisSubmission
    report: MaintenanceReport
    outcome: ActionOutcome | None
    queries: int


@dataclass(frozen=True)
class MaintenanceResult:
    """Agent 結束的摘要（寫進 `agent_tasks.result`）。"""

    summary: str
    data: dict[str, Any]


async def _step(rt: MaintenanceRuntime, step: str, status: str, **data: Any) -> None:
    await rt.log("step", step=step, status=status, **data)


def _clip(text: str, limit: int = _RESULT_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + _TRUNCATED


# ---- 節點 ----


async def load_context(
    state: MaintenanceState, runtime: Runtime[MaintenanceContext]
) -> MaintenanceState:
    rt = runtime.context.runtime
    await _step(rt, "context", "started")
    incident = await rt.load_incident()
    actions = await rt.available_actions()
    auto_enabled = await rt.auto_remediation_enabled()
    await _step(
        rt,
        "context",
        "completed",
        incident_id=str(incident.id),
        rule_code=incident.rule_code,
        actions=len(actions),
        auto_remediation_enabled=auto_enabled,
    )
    return {"incident": incident, "actions": actions, "auto_enabled": auto_enabled, "queries": 0}


async def _safe(rt: MaintenanceRuntime, title: str, call: Any) -> tuple[str, str]:
    try:
        return title, await call
    except SourceUnavailableError as exc:
        await rt.log("warning", step="collect", source=title, reason=str(exc))
        return title, f"（查詢失敗：{exc}）"


async def _collect_logs(rt: MaintenanceRuntime, incident: IncidentContext) -> str:
    assert incident.service is not None  # noqa: S101 - 呼叫端已檢查
    end = datetime.now(UTC)
    start = min(incident.last_seen, end) - timedelta(minutes=COLLECT_LOG_MINUTES)
    start = max(start, end - timedelta(hours=6))
    lines = await rt.query_logs(
        service=incident.service,
        contains=None,
        level="error",
        start=start,
        end=end,
        limit=COLLECT_LOG_LINES,
    )
    if not lines:
        return "（這段時間沒有 error 等級的日誌）"
    return "\n".join(
        f"{line.at.isoformat()} [{line.level or '-'}] {_clip(line.line, LOG_LINE_CHARS)}"
        for line in lines
    )


async def _collect_metric(rt: MaintenanceRuntime, promql: str) -> str:
    points = await rt.query_metrics(promql)
    if not points:
        return f"`{promql}`：沒有資料"
    return "\n".join(f"`{promql}` {p.labels} = {p.value:g}" for p in points[:20])


def _related_task(incident: IncidentContext) -> tuple[Any, str | None]:
    task_id = incident.details.get("task_id")
    agent_code = incident.details.get("agent_code")
    if incident.rule_code == "agent_consecutive_failures":
        agent_code = agent_code or incident.target
    return task_id, agent_code if isinstance(agent_code, str) else None


async def _collect_tasks(rt: MaintenanceRuntime, incident: IncidentContext) -> str | None:
    raw_id, agent_code = _related_task(incident)
    task_id = None
    if isinstance(raw_id, str):
        try:
            task_id = uuid.UUID(raw_id)
        except ValueError:
            task_id = None
    if task_id is None and agent_code is None:
        return None
    records = await rt.query_task_records(task_id=task_id, agent_code=agent_code, limit=5)
    if not records:
        return "（找不到相關任務）"
    rows = []
    for record in records:
        error = f"；錯誤 {record.error_code}：{record.error_message}" if record.error_code else ""
        rows.append(
            f"- {record.id}（{record.agent_code}／{record.task_type}）狀態 {record.status}，"
            f"重試 {record.retry_count}/{record.max_retries}，逾時 {record.timeout_seconds} 秒，"
            f"開始 {record.started_at}{error}；執行 {len(record.executions)} 次"
        )
    return "\n".join(rows)


async def collect_evidence(
    state: MaintenanceState, runtime: Runtime[MaintenanceContext]
) -> MaintenanceState:
    """固定的第一輪唯讀查詢；任何來源查不到只記一筆，不擋診斷（監控停掉不影響平台）。"""
    rt = runtime.context.runtime
    incident = state["incident"]
    await _step(rt, "collect", "started")
    evidence: list[tuple[str, str]] = []
    if incident.service:
        evidence.append(
            await _safe(rt, f"{incident.service} 的 error 日誌", _collect_logs(rt, incident))
        )
        evidence.append(
            await _safe(
                rt,
                f"{incident.service} 的 up 指標",
                _collect_metric(rt, f'up{{job="{incident.service}"}}'),
            )
        )
    try:
        tasks = await _collect_tasks(rt, incident)
    except SourceUnavailableError as exc:
        tasks = f"（查詢失敗：{exc}）"
    if tasks is not None:
        evidence.append(("相關 Agent 任務", tasks))
    try:
        deployments = await rt.query_deployments(
            service=incident.service,
            application_id=None
            if incident.application_id is None
            else str(incident.application_id),
            limit=5,
        )
        evidence.append(
            (
                "最近的部署",
                "\n".join(
                    f"- {d.deployed_at} {d.version}（{d.environment}，{d.status}）"
                    for d in deployments
                )
                or "（沒有部署紀錄；部署功能上線前一律為空）",
            )
        )
    except SourceUnavailableError as exc:
        evidence.append(("最近的部署", f"（查詢失敗：{exc}）"))
    await _step(rt, "collect", "completed", sources=len(evidence))
    return {"evidence": evidence}


def _assistant_turn(response: GatewayResponse) -> Message:
    content: list[ContentBlock] = [*response.content]
    return Message(role="assistant", content=content)


def _validation_feedback(exc: ValidationError | ValueError) -> str:
    if isinstance(exc, ValidationError):
        lines = [
            f"- {'.'.join(str(p) for p in e['loc']) or '輸入'}：{e['msg']}"
            for e in exc.errors()[:15]
        ]
        detail = "\n".join(lines)
    else:
        detail = f"- {exc}"
    return f"提交的診斷不完整或格式不符，請修正後重新呼叫 {SUBMIT_DIAGNOSIS_TOOL_NAME}：\n{detail}"


def _check_actions(submission: DiagnosisSubmission, actions: list[ActionInfo]) -> None:
    codes = {a.code for a in actions}
    unknown = sorted(
        {a.action_code for a in submission.recommended_actions if a.action_code} - codes
    )
    if unknown:
        raise ValueError(
            f"action_code {', '.join(unknown)} 不在白名單裡；只能用 {', '.join(sorted(codes))}，"
            "其他處置請寫成 manual_steps"
        )


async def _run_read_tool(rt: MaintenanceRuntime, call: ToolCall) -> ToolResultBlock:
    runner = READ_ONLY_TOOL_RUNNERS.get(call.name)
    if runner is None:
        return ToolResultBlock(
            tool_use_id=call.id, content=f"沒有 {call.name} 這個工具", is_error=True
        )
    try:
        result = await runner(rt, dict(call.input))
    except ToolInputError as exc:
        await rt.log("tool", tool=call.name, ok=False, reason="invalid_input")
        return ToolResultBlock(tool_use_id=call.id, content=str(exc), is_error=True)
    except SourceUnavailableError as exc:
        await rt.log("tool", tool=call.name, ok=False, reason="unavailable")
        return ToolResultBlock(
            tool_use_id=call.id, content=f"資料來源暫時無法取得：{exc}", is_error=True
        )
    await rt.log("tool", tool=call.name, ok=True, count=result.count)
    return ToolResultBlock(tool_use_id=call.id, content=_clip(result.text))


async def diagnose(
    state: MaintenanceState, runtime: Runtime[MaintenanceContext]
) -> MaintenanceState:
    rt = runtime.context.runtime
    await _step(rt, "diagnose", "started")
    prompt = build_user_prompt(
        state["incident"],
        state.get("evidence", []),
        state.get("actions", []),
        auto_enabled=bool(state.get("auto_enabled")),
    )
    conversation: list[Message] = [Message(role="user", content=prompt)]
    invalid = 0
    queries = 0
    for round_no in range(1, MAX_ROUNDS + 1):
        final = round_no == MAX_ROUNDS
        tools = (
            [SUBMIT_DIAGNOSIS_TOOL]
            if final
            else [*READ_ONLY_TOOL_DEFINITIONS, SUBMIT_DIAGNOSIS_TOOL]
        )
        choice = (
            ToolChoice(type="tool", name=SUBMIT_DIAGNOSIS_TOOL_NAME)
            if final
            else ToolChoice(type="any")
        )
        response = await rt.complete(
            GatewayRequest(
                system=SYSTEM_PROMPT,
                messages=conversation,
                tools=tools,
                tool_choice=choice,
                max_tokens=DIAGNOSE_MAX_TOKENS,
            ),
            step="diagnose",
        )
        calls = response.tool_calls
        submit = next((c for c in calls if c.name == SUBMIT_DIAGNOSIS_TOOL_NAME), None)
        if submit is not None:
            try:
                submission = DiagnosisSubmission.model_validate(submit.input)
                _check_actions(submission, state.get("actions", []))
            except (ValidationError, ValueError) as exc:
                invalid += 1
                await rt.log("warning", step="diagnose", round=round_no, reason="invalid_output")
                if invalid >= MAX_INVALID_SUBMISSIONS:
                    break
                conversation += [
                    _assistant_turn(response),
                    Message(
                        role="user",
                        content=[
                            ToolResultBlock(
                                tool_use_id=c.id,
                                content=_validation_feedback(exc)
                                if c.id == submit.id
                                else "這次只處理 submit_diagnosis，請修正後重新提交。",
                                is_error=True,
                            )
                            for c in calls
                        ],
                    ),
                ]
                continue
            await _step(
                rt,
                "diagnose",
                "completed",
                rounds=round_no,
                queries=queries,
                decision=submission.decision,
                category=submission.diagnosis.category,
            )
            return {"submission": submission, "queries": queries}
        if not calls:
            await rt.log("warning", step="diagnose", round=round_no, reason="no_tool_call")
            conversation += [
                _assistant_turn(response),
                Message(role="user", content=CALL_SUBMIT_REMINDER),
            ]
            continue
        results: list[ToolResultBlock] = []
        for index, call in enumerate(calls):
            if index >= MAX_TOOL_CALLS_PER_ROUND:
                results.append(
                    ToolResultBlock(
                        tool_use_id=call.id,
                        content=f"每回合最多 {MAX_TOOL_CALLS_PER_ROUND} 個查詢，這個沒有執行",
                        is_error=True,
                    )
                )
                continue
            queries += 1
            results.append(await _run_read_tool(rt, call))
        if round_no + 1 == MAX_ROUNDS:
            results_content: list[ContentBlock] = [*results]
            conversation += [
                _assistant_turn(response),
                Message(role="user", content=results_content),
                Message(role="assistant", content="了解，我會直接提交診斷。"),
                Message(role="user", content=FINAL_ROUND_REMINDER),
            ]
        else:
            conversation += [_assistant_turn(response), Message(role="user", content=[*results])]
    raise AgentError(
        "AI_INVALID_OUTPUT",
        "Maintenance Agent 沒有交出完整的診斷結論；請稍後重新診斷，或交人工處理",
    )


def _auto_remediation(state: MaintenanceState) -> AutoRemediation:
    submission = state["submission"]
    if submission.decision != "remediate":
        return "not_applicable"
    return "executed" if state.get("auto_enabled") else "paused"


async def report(state: MaintenanceState, runtime: Runtime[MaintenanceContext]) -> MaintenanceState:
    rt = runtime.context.runtime
    await _step(rt, "report", "started")
    submission = state["submission"]
    built = MaintenanceReport(
        status="completed",
        updated_at=datetime.now(UTC).isoformat(),
        diagnosis=submission.diagnosis,
        decision=submission.decision,
        needs_data_reason=submission.needs_data_reason
        if submission.decision == "needs_data"
        else None,
        recommended_actions=submission.recommended_actions,
        auto_remediation=_auto_remediation(state),
    )
    await rt.report_diagnosis(report_dict(built))
    await _step(rt, "report", "completed", decision=submission.decision)
    return {"report": built, "outcome": None}


def route_after_report(state: MaintenanceState) -> str:
    submission = state["submission"]
    if submission.decision != "remediate" or not state.get("auto_enabled"):
        return END
    return "remediate" if any(a.action_code for a in submission.recommended_actions) else END


async def remediate(
    state: MaintenanceState, runtime: Runtime[MaintenanceContext]
) -> MaintenanceState:
    """執行第一個建議的白名單動作（只此一個）；白名單、上限、驗證由 runtime 另一側判斷。"""
    rt = runtime.context.runtime
    submission = state["submission"]
    action = next(a for a in submission.recommended_actions if a.action_code)
    assert action.action_code is not None  # noqa: S101
    suggested = next(
        (a.suggested_target for a in state.get("actions", []) if a.code == action.action_code),
        None,
    )
    target = action.target or suggested or ""
    await _step(rt, "remediate", "started", action_code=action.action_code, target=target)
    outcome = await rt.execute_action(action.action_code, target, action.reason)
    await rt.log(
        "tool",
        tool="execute_remediation",
        action_code=outcome.action_code,
        target=outcome.target,
        status=outcome.status,
    )
    await _step(rt, "remediate", "completed", action_status=outcome.status)
    return {"outcome": outcome}


def build_maintenance_graph() -> Any:
    builder = StateGraph(MaintenanceState, context_schema=MaintenanceContext)
    builder.add_node("context", load_context)
    builder.add_node("collect", collect_evidence)
    builder.add_node("diagnose", diagnose)
    builder.add_node("report", report)
    builder.add_node("remediate", remediate)
    builder.add_edge(START, "context")
    builder.add_edge("context", "collect")
    builder.add_edge("collect", "diagnose")
    builder.add_edge("diagnose", "report")
    builder.add_conditional_edges("report", route_after_report, ["remediate", END])
    builder.add_edge("remediate", END)
    return builder.compile()


MAINTENANCE_GRAPH = build_maintenance_graph()


def conclusion_text(submission: DiagnosisSubmission) -> str:
    diagnosis = submission.diagnosis
    category = CATEGORY_LABELS.get(diagnosis.category, diagnosis.category)
    decision = DECISION_LABELS.get(submission.decision, submission.decision)
    return f"［{category}］{diagnosis.summary}（{decision}，信心 {diagnosis.confidence:.0%}）"


async def run_maintenance_agent(runtime: MaintenanceRuntime) -> MaintenanceResult:
    final: MaintenanceState = await MAINTENANCE_GRAPH.ainvoke(
        {}, context=MaintenanceContext(runtime=runtime)
    )
    submission = final["submission"]
    built = final["report"]
    outcome = final.get("outcome")
    executed = None
    if outcome is not None:
        executed = {
            "remediation_id": None
            if outcome.remediation_id is None
            else str(outcome.remediation_id),
            "action_code": outcome.action_code,
            "target": outcome.target,
            "status": outcome.status,
            "summary": outcome.summary,
            "incident_status": outcome.incident_status,
        }
    return MaintenanceResult(
        summary=conclusion_text(submission),
        data={
            "incident_id": str(final["incident"].id),
            "decision": submission.decision,
            "category": submission.diagnosis.category,
            "confidence": submission.diagnosis.confidence,
            "diagnosis_summary": submission.diagnosis.summary,
            "auto_remediation": built.auto_remediation,
            "queries": final.get("queries", 0),
            "executed_action": executed,
        },
    )
