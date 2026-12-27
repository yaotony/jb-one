"""簽核相關固定表（`approval_instances`、`approval_steps`、`outbox`）的 SQLAlchemy Core 定義。

欄位與 `ddl/fixed_tables.py`（RUNTIME_SCHEMA_VERSION 3）一致。

狀態值：
- `approval_instances.status`：`in_progress`（簽核中）、`approved`（全部步驟完成）、
  `rejected`（被退回）。
- `approval_steps.status`（每位核准人一列）：`waiting`（還沒輪到這一關）、`pending`（等他簽）、
  `approved`、`rejected`（他做的決定）、`skipped`（同群有人簽了、或這一關已經有結果，不需要他簽）、
  `cancelled`（單被退回，還沒簽的都取消）。
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from jb_one_runtime.db import AppTarget

UUID_TYPE = postgresql.UUID(as_uuid=True)

IN_PROGRESS = "in_progress"
APPROVED = "approved"
REJECTED = "rejected"

WAITING = "waiting"
PENDING = "pending"
SKIPPED = "skipped"
CANCELLED = "cancelled"


def instances_table(target: AppTarget) -> sa.TableClause:
    return sa.table(
        "approval_instances",
        sa.column("id", UUID_TYPE),
        sa.column("entity", sa.String),
        sa.column("record_id", UUID_TYPE),
        sa.column("transition", sa.String),
        sa.column("status", sa.String),
        sa.column("current_step", sa.Integer),
        sa.column("requested_by", UUID_TYPE),
        sa.column("requested_department_id", UUID_TYPE),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("completed_at", sa.DateTime(timezone=True)),
        sa.column("from_state", sa.String),
        sa.column("target_state", sa.String),
        sa.column("reject_to", sa.String),
        schema=target.schema,
    )


def steps_table(target: AppTarget) -> sa.TableClause:
    return sa.table(
        "approval_steps",
        sa.column("id", UUID_TYPE),
        sa.column("instance_id", UUID_TYPE),
        sa.column("step_code", sa.String),
        sa.column("seq", sa.Integer),
        sa.column("mode", sa.String),
        sa.column("approver_user_id", UUID_TYPE),
        sa.column("status", sa.String),
        sa.column("comment", sa.Text),
        sa.column("acted_at", sa.DateTime(timezone=True)),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("step_name", sa.String),
        sa.column("step_state", sa.String),
        sa.column("approver_group", sa.Integer),
        sa.column("approver_type", sa.String),
        sa.column("activated_at", sa.DateTime(timezone=True)),
        sa.column("overdue_notified_at", sa.DateTime(timezone=True)),
        schema=target.schema,
    )


def outbox_table(target: AppTarget) -> sa.TableClause:
    return sa.table(
        "outbox",
        sa.column("id", sa.BigInteger),
        sa.column("event_type", sa.String),
        sa.column("payload", postgresql.JSONB),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("published_at", sa.DateTime(timezone=True)),
        sa.column("attempts", sa.Integer),
        schema=target.schema,
    )
