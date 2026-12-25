"""Application、版本、部署、應用角色指派、應用 repo、部門主管（P4-a #47；欄位依 Phase 3 #44）。

- `applications`：一個 Project 一個（`project_id` unique，ADR-0003）、`code` unique；
  #47 另加 `gitea_repo`。`test_version_id`／`current_version_id` 指向 `app_versions`
  （循環 FK，最後才加）。
- `app_versions`：`dsl` JSONB、遞增 `version`；#47 另加 `services` JSONB 與 `git_commit_hash`。
- `deployments`：環境目前只有 `test`；`plan`／`log` JSONB。
- `app_role_assignments`：`user_id`／`department_id`／`platform_role_code` 三選一（CHECK）。
- `app_repositories`：應用 repo 的建立狀態與加密的 Agent token（不放在 `applications`，
  之後的 runtime 資料庫角色只能讀 `applications`）。
- `departments.manager_user_id`：可空，部門主管。
- 回填：每個既有 Project 建一個 Application（名稱、負責人、部門沿用 Project；代碼由名稱轉 slug
  加 Project id 前 6 碼，重複時再加長）與一筆 `pending` 的 `app_repositories`，之後用
  `POST /applications/{id}/repo/provision` 建 repo。
- 降級：刪除上述資料表與欄位（應用、版本、部署、角色指派、加密 token 全部遺失）。

Revision ID: 0009
Revises: 0007
Create Date: 2026-12-25 12:00:00.000000+00:00
"""

import re
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
# #69 的 0008（event_outbox）若先合併，改成 "0008" 並重跑 alembic check
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CODE_MAX = 40
_SUFFIX_HEX = 6


def _timestamps() -> list[sa.Column[object]]:
    return [
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    ]


def _slug(name: str) -> str:
    """與 apps/api/app/services/applications.py 的 `slugify` 相同規則。

    migration 不引用 app 程式，所以複製一份。
    """
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    if not slug:
        return "app"
    if not slug[0].isalpha():
        slug = f"app_{slug}"
    return slug[: _CODE_MAX - _SUFFIX_HEX - 1].rstrip("_")


def _backfill() -> None:
    bind = op.get_bind()
    projects = bind.execute(
        sa.text(
            "SELECT p.id, p.name, p.owner_id, p.department_id FROM projects p "
            "WHERE NOT EXISTS (SELECT 1 FROM applications a WHERE a.project_id = p.id) "
            "ORDER BY p.created_at, p.id"
        )
    ).all()
    used = {row[0] for row in bind.execute(sa.text("SELECT code FROM applications")).all()}
    for project_id, name, owner_id, department_id in projects:
        base = _slug(name)
        hex_id = uuid.UUID(str(project_id)).hex
        code = f"{base}_{hex_id[:_SUFFIX_HEX]}"
        length = _SUFFIX_HEX
        while code in used:
            length += 2
            code = f"{base[: _CODE_MAX - length - 1].rstrip('_')}_{hex_id[:length]}"
        used.add(code)
        application_id = bind.execute(
            sa.text(
                "INSERT INTO applications (project_id, code, name, owner_id, department_id) "
                "VALUES (:project_id, :code, :name, :owner_id, :department_id) RETURNING id"
            ),
            {
                "project_id": project_id,
                "code": code,
                "name": name,
                "owner_id": owner_id,
                "department_id": department_id,
            },
        ).scalar_one()
        bind.execute(
            sa.text("INSERT INTO app_repositories (application_id) VALUES (:application_id)"),
            {"application_id": application_id},
        )


