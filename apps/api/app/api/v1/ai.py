"""`/api/v1/ai`：AI 用量、Provider 狀態、測試連線（AI Agent 中心 › 模型管理）。

權限碼：用量 `ai.usage.read`；Provider 狀態 `agents.read`；測試連線 `agents.manage`。
所有回應都不含 API key；測試連線經 AI Gateway（遮罩、預算、熔斷、寫 `llm_calls`），
`agent_code` 記為 `system.test`，並寫一筆稽核 `ai.provider.test`。
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, require_permissions
from app.core.database import get_session
from app.core.errors import AppError
from app.models import LlmCall
from app.schemas.ai import (
    AiStageUsageData,
    AiStageUsageItem,
    AiUsageData,
    ProviderItem,
    ProviderTestResult,
)
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.services.audit import AuditRecorder, get_audit_recorder
from jb_one_llm import AIGateway, GatewayError, GatewayRequest, Message, RequestMetadata
from jb_one_llm.agents_catalog import SYSTEM_TEST_AGENT_CODE

router = APIRouter(prefix="/ai", tags=["ai"])

AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]
UsageReader = Annotated[CurrentUser, Depends(require_permissions("ai.usage.read"))]
AgentReader = Annotated[CurrentUser, Depends(require_permissions("agents.read"))]
AgentManager = Annotated[CurrentUser, Depends(require_permissions("agents.manage"))]

PROVIDER_LABELS = {"anthropic": "Anthropic Claude", "openai": "OpenAI", "local": "本地模型"}
TEST_PROMPT = "請回覆 OK"
TEST_MAX_TOKENS = 64
REPLY_PREVIEW_LENGTH = 200


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _gateway(request: Request) -> AIGateway:
    gateway: AIGateway = request.app.state.ai_gateway
    return gateway


GatewayDep = Annotated[AIGateway, Depends(_gateway)]


def _money(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


@router.get("/usage", response_model=SuccessResponse[AiUsageData], responses=_errors(401, 403))
async def get_usage(gateway: GatewayDep, current: UsageReader) -> SuccessResponse[AiUsageData]:
    """本月（UTC）用量、成本與每月上限。數字最多延遲 1 分鐘（Redis 快取）。"""
    summary = await gateway.monthly_usage()
    usage = summary.usage
    return SuccessResponse(
        data=AiUsageData(
            month=summary.month,
            calls=usage.calls,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_twd=_money(usage.cost_twd),
            budget_twd=_money(summary.budget_twd),
            budget_percent=summary.percent,
            unpriced_calls=usage.unpriced_calls,
        )
    )


@router.get(
    "/usage/stages",
    response_model=SuccessResponse[AiStageUsageData],
    responses=_errors(401, 403),
)
async def get_usage_by_stage(
    session: Annotated[AsyncSession, Depends(get_session)], current: UsageReader
) -> SuccessResponse[AiStageUsageData]:
    """本月（UTC）依 `llm_calls.metadata.stage` 彙總的成本分項（程式碼生成各階段，#55）。"""
    now = datetime.now(UTC)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    stage = LlmCall.call_metadata["stage"].astext
    cost = func.coalesce(func.sum(LlmCall.cost_twd), 0)
    rows = (
        await session.execute(
            select(
                stage,
                func.count(LlmCall.id),
                func.coalesce(func.sum(LlmCall.input_tokens), 0),
                func.coalesce(func.sum(LlmCall.output_tokens), 0),
                cost,
            )
            .where(LlmCall.created_at >= month_start, stage.is_not(None), stage != "")
            .group_by(stage)
            .order_by(cost.desc(), stage)
        )
    ).all()
    return SuccessResponse(
        data=AiStageUsageData(
            month=month_start.strftime("%Y-%m"),
            stages=[
                AiStageUsageItem(
                    stage=name,
                    calls=int(calls),
                    input_tokens=int(i),
                    output_tokens=int(o),
                    cost_twd=_money(Decimal(c)),
                )
                for name, calls, i, o, c in rows
            ],
        )
    )


@router.get(
    "/providers", response_model=SuccessResponse[list[ProviderItem]], responses=_errors(401, 403)
)
async def list_providers(
    gateway: GatewayDep, current: AgentReader
) -> SuccessResponse[list[ProviderItem]]:
    statuses = await gateway.provider_statuses()
    return SuccessResponse(
        data=[
            ProviderItem(
                name=status.name,
                label=PROVIDER_LABELS.get(status.name, status.name),
                implemented=status.implemented,
                configured=status.configured,
                default_model=status.default_model,
                circuit_open=status.circuit_open_seconds > 0,
                circuit_retry_after_seconds=status.circuit_open_seconds,
            )
            for status in statuses
        ]
    )


@router.post(
    "/providers/{provider}/test",
    response_model=SuccessResponse[ProviderTestResult],
    responses=_errors(401, 403, 404, 402, 429, 501, 502, 503, 504),
)
async def test_provider(
    provider: str, gateway: GatewayDep, audit: AuditDep, current: AgentManager
) -> SuccessResponse[ProviderTestResult]:
    """送固定測試訊息「請回覆 OK」給指定 Provider，回傳回應摘要、Token、延遲、成本。"""
    if gateway.provider(provider) is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到這個模型供應商")
    request = GatewayRequest(
        provider=provider,
        messages=[Message(role="user", content=TEST_PROMPT)],
        max_tokens=TEST_MAX_TOKENS,
        metadata=RequestMetadata(agent_code=SYSTEM_TEST_AGENT_CODE, user_id=current.user.id),
    )
    try:
        response = await gateway.complete(request)
    except GatewayError as exc:
        await audit.record(
            "ai.provider.test",
            "ai_provider",
            provider,
            {"outcome": "failed", "error_code": exc.code},
        )
        raise
    await audit.record(
        "ai.provider.test",
        "ai_provider",
        provider,
        {
            "outcome": "succeeded",
            "model": response.model,
            "call_id": response.call_id,
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
        },
    )
    return SuccessResponse(
        data=ProviderTestResult(
            provider=response.provider,
            model=response.model,
            reply=response.text[:REPLY_PREVIEW_LENGTH],
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            latency_ms=response.latency_ms,
            cost_twd=None if response.cost_twd is None else _money(response.cost_twd),
            call_id=response.call_id,
        )
    )
