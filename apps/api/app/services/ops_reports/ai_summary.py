"""AI「摘要與建議」：經 AI Gateway（受月預算、熔斷限制），可關閉。

只把彙整後的統計數字（不含異常內文、日誌、正式資料）交給模型；任何失敗都不影響報告，
只是少了這一段，原因記在 `metrics.ai_summary`。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.ops_config import OpsConfig
from app.models import OpsSetting
from jb_one_llm import AIGateway, GatewayError, GatewayRequest, Message, RequestMetadata

logger = get_logger(__name__)

AI_SETTING_KEY = "report_ai_summary_enabled"
AGENT_CODE = "ops_report"
MAX_TOKENS = 800
MAX_CHARS = 4000
TIMEOUT_SECONDS = 120
SYSTEM_PROMPT = (
    "你是企業內部 AI 平台的維運報告助理。使用者會給你一份維運統計的 JSON。"
    "請只依這些數字，用繁體中文（台灣用語）寫兩小段：「摘要」（3 到 5 句，說明這段期間的整體狀況）"
    "與「建議」（最多 5 點條列，指出需要注意或改善的地方）。"
    "不可捏造 JSON 裡沒有的數字或事件；數字為 null 代表沒有資料。"
    "輸出 Markdown，只用 ### 小標題與條列，不要使用其他層級的標題。"
)


async def ai_summary_enabled(session: AsyncSession, config: OpsConfig) -> bool:
    """ops_settings 的 `report_ai_summary_enabled` 優先，其次環境變數預設。"""
    row = await session.get(OpsSetting, AI_SETTING_KEY)
    if row is not None and isinstance(row.value, bool):
        return row.value
    return config.ops_report_ai_summary_enabled


def _payload(metrics: dict[str, Any]) -> str:
    trimmed = json.loads(json.dumps(metrics))
    trimmed["capacity"]["daily_tasks"].pop("by_day", None)
    return json.dumps(trimmed, ensure_ascii=False, sort_keys=True)


async def write_summary(
    gateway: AIGateway, metrics: dict[str, Any], *, user_id: uuid.UUID | None
) -> tuple[str | None, dict[str, Any]]:
    """回傳（文字或 None, 狀態）。狀態 `status`：generated／skipped／failed。"""
    request = GatewayRequest(
        system=SYSTEM_PROMPT,
        messages=[Message(role="user", content=_payload(metrics))],
        max_tokens=MAX_TOKENS,
        metadata=RequestMetadata(agent_code=AGENT_CODE, user_id=user_id),
    )
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            response = await gateway.complete(request)
    except GatewayError as exc:
        return None, {"status": "skipped", "reason": str(exc)}
    except Exception:
        logger.exception("ops_report_ai_summary_failed")
        return None, {"status": "failed", "reason": "AI 摘要產生失敗"}
    text = response.text.strip()[:MAX_CHARS]
    if not text:
        return None, {"status": "skipped", "reason": "模型沒有回傳內容"}
    return text, {
        "status": "generated",
        "model": response.model,
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
    }


__all__ = ["AI_SETTING_KEY", "ai_summary_enabled", "write_summary"]
