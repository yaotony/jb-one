"""`automation` 階段的 `AutomationRuntime`（jb_one_agents 的 port）資料庫實作（P6-g2，#72）。

在 `DbAgentRuntime` 之上加：

- `load_automation_inputs`：這次需求分析已確認的文件（同 Metadata 階段）、這次 `app_release` 部署的
  版本的 DSL（子任務 `result.app_version_id`；沒有就用應用目前的測試版本）、平台登記的事件型別、
  這個專案先前由 Agent 產生的流程（`automation_flows.source='agent'`，含上一次的規格）、
  本對話最新一則使用者訊息。沒有任何應用資料列。
- `save_flow_drafts`：經 `app.services.automation_drafts.save_agent_drafts` 在同一個交易寫入草稿
  （新流程 draft v1；同 key 產新版本），**不啟用、不同步 n8n**；沒通過平台驗證丟
  `AgentError("AI_AUTOMATION_INVALID")`。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select

from app.models import AgentTask, AppVersion, AutomationFlow, Message
from app.services import project_context as contexts
from app.services.automation_drafts import (
    AGENT_SOURCE,
    AutomationDraftError,
    save_agent_drafts,
)
from app.services.events import EVENT_LABELS, EVENT_TYPES
from jb_one_agents.agents import AgentError
from jb_one_agents.agents.workflow.automation import (
    AutomationInputs,
    ExistingAgentFlow,
    FlowDraft,
    SavedFlow,
)
from jb_one_agents.orchestrator import RELEASE_STAGE_KEY
from jb_one_worker.agent_runtime import DbAgentRuntime

AUTOMATION_INVALID = "AI_AUTOMATION_INVALID"
LATEST_REQUEST_CHARS = 2000


class DbAutomationRuntime(DbAgentRuntime):
    async def _release_version(self, session: Any) -> AppVersion | None:
        """這次 `app_release` 建立的版本；沒有（舊任務樹或重跑）就用應用目前的測試版本。"""
        release = await session.scalar(
            select(AgentTask).where(
                AgentTask.parent_task_id == self._task.parent_task_id,
                AgentTask.stage == RELEASE_STAGE_KEY,
                AgentTask.status == "succeeded",
            )
        )
        version_id = ((release.result if release is not None else None) or {}).get("app_version_id")
        if version_id:
            version: AppVersion | None = await session.get(AppVersion, uuid.UUID(str(version_id)))
            if version is not None:
                return version
        application = await self._application(session)
        if application.test_version_id is None:
            return None
        found: AppVersion | None = await session.get(AppVersion, application.test_version_id)
        return found

    async def load_automation_inputs(self) -> AutomationInputs:
        async with self._res.session_factory() as session:
            application = await self._application(session)
            specs = await self._gate_documents(session)
            version = await self._release_version(session)
            if version is None:
                raise AgentError(
                    "APP_NOT_DEPLOYED",
                    "找不到這次產生的應用版本，請重新執行這個任務",
                )
            record = await contexts.get_project_context(session, self._task.project_id)
            flows = list(
                await session.scalars(
                    select(AutomationFlow)
                    .where(
                        AutomationFlow.project_id == self._task.project_id,
                        AutomationFlow.source == AGENT_SOURCE,
                        AutomationFlow.agent_key.is_not(None),
                    )
                    .order_by(AutomationFlow.created_at)
                )
            )
            latest = await session.scalar(
                select(Message.content)
                .where(
                    Message.conversation_id == self._task.conversation_id,
                    Message.role == "user",
                )
                .order_by(Message.created_at.desc())
                .limit(1)
            )
            inputs = AutomationInputs(
                app_code=application.code,
                app_name=application.name,
                project_summary=record.summary if record is not None and record.summary else None,
                documents=tuple(
                    contexts.to_context_document(s)
                    for s in sorted(specs, key=lambda s: s.document_type)
                    if s.document_type != "structured"
                ),
                structured=next(
                    (s.structured for s in specs if s.document_type == "structured"), None
                ),
                dsl=dict(version.dsl),
                app_version=version.version,
                event_types=tuple((code, EVENT_LABELS.get(code, code)) for code in EVENT_TYPES),
                existing_flows=tuple(
                    ExistingAgentFlow(
                        id=flow.id,
                        key=str(flow.agent_key),
                        name=flow.name,
                        status=flow.status,
                        current_version=flow.current_version,
                        active_version=flow.active_version,
                        spec=dict(flow.agent_spec) if flow.agent_spec else None,
                    )
                    for flow in flows
                ),
                latest_request=(latest or "")[:LATEST_REQUEST_CHARS] or None,
            )
        await self.log(
            "context",
            step="automation_inputs",
            documents=len(inputs.documents),
            app_version=inputs.app_version,
            existing_flows=len(inputs.existing_flows),
        )
        return inputs

    async def save_flow_drafts(self, drafts: Sequence[FlowDraft]) -> list[SavedFlow]:
        await self._check_cancelled()
        async with self._res.session_factory() as session:
            try:
                saved = await save_agent_drafts(
                    session,
                    project_id=self._task.project_id,
                    drafts=drafts,
                    created_by=self._task.created_by,
                    source_task_id=self._task.parent_task_id,
                )
            except AutomationDraftError as exc:
                await session.rollback()
                raise AgentError(AUTOMATION_INVALID, exc.message) from None
            await session.commit()
        return saved


__all__ = ["DbAutomationRuntime"]
