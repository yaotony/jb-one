"""健康檢查的回應內容。"""

from typing import Literal

from pydantic import BaseModel


class LiveData(BaseModel):
    status: Literal["ok"] = "ok"


class DependencyCheck(BaseModel):
    name: Literal["postgresql", "redis"]
    status: Literal["ok", "error"]


class ReadyData(BaseModel):
    status: Literal["ok"] = "ok"
    checks: list[DependencyCheck]


class HealthData(ReadyData):
    version: str
    environment: str
