"""`llm_calls.metadata`（P4-e #53）。

程式碼生成類的模型呼叫要能依階段與服務追溯成本：`metadata` 是 JSONB，目前放
`stage`（requirement、architecture、database、backend、frontend…）與 `service`（程式碼服務名稱），
由 AI Gateway 從 `RequestMetadata` 寫入；不含 prompt 或回應內容。既有紀錄補空物件。

降級：直接刪欄位（追溯標籤會遺失，Token 與成本紀錄不受影響）。

Revision ID: 0017
Revises: 0010
Create Date: 2026-12-26 12:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0017"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "llm_calls",
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("llm_calls", "metadata")
