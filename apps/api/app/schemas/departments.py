"""部門管理的請求與回應 schema。"""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field

from app.schemas.project import UserRef

CODE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,49}$"


class DepartmentItem(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    parent_id: uuid.UUID | None
    depth: int = Field(description="在回傳清單裡的層級（可見範圍內的最上層為 0）")
    user_count: int
    child_count: int
    manager: UserRef | None = Field(description="部門主管；沒有設定為 null")


class DepartmentCreate(BaseModel):
    code: str = Field(pattern=CODE_PATTERN)
    name: str = Field(min_length=1, max_length=150)
    parent_id: uuid.UUID | None = None


class DepartmentUpdate(BaseModel):
    code: str | None = Field(default=None, pattern=CODE_PATTERN)
    name: str | None = Field(default=None, min_length=1, max_length=150)
    # 明確傳 null 代表移到頂層，所以用 model_fields_set 判斷有沒有帶這個欄位
    parent_id: uuid.UUID | None = None
    # 明確傳 null 代表清除主管，所以用 model_fields_set 判斷有沒有帶這個欄位
    manager_user_id: uuid.UUID | None = None
