"""Metadata Runtime 直接寫平台事件 outbox（P6-a2，#68；ADR-0021）。

runtime 的資料異動與簽核事件（`record.*`、`approval.*`）在**同一個應用交易**裡寫進
`event_outbox`（交易內暫時 `SET LOCAL ROLE NONE` 回到登入角色 `runtime`），由既有的
event-dispatcher 簽章後送到 n8n。這個 migration 只給 `runtime` 最小的權限：

- `event_outbox`：INSERT，**只限**欄位 `id`、`event_type`、`occurred_at`、`project_id`、
  `actor_user_id`、`payload`、`target_flow_id`（`status`、`attempts`、`next_attempt_at`、
  `locked_until`、`delivered_at`、`last_error` 用預設值，runtime 改不到）。沒有 SELECT、UPDATE、
  DELETE：看不到、也改不了別人的事件與投遞狀態。
- `automation_flows`：SELECT，只限欄位 `id`、`project_id`、`trigger_event_type`、`status`、
  `created_at`（為訂閱的 active 流程寫副本，同 `app/services/events.emit_event`）。
- `event_outbox` 啟用 Row Level Security，policy `runtime_app_events` 只允許 `runtime` INSERT：
  `event_type` 是 `record.%` 或 `approval.%`；`project_id` 是某個應用所屬的 Project；
  `target_flow_id` 為 NULL（廣播），或是同 Project、同觸發型別、active 的流程（副本）。
  所以 runtime 即使被攻破，也偽造不了 `release.*`、`specification.confirmed` 等平台事件，
  也不能把事件塞給別的 Project 的流程。平台擁有者（api、worker、event-dispatcher 目前用的
  superuser，也是表的擁有者）不受 RLS 影響；之後拆出非擁有者的受限帳號時，要為它另加 policy
  （`docs/SECURITY.md` 風險表）。

- 不動 ORM 模型（權限與 RLS 不在 metadata 裡），`alembic check` 仍應是「No new upgrade operations
  detected」。
- 降級：刪 policy、關 RLS、收回上述權限。
- 平台備份（`pg_dump`）會帶這個 policy，policy 引用的 `runtime` 是 cluster 層級的角色、不在備份裡；
  還原演練會先從備份列出 policy 引用的角色並補建成 NOLOGIN（`jb_one_worker/backups/drill.py`）。

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-27 10:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | Sequence[str] | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# SQL 一律寫成字面字串（沒有任何組字串），欄位清單與 policy 名稱改了要同時改升級與降級


def upgrade() -> None:
    op.execute(
        sa.text(
            "GRANT INSERT (id, event_type, occurred_at, project_id, actor_user_id, payload, "
            "target_flow_id) ON TABLE event_outbox TO runtime"
        )
    )
    op.execute(
        sa.text(
            "GRANT SELECT (id, project_id, trigger_event_type, status, created_at) "
            "ON TABLE automation_flows TO runtime"
        )
    )
    op.execute(sa.text("ALTER TABLE event_outbox ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.text("DROP POLICY IF EXISTS runtime_app_events ON event_outbox"))
    op.execute(
        sa.text(
            """
            CREATE POLICY runtime_app_events ON event_outbox
            AS PERMISSIVE FOR INSERT TO runtime
            WITH CHECK (
                (event_type LIKE 'record.%' OR event_type LIKE 'approval.%')
                AND project_id IS NOT NULL
                AND EXISTS (
                    SELECT 1 FROM applications a WHERE a.project_id = event_outbox.project_id
                )
                AND (
                    target_flow_id IS NULL
                    OR EXISTS (
                        SELECT 1 FROM automation_flows f
                        WHERE f.id = event_outbox.target_flow_id
                          AND f.project_id = event_outbox.project_id
                          AND f.trigger_event_type = event_outbox.event_type
                          AND f.status = 'active'
                    )
                )
            )
            """
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DROP POLICY IF EXISTS runtime_app_events ON event_outbox"))
    op.execute(sa.text("ALTER TABLE event_outbox DISABLE ROW LEVEL SECURITY"))
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'runtime') THEN
                    REVOKE INSERT (id, event_type, occurred_at, project_id, actor_user_id,
                                   payload, target_flow_id) ON TABLE event_outbox FROM runtime;
                    REVOKE SELECT (id, project_id, trigger_event_type, status, created_at)
                        ON TABLE automation_flows FROM runtime;
                END IF;
            END
            $$
            """
        )
    )
