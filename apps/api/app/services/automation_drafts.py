"""Workflow Agent 產生的自動化流程草稿（P6-g2，#72）：寫入草稿、綁定外部連線。

**寫入草稿**（`save_agent_drafts`，worker 的 `DbAutomationRuntime` 呼叫）：

- 每條草稿先經平台的驗證：觸發事件型別在 `EVENT_TYPES`、排程的 cron 經 `normalize_cron`、定義經
  `validate_definition`（白名單、剛好一個觸發），而且節點只能是 Agent 編譯得出的型別
  （`COMPILED_NODE_TYPES`：沒有 Code、Webhook、HTTP Request 等）。任何一條不合格整批不寫
  （`AutomationDraftError`）。
- 同 Project、同 `agent_key` 沒有流程 → 新建 `draft`、版本 1、`source='agent'`；
  名稱撞到既有流程時加「（AI）」「（AI 2）」…。
- 已有 → 先把上一次「確認啟用」綁好的連線（`agent_spec.connections[].connection_id`，同 key 同類型）
  套進新定義，再比對：定義或觸發有變才產新版本（舊版本不改）；`agent_spec`、說明一律更新，
  `source_task_id` 只在產新版本時更新。所以 Agent 重新產生同樣的流程不會多一版、也不用重新綁連線。
  **流程啟用中時不改觸發事件型別與 cron**（已在 n8n 跑的版本是照原本的觸發設計的），
  回 `trigger_kept=True` 讓 Agent 在對話說明；新版本也不會自動推送，要「啟用新版本」。
- 一律不啟用、不同步 n8n；寫系統稽核 `automation.flow.create`／`automation.flow.version.create`
  （`details.source="agent"`）。

**綁定外部連線**（「確認啟用」`POST /automation-flows/{id}/confirm`）：Agent 不知道連線 ID，定義裡放
`__JB_ONE_CONNECTION_<KEY>__` 佔位。確認時每個佔位換成一條**啟用中、允許這個 Project、類型相符**的
外部連線：請求有指定就驗證後使用；沒指定而且剛好一條可用就自動用它；沒有或有多條可用 → 409
`AUTOMATION_CONNECTION_REQUIRED`，`details` 列出每個缺的連線與可選的連線（id、名稱）。
還有佔位的流程不能啟用（`ensure_connections_bound`，`POST /activate` 也檢查）。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models import (
    AutomationFlow,
    AutomationFlowVersion,
    ExternalConnection,
    ExternalConnectionProject,
)
from app.schemas.common import ErrorCode
from app.services.audit import system_entry
from app.services.automation_flows import validate_definition
from app.services.automation_schedule import normalize_cron
from app.services.events import EVENT_TYPES, SCHEDULE_TICK
from jb_one_agents.agents.workflow.automation import (
    COMPILED_NODE_TYPES,
    CONNECTION_PLACEHOLDER_RE,
    FlowDraft,
    SavedFlow,
    connection_placeholder,
)

RESOURCE = "automation_flow"
AGENT_SOURCE = "agent"
_NAME_MAX = 200
_NOTE_MAX = 500


class AutomationDraftError(Exception):
    """草稿沒有通過平台驗證（worker 轉成 `AgentError("AI_AUTOMATION_INVALID")`）。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _check_draft(draft: FlowDraft) -> tuple[dict[str, Any], list[str], str | None]:
    """(正規化後的定義, 節點型別, cron)；不合格丟 `AutomationDraftError`。"""
    if draft.trigger_event_type not in EVENT_TYPES:
        raise AutomationDraftError(
            f"「{draft.name}」的觸發事件型別 {draft.trigger_event_type} 不存在"
        )
    try:
        cron = (
            normalize_cron(draft.cron or "") if draft.trigger_event_type == SCHEDULE_TICK else None
        )
        normalized = validate_definition(draft.definition)
    except AppError as exc:
        raise AutomationDraftError(f"「{draft.name}」沒有通過平台驗證：{exc.message}") from None
    outside = sorted(set(normalized.node_types) - COMPILED_NODE_TYPES)
    if outside:
        raise AutomationDraftError(
            f"「{draft.name}」含有 Agent 不能使用的節點：{'、'.join(outside)}"
        )
    if draft.trigger_event_type != SCHEDULE_TICK and draft.cron:
        raise AutomationDraftError(f"「{draft.name}」不是排程觸發，不能設定 cron")
    return normalized.definition, normalized.node_types, cron


async def _free_name(session: AsyncSession, project_id: uuid.UUID, wanted: str) -> str:
    taken = set(
        await session.scalars(
            select(AutomationFlow.name).where(AutomationFlow.project_id == project_id)
        )
    )
    base = wanted[: _NAME_MAX - 8]
    if wanted not in taken:
        return wanted
    candidate, n = f"{base}（AI）", 2
    while candidate in taken:
        candidate, n = f"{base}（AI {n}）", n + 1
    return candidate


