"""內部介面的資料模型與常數；runtime、api、worker 共用。

內部介面（`/runtime/internal/*`）只給平台後端呼叫：部署（worker）、重設測試資料（api）、
使用者待簽彙總（api）、應用層健康（worker 的正式部署，P5-e1 #139）、QA 執行環境
（worker，P5-b1 #75）。
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, Field, model_validator

# worker 部署成功後 publish，runtime 收到就讓該應用的快取失效；訊息 JSON：
# {"code": "<應用代碼>", "application_id": "<uuid>"}（code 為 "*" 表示全部失效）
INVALIDATION_CHANNEL = "jb-one:runtime:app-invalidated"

DEPLOYMENTS_PATH = "/runtime/internal/deployments"
RESET_PATH_TEMPLATE = "/runtime/internal/apps/{code}/test-data/reset"
APP_HEALTH_PATH_TEMPLATE = "/runtime/internal/apps/{code}/health"

# 應用的環境（P5-e1 #139）：測試 `app_<code>_test`、正式 `app_<code>`（ADR-0020）
Environment = Literal["test", "production"]
ENVIRONMENTS: tuple[Environment, ...] = ("test", "production")
# 應用 schema 所在的環境：對外兩個環境，加上只經內部介面使用的 QA 環境 `app_<code>_qa`（P5-b1 #75）
TargetEnvironment = Literal["test", "production", "qa"]

# QA 執行環境（P5-b1 #75）：只給 worker 呼叫
QA_PREPARE_PATH_TEMPLATE = "/runtime/internal/qa/{code}/prepare"
QA_EXECUTE_PATH_TEMPLATE = "/runtime/internal/qa/{code}/execute"
QA_TEARDOWN_PATH_TEMPLATE = "/runtime/internal/qa/{code}/teardown"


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


# ---- QA 執行環境（P5-b1 #75）----

FIXTURE_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
QA_MAX_DEPARTMENTS = 200
QA_MAX_USERS = 1000
QA_PATH_MAX_LENGTH = 2000


def synthetic_user_id(run_id: uuid.UUID, key: str) -> uuid.UUID:
    """合成使用者的 id：`uuid5(run_id, key)`（同一次 QA 執行內固定，不同次不同）。"""
    return uuid.uuid5(run_id, key)


def synthetic_department_id(run_id: uuid.UUID, key: str) -> uuid.UUID:
    """合成部門的 id：`uuid5(run_id, "department:" + key)`（和使用者分開命名空間）。"""
    return uuid.uuid5(run_id, f"department:{key}")


class QaDepartmentFixture(BaseModel):
    key: str = Field(pattern=FIXTURE_KEY_RE.pattern)
    parent_key: str | None = None
    manager_user_key: str | None = None
    name: str | None = Field(default=None, max_length=100)


class QaUserFixture(BaseModel):
    key: str = Field(pattern=FIXTURE_KEY_RE.pattern)
    department_key: str
    app_roles: list[str] = Field(default_factory=list, max_length=50)
    name: str | None = Field(default=None, max_length=100)
    # DSL 的 `user` 核准人以員工編號指定；沒給時以 key 當員工編號
    employee_no: str | None = Field(default=None, min_length=1, max_length=50)
    active: bool = True


class QaFixtures(BaseModel):
    """身分夾具：QA 模式下 runtime 只從這裡解析使用者、部門樹、部門主管、應用角色與名錄。

    規則：key 不可重複；`parent_key`、`manager_user_key`、`department_key` 必須指到夾具裡的
    部門或使用者；部門樹不可有環。
    """

    departments: list[QaDepartmentFixture] = Field(min_length=1, max_length=QA_MAX_DEPARTMENTS)
    users: list[QaUserFixture] = Field(min_length=1, max_length=QA_MAX_USERS)

    @model_validator(mode="after")
    def _check_references(self) -> Self:
        departments = {d.key: d for d in self.departments}
        users = {u.key for u in self.users}
        if len(departments) != len(self.departments):
            raise ValueError("部門 key 不可重複")
        if len(users) != len(self.users):
            raise ValueError("使用者 key 不可重複")
        for department in self.departments:
            if department.parent_key is not None and department.parent_key not in departments:
                raise ValueError(f"部門 {department.key} 的上層部門不存在")
            if department.manager_user_key is not None and department.manager_user_key not in users:
                raise ValueError(f"部門 {department.key} 的主管不存在")
        for user in self.users:
            if user.department_key not in departments:
                raise ValueError(f"使用者 {user.key} 的部門不存在")
        for department in self.departments:
            seen: set[str] = set()
            current: str | None = department.key
            while current is not None:
                if current in seen:
                    raise ValueError("部門樹不可有環")
                seen.add(current)
                current = departments[current].parent_key
        return self


class QaPrepareRequest(BaseModel):
    """`POST /runtime/internal/qa/{code}/prepare`：重建 QA schema、套用這一版 DSL、登記身分夾具。

    `run_id` 是平台的 `qa_runs.id`（合成身分的 id 以它衍生）。
    """

    run_id: uuid.UUID
    version_id: uuid.UUID
    fixtures: QaFixtures


class QaPrepareResult(BaseModel):
    code: str
    schema_name: str
    run_id: uuid.UUID
    version_id: uuid.UUID
    version: int
    operations: int
    departments: int
    users: int
    prepared_at: datetime


class QaExecuteRequest(BaseModel):
    """`POST /runtime/internal/qa/{code}/execute`：以夾具中的合成使用者呼叫應用 API。

    `path` 是應用 API 在 `/runtime/{test,prod}/apps/{code}` 之後的部分（可帶 query），
    例如 `/entities/work_request/records?page_size=100`。
    """

    user_key: str = Field(pattern=FIXTURE_KEY_RE.pattern)
    method: Literal["GET", "POST", "PATCH", "DELETE"]
    path: str = Field(min_length=1, max_length=QA_PATH_MAX_LENGTH)
    body: Any = None


class QaExecuteResult(BaseModel):
    status_code: int
    body: Any = None


class QaTeardownResult(BaseModel):
    code: str
    dropped: bool
    kept: bool


# ---- 報表（P6-e #66）：平台代排程寄送呼叫的內部介面 ----


class ReportExportRequest(BaseModel):
    """`POST /runtime/internal/apps/{code}/reports/{report}/export`：以 `user_id` 的身分與權限匯出。

    日期與部門參數的規則和對外的匯出 API 相同（字串原樣交給報表參數解析）。
    """

    environment: Environment = "production"
    user_id: uuid.UUID
    format: Literal["xlsx", "pdf"]
    from_: str | None = Field(default=None, alias="from", max_length=20)
    to: str | None = Field(default=None, max_length=20)
    range: str | None = Field(default=None, max_length=20)
    department_id: str | None = Field(default=None, max_length=40)

    model_config = {"populate_by_name": True, "extra": "forbid"}

    def query_items(self) -> dict[str, str | None]:
        return {
            "format": self.format,
            "from": self.from_,
            "to": self.to,
            "range": self.range,
            "department_id": self.department_id,
        }
