"""每個應用 schema 都有的固定表：schema_meta、簽核、異動紀錄、outbox。

`RUNTIME_SCHEMA_VERSION` 記在每筆 `schema_meta`；要改這些表時提高版本號，而且只做加法（新增欄位
或索引），不改既有欄位，讓已部署的 schema 可以平滑升級：首次部署直接建最新版的表；已部署的 schema
在下一次部署時由 `upgrade_operations` 補上缺的欄位（`ADD COLUMN IF NOT EXISTS`，冪等）。

- v1（#82）：初版。
- v2（#84 簽核引擎）：`approval_instances` 加 `from_state`、`target_state`、`reject_to`；
  `approval_steps` 加 `step_name`、`step_state`、`approver_group`、`approver_type`、`activated_at`
  與 `(instance_id, seq)` 索引；`record_history` 加 `transition`、`step_code`。
- v3（#68 逾期提醒）：`approval_steps` 加 `overdue_notified_at`（這一列已經發過 `approval.overdue`，
  同一關只提醒一次）。`outbox` 表自 #68 起只有 QA 環境寫入（測試與正式環境的事件改寫平台的
  `event_outbox`，ADR-0021），表保留不 DROP（ADR-0020）。
"""

from __future__ import annotations

from jb_one_runtime.contracts import DeployOperation
from jb_one_runtime.ddl.sql import qualified, quote

RUNTIME_SCHEMA_VERSION = 3

# 名稱 → (欄位定義, [(索引名稱, 索引定義的 `ON` 之後的部分)])
_FIXED_TABLES: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...] = (
    (
        "schema_meta",
        """
  id bigserial PRIMARY KEY,
  app_version_id uuid NOT NULL,
  version integer NOT NULL,
  dsl_version varchar(20) NOT NULL,
  dsl jsonb NOT NULL,
  physical jsonb NOT NULL,
  ddl jsonb NOT NULL DEFAULT '[]',
  runtime_schema_version integer NOT NULL,
  deployment_id uuid NULL,
  applied_at timestamptz NOT NULL DEFAULT now()""",
        (),
    ),
    (
        "approval_instances",
        """
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  entity varchar(48) NOT NULL,
  record_id uuid NOT NULL,
  transition varchar(48) NOT NULL,
  status varchar(20) NOT NULL,
  current_step integer NOT NULL DEFAULT 0,
  requested_by uuid NOT NULL,
  requested_department_id uuid NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  completed_at timestamptz NULL,
  from_state varchar(48) NULL,
  target_state varchar(48) NULL,
  reject_to varchar(48) NULL""",
        (("ix_approval_instances_record", "(entity, record_id)"),),
    ),
    (
        "approval_steps",
        """
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  instance_id uuid NOT NULL REFERENCES {schema}.approval_instances(id) ON DELETE CASCADE,
  step_code varchar(48) NOT NULL,
  seq integer NOT NULL,
  mode varchar(10) NOT NULL,
  approver_user_id uuid NOT NULL,
  status varchar(20) NOT NULL,
  comment text NULL,
  acted_at timestamptz NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  step_name varchar(200) NULL,
  step_state varchar(48) NULL,
  approver_group integer NOT NULL DEFAULT 0,
  approver_type varchar(30) NULL,
  activated_at timestamptz NULL,
  overdue_notified_at timestamptz NULL""",
        (
            ("ix_approval_steps_approver", "(approver_user_id, status)"),
            ("ix_approval_steps_instance", "(instance_id, seq)"),
        ),
    ),
    (
        "record_history",
        """
  id bigserial PRIMARY KEY,
  entity varchar(48) NOT NULL,
  record_id uuid NOT NULL,
  action varchar(48) NOT NULL,
  actor_id uuid NULL,
  from_state varchar(48) NULL,
  to_state varchar(48) NULL,
  changes jsonb NOT NULL DEFAULT '{}',
  comment text NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  transition varchar(48) NULL,
  step_code varchar(48) NULL""",
        (("ix_record_history_record", "(entity, record_id, created_at)"),),
    ),
    (
        "outbox",
        """
  id bigserial PRIMARY KEY,
  event_type varchar(100) NOT NULL,
  payload jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  published_at timestamptz NULL,
  attempts integer NOT NULL DEFAULT 0""",
        (("ix_outbox_unpublished", "(id) WHERE published_at IS NULL"),),
    ),
)

FIXED_TABLE_NAMES: tuple[str, ...] = tuple(name for name, _, _ in _FIXED_TABLES)


def fixed_table_operations(schema: str) -> list[DeployOperation]:
    """首次部署建立固定表的操作（每張表一個，含它的索引）。"""
    operations: list[DeployOperation] = []
    for name, columns, indexes in _FIXED_TABLES:
        body = columns.replace("{schema}", quote(schema))
        statements = [f"CREATE TABLE {qualified(schema, name)} ({body}\n)"]
        statements += [
            f"CREATE INDEX {quote(index)} ON {qualified(schema, name)} {definition}"
            for index, definition in indexes
        ]
        operations.append(
            DeployOperation(kind="create_fixed_table", target=name, sql=";\n".join(statements))
        )
    return operations


# 版本 → 從前一版升到這一版要補的欄位與索引（表 → [欄位定義]、[(索引名稱, 定義)]）
_UPGRADES: dict[int, tuple[dict[str, tuple[str, ...]], dict[str, tuple[tuple[str, str], ...]]]] = {
    2: (
        {
            "approval_instances": (
                "from_state varchar(48) NULL",
                "target_state varchar(48) NULL",
                "reject_to varchar(48) NULL",
            ),
            "approval_steps": (
                "step_name varchar(200) NULL",
                "step_state varchar(48) NULL",
                "approver_group integer NOT NULL DEFAULT 0",
                "approver_type varchar(30) NULL",
                "activated_at timestamptz NULL",
            ),
            "record_history": (
                "transition varchar(48) NULL",
                "step_code varchar(48) NULL",
            ),
        },
        {"approval_steps": (("ix_approval_steps_instance", "(instance_id, seq)"),)},
    ),
    3: ({"approval_steps": ("overdue_notified_at timestamptz NULL",)}, {}),
}


def upgrade_operations(schema: str, from_version: int) -> list[DeployOperation]:
    """已部署的 schema 從 `from_version` 升到 `RUNTIME_SCHEMA_VERSION` 的操作（冪等、只做加法）。"""
    operations: list[DeployOperation] = []
    for version in range(from_version + 1, RUNTIME_SCHEMA_VERSION + 1):
        columns, indexes = _UPGRADES[version]
        for table in FIXED_TABLE_NAMES:
            statements = [
                f"ALTER TABLE {qualified(schema, table)} ADD COLUMN IF NOT EXISTS {definition}"
                for definition in columns.get(table, ())
            ]
            statements += [
                f"CREATE INDEX IF NOT EXISTS {quote(index)} ON {qualified(schema, table)} "
                f"{definition}"
                for index, definition in indexes.get(table, ())
            ]
            if statements:
                operations.append(
                    DeployOperation(
                        kind="upgrade_fixed_table", target=table, sql=";\n".join(statements)
                    )
                )
    return operations
