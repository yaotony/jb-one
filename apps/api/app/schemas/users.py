"""使用者管理的請求與回應 schema。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.auth import (
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    DepartmentSummary,
    RoleSummary,
)

UserStatus = Literal["active", "disabled"]


class UserItem(BaseModel):
    id: uuid.UUID
    employee_no: str
    username: str
    email: str
    status: str
    password_login_enabled: bool
    sso_bound: bool
    department: DepartmentSummary
    roles: list[RoleSummary]
    last_login_at: datetime | None
    created_at: datetime


class UserCreate(BaseModel):
    employee_no: str = Field(min_length=1, max_length=50)
    username: str = Field(min_length=1, max_length=100)
    email: str = Field(min_length=3, max_length=255, pattern=r"^[^@\s]+@[^@\s]+$")
    department_id: uuid.UUID
    role_codes: list[str] = Field(default_factory=list)
    password: str | None = Field(
        default=None,
        min_length=PASSWORD_MIN_LENGTH,
        max_length=PASSWORD_MAX_LENGTH,
        description="初始密碼；不帶代表此帳號暫時不能用帳密登入",
    )
    password_login_enabled: bool | None = Field(
        default=None, description="不帶時：有設定密碼就開啟，沒有就關閉"
    )


class UserUpdate(BaseModel):
    """只更新有帶的欄位。"""

    username: str | None = Field(default=None, min_length=1, max_length=100)
    email: str | None = Field(
        default=None, min_length=3, max_length=255, pattern=r"^[^@\s]+@[^@\s]+$"
    )
    department_id: uuid.UUID | None = None
    status: UserStatus | None = None
    password_login_enabled: bool | None = None
    role_codes: list[str] | None = None
    password: str | None = Field(
        default=None,
        min_length=PASSWORD_MIN_LENGTH,
        max_length=PASSWORD_MAX_LENGTH,
        description="管理者重設密碼",
    )


class ImportResult(BaseModel):
    created: int
