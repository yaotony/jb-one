"""migration 0023（通知偏好、寄送紀錄）、示範流程 seed 與推送時的內部簽章佔位字串（#63）。"""

from __future__ import annotations

import json
import uuid

import asyncpg
import pytest

from app.models import AutomationFlow, AutomationFlowVersion, Project
from app.services.automation_flows import (
    INTERNAL_SECRET_PLACEHOLDER,
    SECRET_PLACEHOLDER,
    build_n8n_workflow,
    validate_definition,
)
from tests.automation_helpers import FLOWS, definition, flow_world
from tests.conftest import (
    REPO_ROOT,
    SEED_SCRIPT,
    TEST_INTERNAL_SECRET,
    ClientFactory,
    alembic_args,
    run_tool,
)
from tests.test_agents_migration_seed import _execute, _fetch, _ok, _tables, scratch_database

__all__ = ["scratch_database"]

TABLES = {"notification_preferences", "notification_deliveries"}
DEMO_FLOW = REPO_ROOT / "integrations" / "n8n" / "workflows" / "jb-one-spec-confirmed-notify.json"

_BAD_CHANNEL = "INSERT INTO notification_preferences (user_id, channel) VALUES ('{user}', 'sms')"
_VERSION_QUERY = (
    "SELECT definition, node_types FROM automation_flow_versions WHERE flow_id = '{flow}'"
)
_SEED_PROJECT = """
WITH usr AS (
    INSERT INTO users (employee_no, username, email, department_id)
    SELECT 'N001', 'notify', 'notify@example.com', id FROM departments WHERE code = 'default'
    RETURNING id, department_id
)
INSERT INTO projects (name, owner_id, department_id)
SELECT '通知示範專案', id, department_id FROM usr RETURNING id
"""


@pytest.mark.integration
async def test_migration_0023_upgrades_and_downgrades(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "0022"), url)
    assert not TABLES & await _tables(url)
    _ok(alembic_args("upgrade", "head"), url)
    assert await _tables(url) >= TABLES

    _ok([str(SEED_SCRIPT)], url)
    [project] = await _fetch(url, _SEED_PROJECT)
    [user] = await _fetch(url, "SELECT id FROM users WHERE employee_no = 'N001'")
    insert = (
        "INSERT INTO notification_preferences (user_id, project_id, event_type, channel, enabled) "
        "VALUES ('{user}', {project}, {event}, 'email', false)"
    )
    await _execute(url, insert.format(user=user["id"], project="NULL", event="NULL"))
    # NULLS NOT DISTINCT：同一組（含 NULL）只能有一列
    with pytest.raises(asyncpg.UniqueViolationError):
        await _execute(url, insert.format(user=user["id"], project="NULL", event="NULL"))
    await _execute(url, insert.format(user=user["id"], project=f"'{project['id']}'", event="NULL"))
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(
            url,
            _BAD_CHANNEL.format(user=user["id"]),
        )
    await _execute(
        url,
        "INSERT INTO notification_deliveries (channel, to_address, status) "
        "VALUES ('email', 'a@example.com', 'sent')",
    )
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(
            url,
            "INSERT INTO notification_deliveries (channel, to_address, status) "
            "VALUES ('email', 'a@example.com', 'bounced')",
        )

    _ok(alembic_args("downgrade", "0022"), url)
    assert not TABLES & await _tables(url)
    _ok(alembic_args("upgrade", "head"), url)
    assert await _tables(url) >= TABLES


