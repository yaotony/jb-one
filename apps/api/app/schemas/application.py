"""Application、版本、部署的回應 schema（P4-a #47）。

Agent token 不在任何 schema 裡：`app_repositories` 只回建立狀態，不回帳號、token 名稱或密文。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.project import DepartmentRef, UserRef

ApplicationStatus = Literal["draft", "testing"]
AppVersionStatus = Literal["validated", "deployed", "superseded", "rejected"]
DeploymentEnvironment = Literal["test"]
DeploymentStatus = Literal["queued", "running", "succeeded", "failed"]
RepoStatus = Literal["pending", "ready", "failed"]


class RepoProvisionData(BaseModel):
    status: RepoStatus = Field(description="pending：尚未建立；ready：已建立；failed：上次建立失敗")
    attempts: int = Field(description="已嘗試建立幾次")
    last_error_code: str | None = Field(description="上次失敗的原因代碼，例如 GIT_UNAVAILABLE")
    last_error: str | None = Field(description="上次失敗的說明（不含任何憑證）")
    last_attempt_at: datetime | None
    provisioned_at: datetime | None


class ApplicationData(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    code: str = Field(description="應用代碼，也是 Gitea repo 名稱")
    name: str
    status: ApplicationStatus
    owner: UserRef
    department: DepartmentRef
    test_version_id: uuid.UUID | None
    current_version_id: uuid.UUID | None = Field(description="正式環境版本（Phase 5 才有）")
    gitea_repo: str | None = Field(
        description="Gitea 上的應用 repo（owner/name）；repo、分支保護、Agent token 都完成才有值"
    )
    repo: RepoProvisionData
    can_manage: bool = Field(
        description="能否管理（重建應用 repo 等）：Project owner 或 applications.manage"
    )
    created_at: datetime
    updated_at: datetime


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
    services: dict[str, Any] = Field(description="程式碼服務名稱 → image digest")
    git_commit_hash: str | None
    created_at: datetime


class DeploymentData(BaseModel):
    """部署列表的一筆；不含 plan／log。"""

    id: uuid.UUID
    app_version_id: uuid.UUID
    version: int = Field(description="部署的版本號")
    environment: DeploymentEnvironment
    status: DeploymentStatus
    deployed_by: UserRef | None
    rollback_from: uuid.UUID | None = Field(description="回復部署時，從哪個版本切回來")
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
