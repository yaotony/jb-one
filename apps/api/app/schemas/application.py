"""Application、版本、部署的回應 schema（P4-a #47）。

Agent token 不在任何 schema 裡：`app_repositories` 只回建立狀態，不回帳號、token 名稱或密文。
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.project import DepartmentRef, UserRef
from jb_one_codegen.contract import is_reserved_secret

ApplicationStatus = Literal["draft", "testing", "published"]
AppVersionStatus = Literal["validated", "deployed", "superseded", "rejected"]
AppVersionScanStatus = Literal["not_run", "passed", "failed", "not_applicable"]
AppVersionQaStatus = Literal["not_run", "running", "passed", "failed"]
ChangeClass = Literal["dsl_only", "code", "destructive"]
DeploymentEnvironment = Literal["test", "production"]
DeploymentStatus = Literal["queued", "running", "succeeded", "failed", "waiting_secrets"]
DeploymentTrigger = Literal["user", "agent", "release", "auto_rollback", "maintenance"]
SecretEnvironment = Literal["test", "production"]
RepoStatus = Literal["pending", "ready", "failed"]
ReleaseStatus = Literal[
    "pending",
    "owner_approved",
    "approved",
    "deploying",
    "deployed",
    "failed",
    "rejected",
    "cancelled",
    "rolled_back",
]


class RepoProvisionData(BaseModel):
    status: RepoStatus = Field(description="pending：尚未建立；ready：已建立；failed：上次建立失敗")
    attempts: int = Field(description="已嘗試建立幾次")
    last_error_code: str | None = Field(description="上次失敗的原因代碼，例如 GIT_UNAVAILABLE")
    last_error: str | None = Field(description="上次失敗的說明（不含任何憑證）")
    last_attempt_at: datetime | None
    provisioned_at: datetime | None


class TestLastDeployment(BaseModel):
    """測試環境最新一筆部署。"""

    __test__ = False

    id: uuid.UUID
    status: DeploymentStatus
    completed_at: datetime | None


class ProductionLastDeployment(BaseModel):
    """正式環境最新一筆部署（含自動回復與手動回復）。"""

    id: uuid.UUID
    status: DeploymentStatus
    triggered_by: DeploymentTrigger
    completed_at: datetime | None


class TestEnvironmentData(BaseModel):
    __test__ = False

    version_id: uuid.UUID
    version: int
    last_deployment: TestLastDeployment | None = Field(
        description="測試環境最新一筆部署；沒有部署紀錄為 null"
    )


class ProductionEnvironmentData(BaseModel):
    version_id: uuid.UUID
    version: int
    published_at: datetime | None = Field(description="第一次正式部署成功的時間")
    last_deployment: ProductionLastDeployment | None = Field(
        description="正式環境最新一筆部署；沒有部署紀錄為 null"
    )


class ApplicationEnvironments(BaseModel):
    """兩個環境的目前版本與最新部署（P5-f #78）；各自沒有版本時為 null。"""

    test: TestEnvironmentData | None = Field(description="還沒有測試版本為 null")
    production: ProductionEnvironmentData | None = Field(description="還沒發布為 null")


