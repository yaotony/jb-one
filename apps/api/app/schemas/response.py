"""所有 API 共用的回應格式（規格書 6.1）。"""

from typing import Any, Literal

from pydantic import BaseModel, Field


class SuccessResponse[T](BaseModel):
    success: Literal[True] = True
    data: T
    meta: dict[str, Any] = Field(default_factory=dict)


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[dict[str, Any]] = Field(default_factory=list)


class ErrorResponse(BaseModel):
    success: Literal[False] = False
    error: ErrorBody
