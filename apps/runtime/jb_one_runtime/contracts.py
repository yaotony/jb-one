"""內部介面的資料模型與常數；runtime、api、worker 共用。

內部介面（`/runtime/internal/*`）只給平台後端呼叫：部署（worker）、重設測試資料（api）、
使用者待簽彙總（api）、應用層健康（worker 的正式部署，P5-e1 #139）。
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
APP_HEALTH_PATH_TEMPLATE = "/runtime/internal/apps/{code}/health"

# 應用的環境（P5-e1 #139）：測試 `app_<code>_test`、正式 `app_<code>`（ADR-0020）
Environment = Literal["test", "production"]
ENVIRONMENTS: tuple[Environment, ...] = ("test", "production")


class DeployRequest(BaseModel):
    application_id: uuid.UUID
    app_version_id: uuid.UUID
    dry_run: bool = False
    deployment_id: uuid.UUID | None = None
    environment: Environment = "test"


class DeployOperation(BaseModel):
    kind: Literal[
        "create_role",
        "create_schema",
        "grant_privileges",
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
    environment: Environment = "test"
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


class AppHealth(BaseModel):
    """應用層健康（`GET /runtime/internal/apps/{code}/health?environment=`，P5-e1 #139）。

    `version_id` 是應用指標（測試 `test_version_id`、正式 `current_version_id`）；
    `schema_version_id` 是應用 schema 的 `schema_meta` 最新一列（正式部署在切換指標前，
    用它確認 schema 已是目標版本）。
    `query_ok`：以**請求角色**執行一個唯讀查詢成功。`status`：schema 就緒且查詢成功為 `ok`，
    schema 還沒建立為 `not_deployed`，其他為 `error`。
    """

    code: str
    environment: Environment
    status: Literal["ok", "not_deployed", "error"]
    version_id: uuid.UUID | None
    schema_ready: bool
    schema_version_id: uuid.UUID | None
    schema_version: int | None
    dsl_version: str | None
    query_ok: bool
    error: str | None = None
    checked_at: datetime
