"""登入相關的請求與回應 schema。"""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, Field

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 128


class LoginRequest(BaseModel):
    identifier: str = Field(
        min_length=1, max_length=255, description="員工編號或 email（email 不分大小寫）"
    )
    password: str = Field(min_length=1, max_length=256)


class TokenData(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - OAuth2 token 種類，不是密碼
    expires_in: int = Field(description="access token 有效秒數")


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)


class DepartmentSummary(BaseModel):
    id: uuid.UUID
    code: str
    name: str


class RoleSummary(BaseModel):
    code: str
    name: str


class MeData(BaseModel):
    id: uuid.UUID
    employee_no: str
    username: str
    email: str
    status: str
    password_login_enabled: bool
    sso_bound: bool
    department: DepartmentSummary
    roles: list[RoleSummary]
    permissions: list[str]


class MessageData(BaseModel):
    message: str
