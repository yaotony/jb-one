"""稽核查詢的回應 schema。前端 packages/shared-types/src/audit.ts 與這裡對齊。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel


class AuditActor(BaseModel):
    id: uuid.UUID
    username: str
    employee_no: str


class AuditLogItem(BaseModel):
    id: uuid.UUID
    created_at: datetime
    user: AuditActor | None
    action: str
    resource_type: str
    resource_id: str | None
    ip: str | None
    request_id: str | None
    details: dict[str, Any]
