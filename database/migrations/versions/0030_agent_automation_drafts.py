"""Workflow Agent 產生的自動化流程草稿（P6-g2，#72）。

`automation_flows` 加三個欄位（都可為 NULL，既有流程不受影響）：

- `source_task_id`：產生這條流程（或它最新一版）的生成任務（父任務），`agent_tasks` SET NULL。
- `agent_key`：Agent 給的流程代碼；同一個 Project 內唯一（partial unique，NULL 不算），
  修改需求時 Agent 交回同一個 key → 平台產新版本，而不是再建一條。只有 `source='agent'` 能有值。
- `agent_spec`：Agent 交的流程規格（觸發、節點圖、需要的外部連線、需人工提供的項目），JSONB；
  給下一次修改當上下文、給工作區右欄與流程詳情顯示。不含 secret 與任何應用資料。

降級：刪三個欄位（索引、約束一起）。

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-28 18:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0030"
down_revision: str | Sequence[str] | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "automation_flows"
_KEY_INDEX = "uq_automation_flows_project_agent_key"
_KEY_WHERE = sa.text("agent_key IS NOT NULL")


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("source_task_id", sa.Uuid(), nullable=True))
    op.add_column(_TABLE, sa.Column("agent_key", sa.String(length=64), nullable=True))
    op.add_column(
        _TABLE,
        sa.Column("agent_spec", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_automation_flows_source_task_id_agent_tasks"),
        _TABLE,
        "agent_tasks",
        ["source_task_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(op.f("ix_automation_flows_source_task_id"), _TABLE, ["source_task_id"])
    op.create_index(
        _KEY_INDEX, _TABLE, ["project_id", "agent_key"], unique=True, postgresql_where=_KEY_WHERE
    )
    op.create_check_constraint(
        op.f("ck_automation_flows_agent_key_source"),
        _TABLE,
        "agent_key IS NULL OR source = 'agent'",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_automation_flows_agent_key_source"), _TABLE, type_="check")
    op.drop_index(_KEY_INDEX, table_name=_TABLE, postgresql_where=_KEY_WHERE)
    op.drop_index(op.f("ix_automation_flows_source_task_id"), table_name=_TABLE)
    op.drop_constraint(
        op.f("fk_automation_flows_source_task_id_agent_tasks"), _TABLE, type_="foreignkey"
    )
    op.drop_column(_TABLE, "agent_spec")
    op.drop_column(_TABLE, "agent_key")
    op.drop_column(_TABLE, "source_task_id")
