"""服務合約與 skipped 階段（P4-d #52）。

- `specifications.document_type` 增加 `service_contract`：Architect Agent（A03）產出的服務合約，
  `content`（Markdown 說明）與 `structured`（合約 JSON）都有
  （`content_matches_type` 約束本來就允許）。
- `agent_tasks.status` 增加 `skipped`：服務合約沒有任何服務時，程式碼階段（資料庫設計、後端、前端、
  建置與檢查、測試環境部署）由 worker 從 queued 改成 skipped，不參與父任務彙總。
- 降級：skipped 改回 not_implemented、刪除全部服務合約（合約內容會遺失），再還原兩個 CHECK 約束。

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-26 09:00:00.000000+00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TASK_STATUS_CHECK = "ck_agent_tasks_status_valid"
_DOCUMENT_TYPE_CHECK = "ck_specifications_document_type_valid"

_TASK_STATUSES = (
    "'queued', 'running', 'waiting_user', 'succeeded', 'failed', "
    "'cancelled', 'handed_over', 'not_implemented'"
)
_DOCUMENT_TYPES = (
    "'prd', 'srs', 'user_stories', 'acceptance_criteria', 'business_rules', 'structured'"
)


def upgrade() -> None:
    op.drop_constraint(op.f(_TASK_STATUS_CHECK), "agent_tasks", type_="check")
    op.create_check_constraint(
        op.f(_TASK_STATUS_CHECK), "agent_tasks", f"status IN ({_TASK_STATUSES}, 'skipped')"
    )
    op.drop_constraint(op.f(_DOCUMENT_TYPE_CHECK), "specifications", type_="check")
    op.create_check_constraint(
        op.f(_DOCUMENT_TYPE_CHECK),
        "specifications",
        f"document_type IN ({_DOCUMENT_TYPES}, 'service_contract')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f(_TASK_STATUS_CHECK), "agent_tasks", type_="check")
    op.execute("UPDATE agent_tasks SET status = 'not_implemented' WHERE status = 'skipped'")
    op.create_check_constraint(
        op.f(_TASK_STATUS_CHECK), "agent_tasks", f"status IN ({_TASK_STATUSES})"
    )
    op.drop_constraint(op.f(_DOCUMENT_TYPE_CHECK), "specifications", type_="check")
    # supersedes_id 是 ON DELETE SET NULL，刪除合約不影響需求文件
    op.execute("DELETE FROM specifications WHERE document_type = 'service_contract'")
    op.create_check_constraint(
        op.f(_DOCUMENT_TYPE_CHECK), "specifications", f"document_type IN ({_DOCUMENT_TYPES})"
    )
