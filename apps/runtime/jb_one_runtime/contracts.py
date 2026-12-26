"""內部介面的資料模型與常數；runtime、api、worker 共用。

內部介面（`/runtime/internal/*`）只給平台後端呼叫：部署（worker）與重設測試資料（api）。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

# worker 部署成功後 publish，runtime 收到就讓該應用的快取失效；訊息 JSON：
# {"code": "<應用代碼>", "application_id": "<uuid>"}（code 為 "*" 表示全部失效）
INVALIDATION_CHANNEL = "jb-one:runtime:app-invalidated"

DEPLOYMENTS_PATH = "/runtime/internal/deployments"
RESET_PATH_TEMPLATE = "/runtime/internal/apps/{code}/test-data/reset"


class DeployRequest(BaseModel):
    application_id: uuid.UUID
    app_version_id: uuid.UUID
    dry_run: bool = False
    deployment_id: uuid.UUID | None = None


class DeployOperation(BaseModel):
    kind: Literal[
        "create_role",
        "create_schema",
        "create_fixed_table",
        "upgrade_fixed_table",
        "create_table",
        "add_column",
        "widen_column",
        "recreate_column",
        "create_index",
        "drop_index",
    ]
    target: str
    sql: str


class DestructiveChange(BaseModel):
    entity: str
    field: str | None
    code: Literal[
        "entity_removed",
        "field_removed",
        "type_changed",
        "length_shortened",
        "reference_target_changed",
        "required_added",
        "unique_added",
        "unique_violation",
        "enum_option_in_use",
        "state_in_use",
    ]
    message: str
    suggestion: str


class RetainedItem(BaseModel):
    entity: str
    field: str | None
    message: str


class DeployResult(BaseModel):
    status: Literal["applied", "noop", "planned", "rejected"]
    app_version_id: uuid.UUID
    from_app_version_id: uuid.UUID | None
    is_rollback: bool
    operations: list[DeployOperation]
    destructive: list[DestructiveChange]
    retained: list[RetainedItem]
    applied_at: datetime | None


class ResetTable(BaseModel):
    name: str
    rows_deleted: int


class ResetResult(BaseModel):
    tables: list[ResetTable]
    rows_deleted_total: int
    reset_at: datetime
