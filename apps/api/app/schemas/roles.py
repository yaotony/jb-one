"""角色與權限管理的請求與回應 schema。"""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field

ROLE_CODE_PATTERN = r"^[a-z][a-z0-9_]{1,48}$"


class PermissionItem(BaseModel):
    code: str
    description: str | None


class RoleItem(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    builtin: bool = Field(description="內建角色（seed 建立）：唯讀、不可刪除")
    permissions: list[str]
    user_count: int


class RoleCreate(BaseModel):
    code: str = Field(pattern=ROLE_CODE_PATTERN, description="小寫英數與底線，建立後不可修改")
    name: str = Field(min_length=1, max_length=100)
    permission_codes: list[str] = Field(default_factory=list)


class RoleUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class RolePermissionsUpdate(BaseModel):
    permission_codes: list[str]
