"""Agent 管理：調整執行設定、啟用／停用、最近 7 日成本（ADR-0005）。

- 只有已實作（`implemented`）的 Agent 可調整與啟用；其他回 409。
- 模型只能是 Anthropic 允許清單（`ANTHROPIC_PRICES_JSON` 的模型名稱）裡的值，否則 422。
- 平台邏輯的 Agent（`platform_logic`，P5-c #74 的 A10 起）不呼叫模型：調整模型、預算、逾時、重試
  回 409 `AGENT_PLATFORM_LOGIC`；啟用／停用照常可以改（平台邏輯階段不看啟停）。
- 每次變更寫一筆稽核，`details.changes` 是 `[{field, from, to}]`。
  用清單而不是以欄位名為 key 的物件：
  稽核會把名稱含 token 的 key（`token_budget`）當敏感值遮蔽，前後值就看不到了。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models import Agent, LlmCall
from app.schemas.ai import AgentItem, AgentUpdate
from app.schemas.common import ErrorCode
from app.services.audit import AuditRecorder
from jb_one_llm.agents_catalog import AGENTS_BY_CODE
from jb_one_llm.pricing import parse_prices
from jb_one_llm.settings import load_gateway_settings

AGENT_RESOURCE = "agent"
AGENT_UPDATED = "agent.updated"
AGENT_ENABLED = "agent.enabled"
AGENT_DISABLED = "agent.disabled"
COST_WINDOW = timedelta(days=7)
_CONFIGURABLE = ("model_name", "token_budget", "timeout_seconds", "max_retries")


def allowed_models() -> list[str]:
    """Anthropic 模型允許清單：設定的價格表裡有的模型。"""
    return sorted(parse_prices(load_gateway_settings().anthropic_prices_json))


def _money(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


class AgentAdminService:
    def __init__(self, session: AsyncSession, audit: AuditRecorder) -> None:
        self._session = session
        self._audit = audit

    async def _usage_7d(self, now: datetime | None = None) -> dict[str, tuple[int, Decimal]]:
        since = (now or datetime.now(UTC)) - COST_WINDOW
        rows = await self._session.execute(
            select(
                LlmCall.agent_code,
                func.count(LlmCall.id),
                func.coalesce(func.sum(LlmCall.cost_twd), 0),
            )
            .where(LlmCall.created_at >= since, LlmCall.agent_code.is_not(None))
            .group_by(LlmCall.agent_code)
        )
        return {str(code): (int(calls), Decimal(cost)) for code, calls, cost in rows.all()}

    def _item(self, agent: Agent, usage: dict[str, tuple[int, Decimal]]) -> AgentItem:
        calls, cost = usage.get(agent.code, (0, Decimal(0)))
        definition = AGENTS_BY_CODE.get(agent.code)
        return AgentItem(
            id=agent.id,
            code=agent.code,
            name=agent.name,
            agent_type=agent.agent_type,
            model_provider=agent.model_provider,
            model_name=agent.model_name,
            token_budget=agent.token_budget,
            timeout_seconds=agent.timeout_seconds,
            max_retries=agent.max_retries,
            status=agent.status,
            implemented=agent.implemented,
            platform_logic=bool(definition and definition.platform_logic),
            description=definition.description if definition else "",
            calls_7d=calls,
            cost_7d_twd=_money(cost),
            updated_at=agent.updated_at,
        )

    async def list_agents(self) -> list[AgentItem]:
        rows = (await self._session.scalars(select(Agent).order_by(Agent.code))).all()
        usage = await self._usage_7d()
        return [self._item(row, usage) for row in rows]

    async def _load(self, agent_id: uuid.UUID) -> Agent:
        agent = await self._session.get(Agent, agent_id)
        if agent is None:
            raise AppError(404, ErrorCode.NOT_FOUND, "找不到請求的資源")
        return agent

    @staticmethod
    def _require_implemented(agent: Agent) -> None:
        if not agent.implemented:
            raise AppError(409, ErrorCode.CONFLICT, f"{agent.code} 尚未實作，不能啟用或調整設定")

    async def update(self, agent_id: uuid.UUID, payload: AgentUpdate) -> AgentItem:
        agent = await self._load(agent_id)
        self._require_implemented(agent)
        values = payload.model_dump(exclude_unset=True, exclude_none=True)
        definition = AGENTS_BY_CODE.get(agent.code)
        if definition is not None and definition.platform_logic and values:
            raise AppError(
                409,
                ErrorCode.AGENT_PLATFORM_LOGIC,
                f"{agent.code} 是平台邏輯、不呼叫模型，不能調整模型、Token 預算、逾時或重試",
            )
        if not values:
            raise AppError(422, ErrorCode.VALIDATION_ERROR, "沒有要修改的欄位")
        model = values.get("model_name")
        if model is not None and model not in allowed_models():
            raise AppError(
                422,
                ErrorCode.VALIDATION_ERROR,
                f"模型 {model} 不在允許清單內（{', '.join(allowed_models())}）",
            )
        changes: list[dict[str, Any]] = []
        for field in _CONFIGURABLE:
            if field in values and values[field] != getattr(agent, field):
                changes.append({"field": field, "from": getattr(agent, field), "to": values[field]})
                setattr(agent, field, values[field])
        if changes:
            await self._session.commit()
            await self._audit.record(
                AGENT_UPDATED, AGENT_RESOURCE, agent.id, {"code": agent.code, "changes": changes}
            )
        return await self._single(agent.id)

    async def set_status(self, agent_id: uuid.UUID, enabled: bool) -> AgentItem:
        agent = await self._load(agent_id)
        if enabled:
            self._require_implemented(agent)
        target = "enabled" if enabled else "disabled"
        if agent.status != target:
            previous = agent.status
            agent.status = target
            await self._session.commit()
            await self._audit.record(
                AGENT_ENABLED if enabled else AGENT_DISABLED,
                AGENT_RESOURCE,
                agent.id,
                {
                    "code": agent.code,
                    "changes": [{"field": "status", "from": previous, "to": target}],
                },
            )
        return await self._single(agent.id)

    async def _single(self, agent_id: uuid.UUID) -> AgentItem:
        agent = await self._load(agent_id)
        await self._session.refresh(agent)
        return self._item(agent, await self._usage_7d())