class ApplicationData(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    code: str = Field(description="應用代碼，也是 Gitea repo 名稱")
    name: str
    status: ApplicationStatus
    owner: UserRef
    department: DepartmentRef
    test_version_id: uuid.UUID | None
    test_version: int | None = Field(description="`test_version_id` 對應的版本號")
    latest_version: int | None = Field(description="這個應用目前最大的版本號；還沒有版本為 null")
    test_environment_status: DeploymentStatus | None = Field(
        description="測試環境最新一筆部署的狀態；還沒有部署為 null"
    )
    current_version_id: uuid.UUID | None = Field(
        description="正式環境目前的版本（P5-e1 #139）；還沒發布為 null"
    )
    current_version: int | None = Field(description="`current_version_id` 對應的版本號")
    published_at: datetime | None = Field(description="第一次正式部署成功的時間；還沒發布為 null")
    production_environment_status: DeploymentStatus | None = Field(
        description="正式環境最新一筆部署的狀態；還沒有正式部署為 null"
    )
    production_deployed_at: datetime | None = Field(
        description="正式環境最後一次部署成功的完成時間；還沒有為 null"
    )
    environments: ApplicationEnvironments = Field(
        description="測試與正式環境的目前版本與最新部署（P5-f #78）；上面的平面欄位保持不變"
    )
    gitea_repo: str | None = Field(
        description="Gitea 上的應用 repo（owner/name）；repo、分支保護、Agent token 都完成才有值"
    )
    repo: RepoProvisionData
    can_manage: bool = Field(
        description="能否管理（重建應用 repo 等）：Project owner 或 applications.manage"
    )
    created_at: datetime
    updated_at: datetime


class LatestReleaseData(BaseModel):
    """版本最近一筆發布申請（P5-f #78）。"""

    id: uuid.UUID
    status: ReleaseStatus
    change_class: ChangeClass
    decided_at: datetime | None = Field(description="核准流程有結果的時間；進行中為 null")


class AppVersionData(BaseModel):
    """版本列表的一筆；不含 DSL 原文（之後由 `GET /app-versions/{id}` 提供）。"""

    id: uuid.UUID
    version: int
    dsl_version: str
    status: AppVersionStatus
    change_summary: str | None
    source_task_id: uuid.UUID | None
    source_specification_id: uuid.UUID | None
    created_by: UserRef | None
    services: dict[str, Any] = Field(
        description="程式碼服務名稱 → {image, image_digest, kind, port, health_path, "
        "required_secrets}（P4-f #54；只改 DSL 的版本沿用上一版）"
    )
    git_commit_hash: str | None
    scan_status: AppVersionScanStatus = Field(
        description="資安掃描（P5-c #74）：合併建置的 trivy_image 結果；"
        "沒有程式碼服務為 not_applicable"
    )
    qa_status: AppVersionQaStatus = Field(
        description="QA 結果（P5-b1 #75 寫入、P5-e2 發布閘門讀取）：開始 running，"
        "結束 passed／failed；QA 環境錯誤或取消時回到 not_run"
    )
    change_class: ChangeClass | None = Field(
        default=None,
        description="最近一次發布申請算出的變更類型（P5-e2 #77）：dsl_only／code／destructive；"
        "還沒申請過是 null",
    )
    latest_release: LatestReleaseData | None = Field(
        default=None, description="這個版本最近一筆發布申請（P5-f #78）；沒申請過為 null"
    )
    environments: list[DeploymentEnvironment] = Field(
        default_factory=list,
        description="這個版本目前在哪些環境：test（測試版本）、production（正式版本），可兩者都有或空",
    )
    created_at: datetime


class DeploymentData(BaseModel):
    """部署列表的一筆；不含 plan／log。"""

    id: uuid.UUID
    app_version_id: uuid.UUID
    version: int = Field(description="部署的版本號")
    environment: DeploymentEnvironment
    status: DeploymentStatus
    deployed_by: UserRef | None
    triggered_by: DeploymentTrigger = Field(
        description="觸發來源：user（畫面操作）、agent（AI 任務）、release（發布核准）、"
        "auto_rollback（部署當下的自動回復）、maintenance（維運）"
    )
    rollback_from: uuid.UUID | None = Field(description="回復部署時，從哪個版本切回來")
    rollback_reason: str | None = Field(description="回復的原因（失敗碼與摘要，或人工填寫的理由）")
    backup_path: str | None = Field(description="正式部署前的應用 schema 備份檔（只有正式部署有）")
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime


class DeploymentDetailData(DeploymentData):
    """單一部署，含部署計畫與執行日誌。"""

    application_id: uuid.UUID
    plan: dict[str, Any] = Field(
        description="runtime 回報的部署計畫：status、operations、destructive、retained 等"
    )
    log: list[Any] = Field(description="部署日誌（時間、層級、事件、訊息）")


class DeploymentListItem(DeploymentData):
    """部署管理中心（`GET /deployments`）的一筆：跨應用，不含 plan／log。"""

    application_id: uuid.UUID
    application_code: str
    application_name: str
    rollback_from_version: int | None = Field(description="`rollback_from` 對應的版本號")
    release_request_id: uuid.UUID | None = Field(description="發布申請 id（發布觸發的部署才有）")


class DeploymentCreate(BaseModel):
    """部署一個版本到測試環境。

    `environment` 只接受 `test`：正式部署沒有公開端點，只由平台內部函式
    （`jb_one_worker.production`）建立（ADR-0008、ADR-0020）。
    """

    app_version_id: uuid.UUID
    environment: Literal["test"] = "test"


class TestDataResetRequest(BaseModel):
    """重設測試資料：要輸入應用代碼確認。"""

    __test__ = False  # 名稱以 Test 開頭，不是 pytest 測試類別

    confirm_code: str = Field(min_length=1, max_length=100)


class TestDataResetTable(BaseModel):
    __test__ = False

    name: str
    rows_deleted: int


class TestDataResetData(BaseModel):
    """重設結果（與 runtime 的 `ResetResult` 對齊）。"""

    __test__ = False

    tables: list[TestDataResetTable]
    rows_deleted_total: int
    reset_at: datetime


class ApplicationUpdate(BaseModel):
    """修改應用：名稱與負責人。沒帶的欄位不改；負責人用 id 或員工編號擇一指定。"""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    owner_id: uuid.UUID | None = None
    owner_employee_no: str | None = Field(default=None, min_length=1, max_length=50)

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("名稱不可只有空白")
        return stripped

    @model_validator(mode="after")
    def _one_owner_field(self) -> ApplicationUpdate:
        if self.owner_id is not None and self.owner_employee_no is not None:
            raise ValueError("owner_id 與 owner_employee_no 只能擇一")
        return self


class AppVersionDetailData(AppVersionData):
    """單一版本，含 DSL 原文。"""

    application_id: uuid.UUID
    dsl: dict[str, Any]


AppRoleTargetType = Literal["user", "department", "platform_role"]


class AppRoleDefinition(BaseModel):
    """DSL 宣告的應用角色。"""

    code: str
    name: str
    description: str | None
    default: bool = Field(description="DSL 宣告的預設角色（不會產生指派紀錄）")


class AppRoleSource(BaseModel):
    """應用角色清單取自哪個版本：測試版本優先，沒有就用最新的有效版本。"""

    version_id: uuid.UUID
    version: int
    kind: Literal["test", "latest"]


class PlatformRoleRef(BaseModel):
    code: str
    name: str


class DepartmentOption(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    depth: int = Field(description="部門階層深度（頂層為 0）")


class AppRoleAssignmentData(BaseModel):
    id: uuid.UUID
    role_code: str
    role_known: bool = Field(description="角色是否還在目前角色來源版本的 DSL 裡")
    target_type: AppRoleTargetType
    user: UserRef | None
    department: DepartmentRef | None
    platform_role: PlatformRoleRef | None
    include_descendants: bool
    created_at: datetime


class AppRoleAssignmentsData(BaseModel):
    role_source: AppRoleSource | None
    roles: list[AppRoleDefinition]
    assignments: list[AppRoleAssignmentData]
    department_options: list[DepartmentOption] = Field(description="只有 can_manage 才有內容")
    platform_role_options: list[PlatformRoleRef] = Field(description="只有 can_manage 才有內容")
    can_manage: bool


class AppRoleAssignmentInput(BaseModel):
    """一筆指派：使用者（user_id 或 employee_no）、部門、平台角色三選一。"""

    role_code: str = Field(min_length=1, max_length=48)
    user_id: uuid.UUID | None = None
    employee_no: str | None = Field(default=None, min_length=1, max_length=50)
    department_id: uuid.UUID | None = None
    platform_role_code: str | None = Field(default=None, min_length=1, max_length=50)
    include_descendants: bool = False


class AppRoleAssignmentsReplace(BaseModel):
    """整組取代應用角色指派。"""

    assignments: list[AppRoleAssignmentInput] = Field(max_length=500)


# ---- 測試環境回復、版本比較、正式發布、應用憑證（P4-f #54）----


class RollbackRequest(BaseModel):
    """把測試環境切回指定的版本。"""

    app_version_id: uuid.UUID


class VersionRef(BaseModel):
    id: uuid.UUID
    version: int
    git_commit_hash: str | None
    dsl_version: str


class FileDiffData(BaseModel):
    path: str = Field(description="相對於應用 repo 根目錄")
    status: Literal["added", "modified", "deleted"]
    diff: str = Field(description="unified diff；檔案太大時為空字串（truncated=true）")
    truncated: bool


class ServiceDiffData(BaseModel):
    name: str
    status: Literal["added", "removed", "changed", "unchanged"]
    from_image_digest: str | None
    to_image_digest: str | None
    files: list[FileDiffData]
    truncated: bool = Field(description="檔案數或大小超過上限，只列了一部分")


class DslChangeData(BaseModel):
    path: str = Field(description="JSON 路徑，例如 $.entities[0].fields[2].label")
    change: Literal["added", "removed", "changed"]
    before: Any = None
    after: Any = None


class VersionCompareData(BaseModel):
    from_version: VersionRef
    to_version: VersionRef
    services: list[ServiceDiffData]
    dsl_changes: list[DslChangeData]
    dsl_changes_truncated: bool


class AppSecretItem(BaseModel):
    """一個應用憑證：只有名稱與是否已設定，**沒有值**。"""

    name: str
    required_by: list[str] = Field(description="需要它的服務（取自測試版本與最新版本的 manifest）")
    is_set: bool
    updated_at: datetime | None
    updated_by: UserRef | None


class AppSecretsData(BaseModel):
    environment: SecretEnvironment = Field(description="這份清單的環境（test／production）")
    items: list[AppSecretItem]
    missing: list[str] = Field(description="服務需要但還沒設定的名稱")
    can_edit: bool = Field(description="能否修改：app_secrets.manage（IT Admin）")


class AppSecretsUpdate(BaseModel):
    """設定或刪除應用憑證：值是新內容（1～8192 字），`null` 表示刪除。只有列出的名稱會變動。"""

    secrets: dict[str, str | None] = Field(min_length=1, max_length=50)

    @field_validator("secrets")
    @classmethod
    def _check(cls, value: dict[str, str | None]) -> dict[str, str | None]:
        for name, secret in value.items():
            if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", name):
                raise ValueError(f"{name}：名稱必須是大寫英數與底線（2～64 字，英文字母開頭）")
            if is_reserved_secret(name):
                raise ValueError(f"{name} 是保留名稱，部署時由平台注入")
            if secret is not None and not 1 <= len(secret) <= 8192:
                raise ValueError(f"{name}：長度必須是 1～8192 字")
        return value
