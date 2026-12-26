"""`llm_calls` 的 SQL 實作（AI Gateway 的 `CallLogStore`）。

每筆紀錄用獨立 session 立即 commit：呼叫端的業務交易失敗時，花掉的 Token 仍要留下紀錄。
worker／agent-engine 與 api 共用同一個 image，可直接 import 這個類別。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import LlmCall
from jb_one_llm import LlmCallRecord, MonthlyUsage


class SqlCallLogStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = session_factory

    async def record(self, record: LlmCallRecord) -> None:
        row = LlmCall(
            id=record.id,
            provider=record.provider,
            model=record.model,
            status=record.status,
            error_code=record.error_code,
            stop_reason=record.stop_reason,
            stream=record.stream,
            attempts=record.attempts,
            input_tokens=record.input_tokens,
            output_tokens=record.output_tokens,
            latency_ms=record.latency_ms,
            cost_twd=record.cost_twd,
            masked_hits=dict(record.masked_hits),
            masked_prompt_hash=record.masked_prompt_hash,
            task_id=record.task_id,
            agent_code=record.agent_code,
            project_id=record.project_id,
            user_id=record.user_id,
            call_metadata=dict(record.metadata),
            call_type=record.call_type,
        )
        async with self._factory() as session:
            session.add(row)
            await session.commit()

    async def monthly_usage(self, month_start: datetime) -> MonthlyUsage:
        unpriced = case(
            (LlmCall.cost_twd.is_(None) & (LlmCall.status == "succeeded"), 1),
            else_=0,
        )
        stmt = select(
            func.count(LlmCall.id),
            func.coalesce(func.sum(LlmCall.input_tokens), 0),
            func.coalesce(func.sum(LlmCall.output_tokens), 0),
            func.coalesce(func.sum(LlmCall.cost_twd), 0),
            func.coalesce(func.sum(unpriced), 0),
        ).where(LlmCall.created_at >= month_start)
        async with self._factory() as session:
            calls, input_tokens, output_tokens, cost, unpriced_calls = (
                await session.execute(stmt)
            ).one()
        return MonthlyUsage(
            calls=int(calls),
            input_tokens=int(input_tokens),
            output_tokens=int(output_tokens),
            cost_twd=Decimal(cost),
            unpriced_calls=int(unpriced_calls),
        )