def _bindings(old_spec: Mapping[str, Any] | None, new_spec: Mapping[str, Any]) -> dict[str, str]:
    """上一版綁好、這一版仍以同 key 同類型宣告的連線：key → 連線 ID。"""
    wanted = {
        str(n.get("key")): str(n.get("type"))
        for n in new_spec.get("connections") or []
        if isinstance(n, Mapping)
    }
    return {
        str(n["key"]): str(n["connection_id"])
        for n in (old_spec or {}).get("connections") or []
        if isinstance(n, Mapping)
        and n.get("connection_id")
        and wanted.get(str(n.get("key"))) == str(n.get("type"))
    }


def with_bindings(spec: Mapping[str, Any], bindings: Mapping[str, str]) -> dict[str, Any]:
    """在規格的 `connections` 記下綁定的連線 ID（給下一次修改沿用）。"""
    return {
        **spec,
        "connections": [
            {**n, "connection_id": bindings[str(n.get("key"))]}
            if isinstance(n, Mapping) and str(n.get("key")) in bindings
            else n
            for n in spec.get("connections") or []
        ],
    }


def apply_bindings(value: Any, bindings: Mapping[str, str]) -> Any:
    """把定義裡的連線佔位換成連線 ID（遞迴、回新物件）。"""
    if isinstance(value, str):
        for key, connection_id in bindings.items():
            value = value.replace(connection_placeholder(key), connection_id)
        return value
    if isinstance(value, Mapping):
        return {k: apply_bindings(v, bindings) for k, v in value.items()}
    if isinstance(value, list):
        return [apply_bindings(v, bindings) for v in value]
    return value


async def save_agent_drafts(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    drafts: Sequence[FlowDraft],
    created_by: uuid.UUID | None,
    source_task_id: uuid.UUID | None,
) -> list[SavedFlow]:
    """寫入（不 commit）Agent 的流程草稿；見模組說明。"""
    checked = [(draft, *_check_draft(draft)) for draft in drafts]
    saved: list[SavedFlow] = []
    for draft, definition, node_types, cron in checked:
        flow = await session.scalar(
            select(AutomationFlow)
            .where(AutomationFlow.project_id == project_id, AutomationFlow.agent_key == draft.key)
            .with_for_update()
        )
        note = draft.note[:_NOTE_MAX]
        if flow is None:
            flow = AutomationFlow(
                id=uuid.uuid4(),
                project_id=project_id,
                name=await _free_name(session, project_id, draft.name[:_NAME_MAX]),
                description=draft.description,
                trigger_event_type=draft.trigger_event_type,
                cron=cron,
                status="draft",
                source=AGENT_SOURCE,
                current_version=1,
                created_by=created_by,
                source_task_id=source_task_id,
                agent_key=draft.key,
                agent_spec=dict(draft.spec),
            )
            session.add(flow)
            await session.flush()
            session.add(
                AutomationFlowVersion(
                    flow_id=flow.id,
                    version=1,
                    definition=definition,
                    node_types=node_types,
                    note=note,
                    created_by=created_by,
                )
            )
            session.add(
                system_entry(
                    "automation.flow.create",
                    RESOURCE,
                    flow.id,
                    {
                        "project_id": str(project_id),
                        "name": flow.name,
                        "trigger_event_type": flow.trigger_event_type,
                        "cron": flow.cron,
                        "node_types": node_types,
                        "source": AGENT_SOURCE,
                        "source_task_id": None if source_task_id is None else str(source_task_id),
                    },
                )
            )
            saved.append(SavedFlow(flow.id, draft.key, flow.name, 1, "created", "draft"))
            continue

        bindings = _bindings(flow.agent_spec, draft.spec)
        spec = with_bindings(draft.spec, bindings)
        definition = apply_bindings(definition, bindings)
        current = await session.scalar(
            select(AutomationFlowVersion.definition).where(
                AutomationFlowVersion.flow_id == flow.id,
                AutomationFlowVersion.version == flow.current_version,
            )
        )
        trigger_changed = (flow.trigger_event_type, flow.cron) != (draft.trigger_event_type, cron)
        trigger_kept = trigger_changed and flow.status == "active"
        if trigger_changed and not trigger_kept:
            flow.trigger_event_type, flow.cron = draft.trigger_event_type, cron
        changed = current != definition or (trigger_changed and not trigger_kept)
        if changed:
            flow.current_version += 1
            session.add(
                AutomationFlowVersion(
                    flow_id=flow.id,
                    version=flow.current_version,
                    definition=definition,
                    node_types=node_types,
                    note=note,
                    created_by=created_by,
                )
            )
            session.add(
                system_entry(
                    "automation.flow.version.create",
                    RESOURCE,
                    flow.id,
                    {
                        "version": flow.current_version,
                        "node_count": len(definition["nodes"]),
                        "source": AGENT_SOURCE,
                        "source_task_id": None if source_task_id is None else str(source_task_id),
                        "trigger_kept": trigger_kept,
                    },
                )
            )
        flow.description = draft.description
        flow.agent_spec = spec
        if source_task_id is not None and changed:
            flow.source_task_id = source_task_id
        if draft.name != flow.name and draft.name[:_NAME_MAX] not in set(
            await session.scalars(
                select(AutomationFlow.name).where(
                    AutomationFlow.project_id == project_id, AutomationFlow.id != flow.id
                )
            )
        ):
            flow.name = draft.name[:_NAME_MAX]
        saved.append(
            SavedFlow(
                flow.id,
                draft.key,
                flow.name,
                flow.current_version,
                "updated" if changed else "unchanged",
                flow.status,
                trigger_kept=trigger_kept,
            )
        )
    await session.flush()
    return saved


