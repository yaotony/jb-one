"""Application、版本、部署、應用角色指派、應用 repo（P4-a #47；欄位依 Phase 3 #44 的定義）。

- `applications`：一個 Project 一個 Application（ADR-0003，`project_id` unique），
  建立 Project 時自動建立。`code` 是應用代碼（`^[a-z][a-z0-9_]*$`，2～40 字，
  Application DSL 的 AppCode），也是 Gitea repo 名稱；
  `test_version_id` 指向測試環境目前的版本，`current_version_id` 預留給正式環境（Phase 5）。
  `gitea_repo`（`owner/name`）在 repo、分支保護、Agent token 全部完成後才填（ADR-0006）。
- `app_versions`：一個版本＝一份 Application DSL（ADR-0001）＋每個程式碼服務的 image digest
  （`services`，ADR-0002）＋應用 repo 的 commit（`git_commit_hash`）。`version` 在同一應用內遞增。
- `deployments`：部署紀錄，環境目前只有 `test`；`plan`／`log` 存 DDL 計畫與執行結果。
- `app_role_assignments`：把使用者、部門（可含下層）或平台角色指派到 DSL 宣告的應用角色，三選一。
- `app_repositories`：應用 repo 的建立狀態與加密的 Agent token。獨立成一張表，讓之後只給 worker
  讀（Phase 3 的 `runtime` 資料庫角色只 GRANT `applications`，碰不到這裡）。
- `app_secrets`（P4-f #54）：程式碼服務 manifest 宣告的應用憑證，IT Admin 填寫、加密存放；
  部署時解密後注入服務 container 的環境變數。API 只回名稱與是否已設定。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

APPLICATION_STATUSES = ("draft", "testing")
APP_VERSION_STATUSES = ("validated", "deployed", "superseded", "rejected")
# 資安掃描（P5-c #74）：合併建置的 trivy_image 結果；沒有程式碼服務的版本是 not_applicable
APP_VERSION_SCAN_STATUSES = ("not_run", "passed", "failed", "not_applicable")
DEPLOYMENT_ENVIRONMENTS = ("test",)
# waiting_secrets（P4-f #54）：版本缺少應用憑證，停在這裡不啟動 container；
# IT Admin 補齊後自動重新排入
DEPLOYMENT_STATUSES = ("queued", "running", "succeeded", "failed", "waiting_secrets")
SECRET_NAME_PATTERN = "^[A-Z][A-Z0-9_]{1,63}$"  # noqa: S105 - 名稱格式，不是密碼
REPO_STATUSES = ("pending", "ready", "failed")
APP_CODE_PATTERN = "^[a-z][a-z0-9_]{1,39}$"


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Application(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "applications"
    __table_args__ = (
        CheckConstraint(_in("status", APPLICATION_STATUSES), name="status_valid"),
        CheckConstraint(f"code ~ '{APP_CODE_PATTERN}'", name="code_format"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    code: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="draft")
    test_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_versions.id", ondelete="SET NULL", use_alter=True), nullable=True
    )
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_versions.id", ondelete="SET NULL", use_alter=True), nullable=True
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    department_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("departments.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    gitea_repo: Mapped[str | None] = mapped_column(String(200), nullable=True, unique=True)


class AppVersion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "app_versions"
    __table_args__ = (
        UniqueConstraint("application_id", "version"),
        CheckConstraint(_in("status", APP_VERSION_STATUSES), name="status_valid"),
        CheckConstraint("version > 0", name="version_positive"),
        CheckConstraint(_in("scan_status", APP_VERSION_SCAN_STATUSES), name="scan_status_valid"),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    dsl: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    dsl_version: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="validated")
    change_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_specification_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("specifications.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # 程式碼服務名稱 → image digest（ADR-0002；Phase 4 才有內容）
    services: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    git_commit_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    scan_status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="not_run")


class Deployment(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "deployments"
    __table_args__ = (
        CheckConstraint(_in("environment", DEPLOYMENT_ENVIRONMENTS), name="environment_valid"),
        CheckConstraint(_in("status", DEPLOYMENT_STATUSES), name="status_valid"),
        Index("ix_deployments_application_id_created_at", "application_id", "created_at"),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), nullable=False
    )
    app_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("app_versions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    environment: Mapped[str] = mapped_column(String(20), nullable=False, server_default="test")
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="queued")
    plan: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    log: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    deployed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # 回復部署：從哪個版本切回來（app_versions.id）；一般部署為 NULL
    rollback_from: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_versions.id", ondelete="SET NULL"), nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AppRoleAssignment(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "app_role_assignments"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(user_id, department_id, platform_role_code) = 1",
            name="exactly_one_target",
        ),
        CheckConstraint(
            "NOT include_descendants OR department_id IS NOT NULL",
            name="descendants_need_department",
        ),
        Index(
            "uq_app_role_assignments_target",
            "application_id",
            "role_code",
            "user_id",
            "department_id",
            "platform_role_code",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), nullable=False
    )
    role_code: Mapped[str] = mapped_column(String(48), nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    department_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("departments.id", ondelete="CASCADE"), nullable=True, index=True
    )
    platform_role_code: Mapped[str | None] = mapped_column(
        String(50),
        ForeignKey("roles.code", ondelete="CASCADE", onupdate="CASCADE"),
        nullable=True,
        index=True,
    )
    include_descendants: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )


class AppRepository(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """應用 repo 的建立狀態與 Agent token（加密）。`token_ciphertext` 只給 worker 解密使用。"""

    __tablename__ = "app_repositories"
    __table_args__ = (
        CheckConstraint(_in("status", REPO_STATUSES), name="status_valid"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    last_error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    provisioned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    agent_username: Mapped[str | None] = mapped_column(String(100), nullable=True)
    token_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    token_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class AppSecret(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """應用憑證（P4-f #54）。`value_ciphertext` 以 `SecretCipher` 加密，部署時才由 worker 解密。"""

    __tablename__ = "app_secrets"
    __table_args__ = (
        UniqueConstraint("application_id", "name"),
        CheckConstraint(f"name ~ '{SECRET_NAME_PATTERN}'", name="name_format"),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    value_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
