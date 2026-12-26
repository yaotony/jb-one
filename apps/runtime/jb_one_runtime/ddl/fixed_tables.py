"""每個應用 schema 都有的固定表（草案）：schema_meta、簽核、異動紀錄、outbox。

`RUNTIME_SCHEMA_VERSION` 記在每筆 `schema_meta`；之後（#84 簽核引擎）要改這些表時提高版本號，
而且只做加法（新增欄位或表），不改既有欄位，讓已部署的 schema 可以平滑升級。
"""

from __future__ import annotations

from jb_one_runtime.contracts import DeployOperation
from jb_one_runtime.ddl.sql import qualified, quote

RUNTIME_SCHEMA_VERSION = 1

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
  completed_at timestamptz NULL""",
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
  created_at timestamptz NOT NULL DEFAULT now()""",
        (("ix_approval_steps_approver", "(approver_user_id, status)"),),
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
  created_at timestamptz NOT NULL DEFAULT now()""",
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