# ---- 外部連線的佔位 ----


@dataclass(frozen=True)
class ConnectionNeed:
    key: str
    type: str | None
    purpose: str


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [s for item in value.values() for s in _strings(item)]
    if isinstance(value, list):
        return [s for item in value for s in _strings(item)]
    return []


def pending_connection_keys(definition: Mapping[str, Any]) -> list[str]:
    """定義裡還沒換掉的連線佔位（連線 key，小寫、依出現順序去重）。"""
    keys: dict[str, None] = {}
    for text in _strings(definition.get("nodes")):
        for match in CONNECTION_PLACEHOLDER_RE.finditer(text):
            keys[match.group(1).lower()] = None
    return list(keys)


def _needs(flow: AutomationFlow, keys: Sequence[str]) -> list[ConnectionNeed]:
    declared = {
        str(n.get("key")): n
        for n in (flow.agent_spec or {}).get("connections") or []
        if isinstance(n, Mapping)
    }
    return [
        ConnectionNeed(
            key,
            str(declared[key]["type"]) if key in declared else None,
            str(declared.get(key, {}).get("purpose") or key),
        )
        for key in keys
    ]


async def _candidates(
    session: AsyncSession, project_id: uuid.UUID, type_: str | None
) -> list[ExternalConnection]:
    stmt = (
        select(ExternalConnection)
        .join(
            ExternalConnectionProject,
            ExternalConnectionProject.connection_id == ExternalConnection.id,
        )
        .where(
            ExternalConnectionProject.project_id == project_id,
            ExternalConnection.status == "active",
            ExternalConnection.type != "database",
        )
        .order_by(ExternalConnection.name)
    )
    if type_ is not None:
        stmt = stmt.where(ExternalConnection.type == type_)
    return list(await session.scalars(stmt))


def _required(details: list[dict[str, Any]]) -> AppError:
    names = "、".join(str(d["purpose"]) for d in details)
    return AppError(
        409,
        ErrorCode.AUTOMATION_CONNECTION_REQUIRED,
        f"這條流程還需要選擇外部連線（{names}）；沒有可用的連線請 IT Admin 在"
        "「自動化中心 › API 整合」建立並允許這個專案",
        details=details,
    )


def _detail(need: ConnectionNeed, candidates: list[ExternalConnection]) -> dict[str, Any]:
    return {
        "key": need.key,
        "type": need.type,
        "purpose": need.purpose,
        "candidates": [{"id": str(c.id), "name": c.name} for c in candidates],
    }


async def ensure_connections_bound(
    session: AsyncSession, flow: AutomationFlow, definition: Mapping[str, Any]
) -> None:
    """還有連線佔位就丟 409 `AUTOMATION_CONNECTION_REQUIRED`（`POST /activate` 用）。"""
    keys = pending_connection_keys(definition)
    if not keys:
        return
    details = [
        _detail(need, await _candidates(session, flow.project_id, need.type))
        for need in _needs(flow, keys)
    ]
    raise _required(details)


async def bind_connections(
    session: AsyncSession,
    flow: AutomationFlow,
    definition: Mapping[str, Any],
    chosen: Mapping[str, uuid.UUID],
) -> tuple[dict[str, Any], dict[str, str]] | None:
    """把連線佔位換成實際的連線 ID；沒有佔位回 None。回 (新定義, {key: 連線 ID})。

    指定的連線不可用（不存在、停用、類型不符、沒允許這個 Project）回 422；缺的連線回 409。
    """
    keys = pending_connection_keys(definition)
    if not keys:
        return None
    unknown = sorted(set(chosen) - set(keys))
    if unknown:
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            f"這條流程沒有這些連線：{'、'.join(unknown)}",
            details=[{"key": key} for key in unknown],
        )
    bound: dict[str, str] = {}
    missing: list[dict[str, Any]] = []
    for need in _needs(flow, keys):
        candidates = await _candidates(session, flow.project_id, need.type)
        wanted = chosen.get(need.key)
        if wanted is not None:
            if wanted not in {c.id for c in candidates}:
                raise AppError(
                    422,
                    ErrorCode.VALIDATION_ERROR,
                    f"「{need.purpose}」不能用這條連線：要是啟用中、類型相符、允許這個專案的連線",
                    details=[_detail(need, candidates)],
                )
            bound[need.key] = str(wanted)
        elif len(candidates) == 1:
            bound[need.key] = str(candidates[0].id)
        else:
            missing.append(_detail(need, candidates))
    if missing:
        raise _required(missing)

    return apply_bindings(dict(definition), bound), bound
