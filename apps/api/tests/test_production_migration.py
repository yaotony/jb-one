"""migration 0025 可升可降（P5-e1 #139）：正式環境的欄位與 CHECK、`deployments.triggered_by` 回填、
`app_secrets.environment` 與新 unique、`app_versions.qa_status`、頁面代碼 `test` 的提示。"""

from __future__ import annotations

import asyncpg
import pytest

from tests.conftest import alembic_args, run_tool
from tests.test_agents_migration_seed import _execute, _fetch, _ok, scratch_database

pytestmark = pytest.mark.integration

__all__ = ["scratch_database"]

_SETUP = """
WITH org AS (
    INSERT INTO organizations (code, name) VALUES ('mig25', '測試組織') RETURNING id
), dept AS (
    INSERT INTO departments (organization_id, code, name) SELECT id, 'mig25', '測試部門' FROM org
    RETURNING id
), usr AS (
    INSERT INTO users (employee_no, username, email, department_id)
    SELECT 'M25', 'mig25', 'mig25@example.com', id FROM dept RETURNING id, department_id
), proj AS (
    INSERT INTO projects (name, owner_id, department_id)
    SELECT 'Migration 25', id, department_id FROM usr RETURNING id, owner_id, department_id
), app AS (
    INSERT INTO applications (project_id, code, name, owner_id, department_id)
    SELECT id, 'mig25_app', 'Migration 25', owner_id, department_id FROM proj RETURNING id, owner_id
)
INSERT INTO app_versions (application_id, version, dsl, dsl_version)
SELECT app.id, v.version, v.dsl::jsonb, '1.0'
FROM app, (VALUES (1, '{"pages": [{"code": "test"}]}'), (2, '{}')) AS v(version, dsl)
RETURNING id, application_id, version
"""


async def test_migration_0025_backfills_and_downgrades(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "0024"), url)
    versions = await _fetch(url, _SETUP)
    v1 = next(v["id"] for v in versions if v["version"] == 1)
    v2 = next(v["id"] for v in versions if v["version"] == 2)
    app_id = versions[0]["application_id"]
    [owner] = await _fetch(url, "SELECT owner_id FROM applications")
    user = owner["owner_id"]
    # 四種既有部署：畫面部署、AI（沒有 deployed_by）、自動退回（日誌有 failed_deployment_id）、
    # 手動回復（有 rollback_from，但日誌沒有 failed_deployment_id）
    rows = [
        ("user", f"'{user}'", "NULL", "'[]'"),
        ("agent", "NULL", "NULL", "'[]'"),
        (
            "auto",
            f"'{user}'",
            f"'{v2}'",
            """'[{"event": "queued", "failed_deployment_id": "x"}]'""",
        ),
        ("manual", f"'{user}'", f"'{v2}'", """'[{"event": "queued", "message": "回復"}]'"""),
    ]
    for label, deployed_by, rollback_from, log in rows:
        await _execute(
            url,
            "INSERT INTO deployments (application_id, app_version_id, status, deployed_by, "  # noqa: S608
            f"rollback_from, log, plan) VALUES ('{app_id}', '{v1}', 'succeeded', {deployed_by}, "
            f"""{rollback_from}, {log}::jsonb, '{{"label": "{label}"}}'::jsonb)""",
        )
    await _execute(
        url,
        "INSERT INTO app_secrets (application_id, name, value_ciphertext) "  # noqa: S608
        f"VALUES ('{app_id}', 'ERP_API_KEY', 'gAAAA-ciphertext')",
    )

    result = run_tool(alembic_args("upgrade", "head"), url)
    assert result.returncode == 0, result.stderr
    # 頁面代碼 test 變成保留字：列出受影響的版本，不改資料
    assert "mig25_app" in result.stderr and "v1" in result.stderr

    triggered = {
        r["label"]: r["triggered_by"]
        for r in await _fetch(url, "SELECT plan->>'label' AS label, triggered_by FROM deployments")
    }
    assert triggered == {
        "user": "user",
        "agent": "agent",
        "auto": "auto_rollback",
        "manual": "user",
    }
    [secret] = await _fetch(url, "SELECT environment FROM app_secrets")
    assert secret["environment"] == "test"
    qa = {r["qa_status"] for r in await _fetch(url, "SELECT qa_status FROM app_versions")}
    assert qa == {"not_run"}

    # 正式環境的值都允許；舊的不合法值照樣擋
    published = f"UPDATE applications SET status = 'published', current_version_id = '{v1}'"  # noqa: S608
    await _execute(url, published)
    await _execute(
        url,
        "INSERT INTO deployments (application_id, app_version_id, environment, status, "  # noqa: S608
        f"triggered_by) VALUES ('{app_id}', '{v1}', 'production', 'queued', 'release')",
    )
    with pytest.raises(asyncpg.UniqueViolationError):  # 同一個應用只能有一筆進行中的正式部署
        await _execute(
            url,
            "INSERT INTO deployments (application_id, app_version_id, environment, status, "  # noqa: S608
            f"triggered_by) VALUES ('{app_id}', '{v1}', 'production', 'running', 'release')",
        )
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(url, "UPDATE deployments SET triggered_by = 'robot'")
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(url, "UPDATE deployments SET environment = 'staging'")
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(url, "UPDATE app_versions SET qa_status = 'skipped'")
    with pytest.raises(asyncpg.NotNullViolationError):
        await _execute(
            url,
            "INSERT INTO deployments (application_id, app_version_id, status) "  # noqa: S608
            f"VALUES ('{app_id}', '{v1}', 'queued')",
        )
    # 同一個名稱可以在兩個環境各有一份
    await _execute(
        url,
        "INSERT INTO app_secrets (application_id, environment, name, value_ciphertext) "  # noqa: S608
        f"VALUES ('{app_id}', 'production', 'ERP_API_KEY', 'gAAAA-prod')",
    )
    with pytest.raises(asyncpg.UniqueViolationError):
        await _execute(
            url,
            "INSERT INTO app_secrets (application_id, environment, name, value_ciphertext) "  # noqa: S608
            f"VALUES ('{app_id}', 'production', 'ERP_API_KEY', 'x')",
        )

    _ok(alembic_args("downgrade", "0024"), url)
    environments = {
        r["environment"] for r in await _fetch(url, "SELECT environment FROM deployments")
    }
    assert environments == {"test"}
    [app] = await _fetch(url, "SELECT status, current_version_id FROM applications")
    assert app["status"] == "testing" and app["current_version_id"] is None
    assert len(await _fetch(url, "SELECT 1 FROM app_secrets")) == 1
    columns = await _fetch(
        url,
        "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = "
        "'public' AND table_name IN ('deployments', 'applications', 'app_secrets', "
        "'app_versions') AND column_name IN ('triggered_by', 'rollback_reason', 'backup_path', "
        "'release_request_id', 'published_at', 'qa_status', 'environment')",
    )
    assert {(r["table_name"], r["column_name"]) for r in columns} == {
        ("deployments", "environment")
    }

    _ok(alembic_args("upgrade", "head"), url)