@pytest.mark.integration
async def test_seed_demo_flow_is_draft_and_idempotent(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "head"), url)
    output = _ok([str(SEED_SCRIPT)], url)
    assert "略過示範自動化流程" in output
    [project] = await _fetch(url, _SEED_PROJECT)
    smtp_id = uuid.uuid4()
    env = {
        "SEED_DEMO_FLOW_PROJECT_ID": str(project["id"]),
        "SEED_DEMO_FLOW_SMTP_CONNECTION_ID": str(smtp_id),
    }
    first = run_tool([str(SEED_SCRIPT)], url, **env)
    assert first.returncode == 0, first.stderr
    assert "已建立示範自動化流程" in first.stdout
    second = run_tool([str(SEED_SCRIPT)], url, **env)
    assert "示範自動化流程已存在" in second.stdout

    [flow] = await _fetch(
        url,
        "SELECT id, status, source, trigger_event_type, current_version FROM automation_flows",
    )
    assert (flow["status"], flow["source"], flow["trigger_event_type"]) == (
        "draft",
        "manual",
        "specification.confirmed",
    )
    [version] = await _fetch(
        url,
        _VERSION_QUERY.format(flow=flow["id"]),
    )
    definition = json.loads(version["definition"])
    assert str(smtp_id) in json.dumps(definition)
    assert "n8n-nodes-jb-one.jbOneRecipients" in version["node_types"]

    missing = run_tool([str(SEED_SCRIPT)], url, SEED_DEMO_FLOW_PROJECT_ID=str(uuid.uuid4()))
    assert "Project 不存在" in missing.stdout
    bad = run_tool([str(SEED_SCRIPT)], url, SEED_DEMO_FLOW_PROJECT_ID="not-a-uuid")
    assert bad.returncode == 2


def test_demo_flow_passes_whitelist_and_gets_secrets_on_push() -> None:
    raw = json.loads(DEMO_FLOW.read_text(encoding="utf-8"))
    normalized = validate_definition(raw)
    assert normalized.node_types == sorted(
        {
            "n8n-nodes-jb-one.jbOneEventTrigger",
            "n8n-nodes-jb-one.jbOneRecipients",
            "n8n-nodes-jb-one.jbOneSendEmail",
            "n8n-nodes-jb-one.jbOneReportRun",
        }
    )
    recipients = next(n for n in raw["nodes"] if n["type"].endswith("jbOneRecipients"))
    assert recipients["parameters"]["rules"]["rule"] == [
        {"type": "role", "roleCode": "project:owner"}
    ]
    assert "id" not in raw  # n8n-import 依此略過（平台管理的流程）

    flow = AutomationFlow(id=uuid.uuid4(), name="示範", project_id=uuid.uuid4())
    version = AutomationFlowVersion(definition=normalized.definition, version=1)
    project = Project(name="專案")
    pushed = build_n8n_workflow(
        flow, version, project, webhook_secret="w" * 40, internal_secret="i" * 40
    )
    text = json.dumps(pushed, ensure_ascii=False)
    assert INTERNAL_SECRET_PLACEHOLDER not in text
    assert SECRET_PLACEHOLDER not in text
    assert "i" * 40 in text and "w" * 40 in text
    assert str(flow.id) in text  # __JB_ONE_FLOW_ID__
    trigger = next(n for n in pushed["nodes"] if n["type"].endswith("jbOneEventTrigger"))
    assert trigger["parameters"]["path"] == f"jb-one-flows/{flow.id}"

    # 平台沒設定內部簽章金鑰：保留佔位字串（節點會拒絕送出）
    unset = json.dumps(build_n8n_workflow(flow, version, project, webhook_secret=None))
    assert INTERNAL_SECRET_PLACEHOLDER in unset


@pytest.mark.integration
async def test_activate_injects_internal_secret(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    node = {
        "name": "收件人",
        "type": "n8n-nodes-jb-one.jbOneRecipients",
        "parameters": {"internalSecret": INTERNAL_SECRET_PLACEHOLDER},
    }
    async with flow_world(migrated_database, make_auth_client) as world:
        flow = await world.create_flow(definition=definition(node))
        response = await world.activate(flow["id"])
        assert response.status_code == 200, response.text
        [pushed] = world.n8n.bodies("create")
        recipients = next(n for n in pushed["nodes"] if n["name"] == "收件人")
        assert recipients["parameters"]["internalSecret"] == TEST_INTERNAL_SECRET
        # 資料庫只存佔位字串
        stored = await world.admin.get(f"{FLOWS}/{flow['id']}/versions/1")
        assert INTERNAL_SECRET_PLACEHOLDER in json.dumps(stored.json(), ensure_ascii=False)