def upgrade() -> None:
    op.add_column("departments", sa.Column("manager_user_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_departments_manager_user_id_users"),
        "departments",
        "users",
        ["manager_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        op.f("ix_departments_manager_user_id"), "departments", ["manager_user_id"], unique=False
    )

    op.create_table(
        "applications",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="draft", nullable=False),
        sa.Column("test_version_id", sa.Uuid(), nullable=True),
        sa.Column("current_version_id", sa.Uuid(), nullable=True),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("department_id", sa.Uuid(), nullable=False),
        sa.Column("gitea_repo", sa.String(length=200), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(
            "status IN ('draft', 'testing')", name=op.f("ck_applications_status_valid")
        ),
        sa.CheckConstraint(
            "code ~ '^[a-z][a-z0-9_]{1,39}$'", name=op.f("ck_applications_code_format")
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_applications_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_applications_owner_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["department_id"],
            ["departments.id"],
            name=op.f("fk_applications_department_id_departments"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_applications")),
        sa.UniqueConstraint("project_id", name=op.f("uq_applications_project_id")),
        sa.UniqueConstraint("code", name=op.f("uq_applications_code")),
        sa.UniqueConstraint("gitea_repo", name=op.f("uq_applications_gitea_repo")),
    )
    op.create_index(op.f("ix_applications_owner_id"), "applications", ["owner_id"], unique=False)
    op.create_index(
        op.f("ix_applications_department_id"), "applications", ["department_id"], unique=False
    )

    op.create_table(
        "app_versions",
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("dsl", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("dsl_version", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="validated", nullable=False),
        sa.Column("change_summary", sa.Text(), nullable=True),
        sa.Column("source_task_id", sa.Uuid(), nullable=True),
        sa.Column("source_specification_id", sa.Uuid(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column(
            "services",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("git_commit_hash", sa.String(length=64), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(
            "status IN ('validated', 'deployed', 'superseded', 'rejected')",
            name=op.f("ck_app_versions_status_valid"),
        ),
        sa.CheckConstraint("version > 0", name=op.f("ck_app_versions_version_positive")),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name=op.f("fk_app_versions_application_id_applications"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_task_id"],
            ["agent_tasks.id"],
            name=op.f("fk_app_versions_source_task_id_agent_tasks"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["source_specification_id"],
            ["specifications.id"],
            name=op.f("fk_app_versions_source_specification_id_specifications"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_app_versions_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_app_versions")),
        sa.UniqueConstraint(
            "application_id", "version", name=op.f("uq_app_versions_application_id_version")
        ),
    )
    op.create_index(
        op.f("ix_app_versions_source_task_id"), "app_versions", ["source_task_id"], unique=False
    )
    op.create_index(
        op.f("ix_app_versions_source_specification_id"),
        "app_versions",
        ["source_specification_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_app_versions_created_by"), "app_versions", ["created_by"], unique=False
    )

    for column in ("test_version_id", "current_version_id"):
        op.create_foreign_key(
            op.f(f"fk_applications_{column}_app_versions"),
            "applications",
            "app_versions",
            [column],
            ["id"],
            ondelete="SET NULL",
        )

    op.create_table(
        "deployments",
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("app_version_id", sa.Uuid(), nullable=False),
        sa.Column("environment", sa.String(length=20), server_default="test", nullable=False),
        sa.Column("status", sa.String(length=20), server_default="queued", nullable=False),
        sa.Column(
            "plan",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "log",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("deployed_by", sa.Uuid(), nullable=True),
        sa.Column("rollback_from", sa.Uuid(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(
            "environment IN ('test')", name=op.f("ck_deployments_environment_valid")
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name=op.f("ck_deployments_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name=op.f("fk_deployments_application_id_applications"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["app_version_id"],
            ["app_versions.id"],
            name=op.f("fk_deployments_app_version_id_app_versions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["deployed_by"],
            ["users.id"],
            name=op.f("fk_deployments_deployed_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["rollback_from"],
            ["app_versions.id"],
            name=op.f("fk_deployments_rollback_from_app_versions"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_deployments")),
    )
    op.create_index(
        "ix_deployments_application_id_created_at",
        "deployments",
        ["application_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_deployments_app_version_id"), "deployments", ["app_version_id"], unique=False
    )
    op.create_index(
        op.f("ix_deployments_deployed_by"), "deployments", ["deployed_by"], unique=False
    )

    op.create_table(
        "app_role_assignments",
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("role_code", sa.String(length=48), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("department_id", sa.Uuid(), nullable=True),
        sa.Column("platform_role_code", sa.String(length=50), nullable=True),
        sa.Column(
            "include_descendants", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        *_timestamps(),
        sa.CheckConstraint(
            "num_nonnulls(user_id, department_id, platform_role_code) = 1",
            name=op.f("ck_app_role_assignments_exactly_one_target"),
        ),
        sa.CheckConstraint(
            "NOT include_descendants OR department_id IS NOT NULL",
            name=op.f("ck_app_role_assignments_descendants_need_department"),
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name=op.f("fk_app_role_assignments_application_id_applications"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_app_role_assignments_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["department_id"],
            ["departments.id"],
            name=op.f("fk_app_role_assignments_department_id_departments"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["platform_role_code"],
            ["roles.code"],
            name=op.f("fk_app_role_assignments_platform_role_code_roles"),
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_app_role_assignments")),
    )
    op.create_index(
        "uq_app_role_assignments_target",
        "app_role_assignments",
        ["application_id", "role_code", "user_id", "department_id", "platform_role_code"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    for column in ("user_id", "department_id", "platform_role_code"):
        op.create_index(
            op.f(f"ix_app_role_assignments_{column}"),
            "app_role_assignments",
            [column],
            unique=False,
        )

    op.create_table(
        "app_repositories",
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_error_code", sa.String(length=50), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("provisioned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("agent_username", sa.String(length=100), nullable=True),
        sa.Column("token_name", sa.String(length=100), nullable=True),
        sa.Column("token_ciphertext", sa.Text(), nullable=True),
        sa.Column("token_created_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(
            "status IN ('pending', 'ready', 'failed')",
            name=op.f("ck_app_repositories_status_valid"),
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_app_repositories_attempts_non_negative")),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name=op.f("fk_app_repositories_application_id_applications"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_app_repositories")),
        sa.UniqueConstraint("application_id", name=op.f("uq_app_repositories_application_id")),
    )

    _backfill()


def downgrade() -> None:
    op.drop_table("app_repositories")
    for column in ("platform_role_code", "department_id", "user_id"):
        op.drop_index(op.f(f"ix_app_role_assignments_{column}"), table_name="app_role_assignments")
    op.drop_index(
        "uq_app_role_assignments_target",
        table_name="app_role_assignments",
        postgresql_nulls_not_distinct=True,
    )
    op.drop_table("app_role_assignments")
    op.drop_index(op.f("ix_deployments_deployed_by"), table_name="deployments")
    op.drop_index(op.f("ix_deployments_app_version_id"), table_name="deployments")
    op.drop_index("ix_deployments_application_id_created_at", table_name="deployments")
    op.drop_table("deployments")
    for column in ("current_version_id", "test_version_id"):
        op.drop_constraint(
            op.f(f"fk_applications_{column}_app_versions"), "applications", type_="foreignkey"
        )
    op.drop_index(op.f("ix_app_versions_created_by"), table_name="app_versions")
    op.drop_index(op.f("ix_app_versions_source_specification_id"), table_name="app_versions")
    op.drop_index(op.f("ix_app_versions_source_task_id"), table_name="app_versions")
    op.drop_table("app_versions")
    op.drop_index(op.f("ix_applications_department_id"), table_name="applications")
    op.drop_index(op.f("ix_applications_owner_id"), table_name="applications")
    op.drop_table("applications")
    op.drop_index(op.f("ix_departments_manager_user_id"), table_name="departments")
    op.drop_constraint(
        op.f("fk_departments_manager_user_id_users"), "departments", type_="foreignkey"
    )
    op.drop_column("departments", "manager_user_id")
