"""AI Agent 與模型呼叫紀錄（Phase 2）。

- `agents`：規格書 5.2 C，但依 ADR-0005 不含 system_prompt／tool_permissions，只放執行時可調的設定；
  多 `implemented`：程式碼還沒實作的 Agent 只能是 disabled（CHECK 約束）。
  資料由 `database/seeds/seed.py` 依 `jb_one_llm.agents_catalog` 同步。
- `llm_calls`：AI Gateway 每次 Provider 呼叫（含重試）一筆；不存 prompt 或回應原文，
  只存遮罩後內容的 SHA-256 與遮罩命中類型／數量。`task_id` 指向 `agent_tasks`（0006 補 FK）。
  `call_type`（0021 追加）：`completion`／`embedding`。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

AGENT_STATUSES = ("enabled", "disabled")
# ADR-0014：第一版只有 anthropic 是合法值。
AGENT_MODEL_PROVIDERS = ("anthropic",)


class Agent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "agents"
    __table_args__ = (
        CheckConstraint("status IN ('enabled', 'disabled')", name="status_valid"),
        CheckConstraint("model_provider IN ('anthropic')", name="model_provider_valid"),
        CheckConstraint("implemented OR status = 'disabled'", name="unimplemented_disabled"),
        CheckConstraint("token_budget > 0", name="token_budget_positive"),
        CheckConstraint("timeout_seconds > 0", name="timeout_positive"),
        CheckConstraint("max_retries >= 0 AND max_retries <= 10", name="max_retries_range"),
    )

    code: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    agent_type: Mapped[str] = mapped_column(String(50), nullable=False)
    model_provider: Mapped[str] = mapped_column(
        String(50), nullable=False, server_default="anthropic"
    )
    model_name: Mapped[str] = mapped_column(String(100), nullable=False)
    token_budget: Mapped[int] = mapped_column(Integer, nullable=False)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="disabled")
    implemented: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))


class LlmCall(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "llm_calls"
    __table_args__ = (
        CheckConstraint("status IN ('succeeded', 'failed')", name="status_valid"),
        CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND latency_ms >= 0", name="non_negative"
        ),
        CheckConstraint("call_type IN ('completion', 'embedding')", name="call_type_valid"),
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )
    provider: Mapped[str] = mapped_column(String(50), nullable=False)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    stop_reason: Mapped[str | None] = mapped_column(String(30), nullable=True)
    stream: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    # 缺價格的模型為 NULL（Gateway 同時記警告）
    cost_twd: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    masked_hits: Mapped[dict[str, int]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    masked_prompt_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    agent_code: Mapped[str | None] = mapped_column(String(50), nullable=True, index=True)
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # 欄位名稱是 metadata（屬性不能叫 metadata，會和 Declarative 的 Base.metadata 撞名）：
    # stage、service 等追溯用標籤（#53），不含 prompt 或回應內容
    call_metadata: Mapped[dict[str, str]] = mapped_column(
        "metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    # P6-f（#70）：對話呼叫 completion、知識庫向量 embedding（embedding 的 output_tokens 為 0）
    call_type: Mapped[str] = mapped_column(String(20), nullable=False, server_default="completion")
