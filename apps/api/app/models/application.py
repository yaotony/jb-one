"""Application、版本、部署、應用角色指派、應用 repo（P4-a #47；欄位依 Phase 3 #44 的定義）。

- `applications`：一個 Project 一個 Application（ADR-0003，`project_id` unique），
  建立 Project 時自動建立。`code` 是應用代碼（`^[a-z][a-z0-9_]*$`，2～40 字，
  Application DSL 的 AppCode），也是 Gitea repo 名稱；
  `test_version_id` 指向測試環境目前的版本，`current_version_id` 指向正式環境目前的版本
  （P5-e1 #139；只有 `jb_one_worker.production` 的正式部署會切換）。第一次正式部署成功時狀態改
  `published`、記 `published_at`；之後的測試部署不會把狀態改回 `testing`。
  `gitea_repo`（`owner/name`）在 repo、分支保護、Agent token 全部完成後才填（ADR-0006）。
- `app_versions`：一個版本＝一份 Application DSL（ADR-0001）＋每個程式碼服務的 image digest
  （`services`，ADR-0002）＋應用 repo 的 commit（`git_commit_hash`）。`version` 在同一應用內遞增。
- `deployments`：部署紀錄，環境 `test`／`production`（P5-e1 #139）；`plan`／`log` 存 DDL 計畫與
  執行結果。`triggered_by` 記觸發來源；正式部署另有 `backup_path`（部署前的應用 schema 備份）、
  回復的 `rollback_reason`、發布申請 `release_request_id`（P5-e2 #77 的 FK）。
  同一個應用同時只能有一筆 queued／running 的正式部署（部分唯一索引）。
- `app_role_assignments`：把使用者、部門（可含下層）或平台角色指派到 DSL 宣告的應用角色，三選一。
- `app_repositories`：應用 repo 的建立狀態與加密的 Agent token。獨立成一張表，讓之後只給 worker
  讀（Phase 3 的 `runtime` 資料庫角色只 GRANT `applications`，碰不到這裡）。
- `app_secrets`（P4-f #54）：程式碼服務 manifest 宣告的應用憑證，IT Admin 填寫、加密存放；
  部署時解密後注入服務 container 的環境變數。API 只回名稱與是否已設定。
  依環境（`test`／`production`，P5-e1 #139）分開存放：正式環境的憑證只注入正式 container。
- `app_versions.rollback_safe`（P7-h #60）：觀察期健康檢查失敗時能不能自動回復到上一版（ADR-0008）。
  發布申請算出 `destructive`（DSL 拿掉實體、欄位、選項，ADR-0020 保留不 DROP）時設成 false；
  false 的版本觀察期失敗只開 critical 異常、不自動回復，由人判斷。
- `deployment_observations`（P7-h #60）：正式發布成功後的觀察期，一筆對一筆部署。ops-worker 的
  beat 每 `PROD_OBSERVATION_INTERVAL_SECONDS` 排一次檢查（agents worker 執行）：runtime 的應用健康＋
  各程式碼服務的健康；連續失敗達 `failure_threshold` 次就呼叫 `rollback_production`（或只開異常）。
  狀態機見 `jb_one_worker.observation`。同一個應用同時只能有一筆 `observing`（部分唯一索引）。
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

APPLICATION_STATUSES = ("draft", "testing", "published")
APP_VERSION_STATUSES = ("validated", "deployed", "superseded", "rejected")
# 資安掃描（P5-c #74）：合併建置的 trivy_image 結果；沒有程式碼服務的版本是 not_applicable
APP_VERSION_SCAN_STATUSES = ("not_run", "passed", "failed", "not_applicable")
# QA（P5-b1 寫入、P5-e2 讀取；P5-e1 #139 只建欄位）
APP_VERSION_QA_STATUSES = ("not_run", "running", "passed", "failed")
# 最近一次發布申請算出的變更類型（P5-e2 #77；與 release_requests.change_class 相同）
APP_VERSION_CHANGE_CLASSES = ("dsl_only", "code", "destructive")
DEPLOYMENT_ENVIRONMENTS = ("test", "production")
# 部署的觸發來源（P5-e1 #139）：使用者在畫面操作、AI 任務、發布核准（P5-e2）、部署當下的自動回復、
# 維運（P7-h 觀察期回復等）
DEPLOYMENT_TRIGGERS = ("user", "agent", "release", "auto_rollback", "maintenance")
SECRET_ENVIRONMENTS = ("test", "production")
# waiting_secrets（P4-f #54）：版本缺少應用憑證，停在這裡不啟動 container；
# IT Admin 補齊後自動重新排入
DEPLOYMENT_STATUSES = ("queued", "running", "succeeded", "failed", "waiting_secrets")
# 觀察期（P7-h #60）：observing → passed（期滿）｜rolled_back（自動回復成功）｜rollback_failed
# （回復失敗）｜alerted（rollback_safe=false 或沒有上一版：只開異常）｜superseded（期間內正式版本
# 已被其他部署或回復改變）
OBSERVATION_STATUSES = (
    "observing",
    "passed",
    "rolled_back",
    "rollback_failed",
    "alerted",
    "superseded",
)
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
    # 第一次正式部署成功的時間（P5-e1 #139）
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AppVersion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "app_versions"
    __table_args__ = (
        UniqueConstraint("application_id", "version"),
        CheckConstraint(_in("status", APP_VERSION_STATUSES), name="status_valid"),
        CheckConstraint("version > 0", name="version_positive"),
        CheckConstraint(_in("scan_status", APP_VERSION_SCAN_STATUSES), name="scan_status_valid"),
        CheckConstraint(_in("qa_status", APP_VERSION_QA_STATUSES), name="qa_status_valid"),
        CheckConstraint(
            f"change_class IS NULL OR {_in('change_class', APP_VERSION_CHANGE_CLASSES)}",
            name="change_class_valid",
        ),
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
    qa_status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="not_run")
    # 最近一次發布申請算出的變更類型（P5-e2 #77）；還沒申請過是 NULL
    change_class: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # 觀察期失敗時能不能自動回復（P7-h #60；destructive 為 false，見模組說明）
    rollback_safe: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )


class Deployment(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "deployments"
    __table_args__ = (
        CheckConstraint(_in("environment", DEPLOYMENT_ENVIRONMENTS), name="environment_valid"),
        CheckConstraint(_in("status", DEPLOYMENT_STATUSES), name="status_valid"),
        CheckConstraint(_in("triggered_by", DEPLOYMENT_TRIGGERS), name="triggered_by_valid"),
        Index("ix_deployments_application_id_created_at", "application_id", "created_at"),
        Index(
            "uq_deployments_production_in_progress",
            "application_id",
            unique=True,
            postgresql_where=text("environment = 'production' AND status IN ('queued', 'running')"),
        ),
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
    triggered_by: Mapped[str] = mapped_column(String(20), nullable=False)
    rollback_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 正式部署前 pg_dump 的應用 schema 備份檔（`<BACKUP_DIR>/apps/<code>/<deployment_id>.dump`）
    backup_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # 發布申請（P5-e2 #77）：發布觸發的正式部署與它的自動回復都帶這個值
    release_request_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("release_requests.id", ondelete="SET NULL", use_alter=True),
        nullable=True,
        index=True,
    )


class DeploymentObservation(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """正式發布成功後的觀察期（P7-h #60）；狀態機在 `jb_one_worker.observation`。"""

    __tablename__ = "deployment_observations"
    __table_args__ = (
        CheckConstraint(_in("status", OBSERVATION_STATUSES), name="status_valid"),
        CheckConstraint("failure_threshold >= 1", name="threshold_positive"),
        CheckConstraint("ends_at > started_at", name="window_order"),
        Index(
            "uq_deployment_observations_observing",
            "application_id",
            unique=True,
            postgresql_where=text("status = 'observing'"),
        ),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, index=True
    )
    deployment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("deployments.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    app_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("app_versions.id", ondelete="CASCADE"), nullable=False
    )
    # 發布前的正式版本（自動回復的目標）；第一次發布為 NULL
    previous_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_versions.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="observing")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    failure_threshold: Mapped[int] = mapped_column(Integer, nullable=False)
    checks: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 最近一次檢查的摘要：{healthy, runtime: {...}, services: {名稱: {ok, detail}}, error}
    last_check: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    rollback_deployment_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("deployments.id", ondelete="SET NULL"), nullable=True
    )
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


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
        UniqueConstraint("application_id", "environment", "name"),
        CheckConstraint(f"name ~ '{SECRET_NAME_PATTERN}'", name="name_format"),
        CheckConstraint(_in("environment", SECRET_ENVIRONMENTS), name="environment_valid"),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), nullable=False
    )
    environment: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    value_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
