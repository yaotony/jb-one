"""健康檢查回應的 schema。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

CheckStatus = Literal["ok", "error"]


class DependencyCheck(BaseModel):
    name: Literal["database", "redis"]
    status: CheckStatus
    latency_ms: float | None = None
    error: str | None = None


class LiveStatus(BaseModel):
    status: Literal["alive"] = "alive"


class ReadyStatus(BaseModel):
    status: Literal["ready"] = "ready"
    checks: list[DependencyCheck]


class HealthStatus(ReadyStatus):
    version: str
    environment: str
