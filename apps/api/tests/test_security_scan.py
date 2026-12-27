"""資安掃描閘門（P5-c #74）：門檻、例外、DB 過期、findings 與設定 API、權限、稽核。

沿用 `test_code_services.py` 的 world（手動建置、eager、假 Sandbox、假 Gitea）。Sandbox 的
`scan` 以 `Script(scan_findings=...)` 腳本化每一項的 findings；判定門檻與例外的是真的
worker 程式碼。
門檻是全平台單列設定，改過的測試一律在結束時改回 high（測試共用同一個資料庫）。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine

from app.models import SecurityException, SecuritySetting
from jb_one_sandbox import GITLEAKS, SEMGREP, TRIVY_IMAGE, ScanFinding
from jb_one_sandbox.testing import FakeSandbox, Script
from tests.auth_helpers import audit_rows
from tests.test_code_services import SERVICE, World, check_map, world

pytestmark = pytest.mark.integration
__all__ = ["world"]

API = "/api/v1"
SETTINGS = f"{API}/security/settings"
EXCEPTIONS = f"{API}/security/exceptions"

EVAL_HIGH = ScanFinding(SEMGREP, "py-eval-exec", "high", "不可使用 eval", "service/main.py", 12)
MKTEMP_MEDIUM = ScanFinding(SEMGREP, "py-tempfile-mktemp", "medium", "mktemp", "service/x.py", 3)
CVE_CRITICAL = ScanFinding(
    TRIVY_IMAGE,
    "CVE-2026-0001",
    "critical",
    "jinja2 sandbox breakout",
    "opt/venv/lib/jinja2",
    package="jinja2",
    installed_version="3.1.4",
    fixed_version="3.1.6",
)
CVE_UNKNOWN = ScanFinding(TRIVY_IMAGE, "CVE-2026-0002", "unknown", "?", package="libc6")
LEAK = ScanFinding(GITLEAKS, "generic-api-key", "high", "可能的秘密：Generic API Key", "a.py", 2)


async def _execute(database_url: str, stmt: Any) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(stmt)
    finally:
        await engine.dispose()


@pytest.fixture
async def gate(world: World) -> AsyncIterator[World]:
    yield world
    await _execute(
        world.database_url,
        update(SecuritySetting).where(SecuritySetting.id == 1).values(severity_threshold="high"),
    )


async def _build(world: World, script: Script) -> dict[str, Any]:
    world.sandbox = FakeSandbox(default=script)
    with world.worker():
        response = await world.trigger()
    assert response.status_code == 202, response.text
    build: dict[str, Any] = response.json()["data"]
    return build


async def _findings(world: World, build_id: str) -> list[dict[str, Any]]:
    response = await world.owner.get(f"{API}/builds/{build_id}/findings")
    assert response.status_code == 200, response.text
    data: list[dict[str, Any]] = response.json()["data"]
    return data


async def _exception(world: World, **overrides: Any) -> dict[str, Any]:
    body = {
        "application_id": world.application_id,
        "tool": SEMGREP,
        "rule_id": "py-eval-exec",
        "reason": "只在測試資料產生器使用，輸入固定",
        "expires_at": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
        **overrides,
    }
    response = await world.it_admin.post(EXCEPTIONS, body)
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


# ---- 門檻：High 擋下、Medium 放行 ----


async def test_high_finding_blocks_the_build_and_medium_passes(gate: World) -> None:
    world = gate
    blocked = await _build(world, Script(scan_findings={SEMGREP: (EVAL_HIGH, MKTEMP_MEDIUM)}))

    assert blocked["status"] == "failed" and blocked["error_code"] == "CHECKS_FAILED"
    assert check_map(blocked)[SEMGREP] == "failed"
    assert check_map(blocked)[TRIVY_IMAGE] == check_map(blocked)[GITLEAKS] == "passed"
    semgrep = next(c for c in blocked["checks"] if c["name"] == SEMGREP)
    assert semgrep["label"] == "Semgrep（原始碼規則）"
    assert (
        "1 項達到門檻（HIGH 以上）" in semgrep["summary"] and "1 項低於門檻" in semgrep["summary"]
    )
    # 修正迴圈只拿得到擋下的 finding：工具、規則、檔案:行、嚴重度、說明
    assert semgrep["details"] == ["[HIGH] semgrep py-eval-exec service/main.py:12 — 不可使用 eval"]
    assert blocked["failed_checks"] == [SEMGREP]
    findings = await _findings(world, blocked["id"])
    assert [(f["rule_id"], f["severity"], f["exception_id"]) for f in findings] == [
        ("py-eval-exec", "high", None),
        ("py-tempfile-mktemp", "medium", None),
    ]
    assert findings[0]["service_name"] == SERVICE and findings[0]["line"] == 12

    passed = await _build(world, Script(scan_findings={SEMGREP: (MKTEMP_MEDIUM,)}))
    assert passed["status"] == "passed", passed["error_message"]
    assert check_map(passed)[SEMGREP] == "passed"
    assert [f["severity"] for f in await _findings(world, passed["id"])] == ["medium"]


async def test_unknown_never_blocks_and_threshold_change_applies_to_next_build(
    gate: World,
) -> None:
    world = gate
    script = Script(scan_findings={TRIVY_IMAGE: (CVE_UNKNOWN,), SEMGREP: (MKTEMP_MEDIUM,)})
    assert (await _build(world, script))["status"] == "passed"

    response = await world.it_admin.put(SETTINGS, {"severity_threshold": "medium"})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["severity_threshold"] == "medium"
    blocked = await _build(world, script)
    assert blocked["status"] == "failed"
    assert check_map(blocked)[SEMGREP] == "failed" and check_map(blocked)[TRIVY_IMAGE] == "passed"

    [audit] = [
        row
        for row in await audit_rows(world.database_url, action="security.settings.updated")
        if row.user_id == world.it_admin.id
    ]
    assert audit.details["changes"] == [
        {"field": "severity_threshold", "from": "high", "to": "medium"}
    ]


# ---- 例外：命中放行並寫稽核；到期、撤銷後再擋 ----


async def test_exception_lets_the_finding_through_and_is_audited(gate: World) -> None:
    world = gate
    exception = await _exception(world)
    assert exception["status"] == "active" and exception["application_code"]

    build = await _build(world, Script(scan_findings={SEMGREP: (EVAL_HIGH,)}))

    assert build["status"] == "passed", build["error_message"]
    semgrep = next(c for c in build["checks"] if c["name"] == SEMGREP)
    assert "1 項已例外放行" in semgrep["summary"]
    [finding] = await _findings(world, build["id"])
    assert finding["exception_id"] == exception["id"]

    created = [
        r
        for r in await audit_rows(world.database_url, action="security.exception.created")
        if r.resource_id == exception["id"]
    ]
    assert created and created[0].user_id == world.it_admin.id
    details = created[0].details
    assert (details["tool"], details["rule_id"]) == (SEMGREP, "py-eval-exec")
    assert details["reason"] and details["expires_at"]
    assert details["application_id"] == world.application_id
    applied = [
        r
        for r in await audit_rows(world.database_url, action="security.exception.applied")
        if r.resource_id == build["id"]
    ]
    assert applied and applied[0].details["exception_ids"] == [exception["id"]]
    assert applied[0].details["rules"] == ["semgrep:py-eval-exec"]


async def test_exception_with_package_only_matches_that_package(gate: World) -> None:
    world = gate
    await _exception(world, tool=TRIVY_IMAGE, rule_id="CVE-2026-0001", package="other-pkg")
    blocked = await _build(world, Script(scan_findings={TRIVY_IMAGE: (CVE_CRITICAL,)}))
    assert blocked["status"] == "failed" and check_map(blocked)[TRIVY_IMAGE] == "failed"
    trivy = next(c for c in blocked["checks"] if c["name"] == TRIVY_IMAGE)
    assert "套件 jinja2 3.1.4，修正版本 3.1.6" in trivy["details"][0]

    await _exception(world, tool=TRIVY_IMAGE, rule_id="CVE-2026-0001", package="jinja2")
    assert (await _build(world, Script(scan_findings={TRIVY_IMAGE: (CVE_CRITICAL,)})))[
        "status"
    ] == "passed"


async def test_expired_and_revoked_exceptions_block_again(gate: World) -> None:
    world = gate
    script = Script(scan_findings={SEMGREP: (EVAL_HIGH,)})
    exception = await _exception(world)
    assert (await _build(world, script))["status"] == "passed"

    # 到期：把建立與到期時間一起往前移（CHECK 以 created_at 起算 90 天）
    past = datetime.now(UTC) - timedelta(days=10)
    await _execute(
        world.database_url,
        update(SecurityException)
        .where(SecurityException.id == uuid.UUID(exception["id"]))
        .values(created_at=past - timedelta(days=1), expires_at=past),
    )
    listed = await world.it_admin.get(EXCEPTIONS, application_id=world.application_id)
    assert {e["id"]: e["status"] for e in listed.json()["data"]}[exception["id"]] == "expired"
    expired_build = await _build(world, script)
    assert expired_build["status"] == "failed" and check_map(expired_build)[SEMGREP] == "failed"

    # 撤銷：新例外先放行，撤銷後下一次建置再擋
    second = await _exception(world)
    assert (await _build(world, script))["status"] == "passed"
    revoked = await world.it_admin.delete(f"{EXCEPTIONS}/{second['id']}")
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["data"]["status"] == "revoked"
    assert revoked.json()["data"]["revoked_by"]["id"] == str(world.it_admin.id)
    again = await world.it_admin.delete(f"{EXCEPTIONS}/{second['id']}")
    assert again.status_code == 409
    assert (await _build(world, script))["status"] == "failed"

    [audit] = [
        r
        for r in await audit_rows(world.database_url, action="security.exception.revoked")
        if r.resource_id == second["id"]
    ]
    assert audit.user_id == world.it_admin.id and audit.details["rule_id"] == "py-eval-exec"


async def test_exception_validation(gate: World) -> None:
    world = gate
    base = {
        "application_id": world.application_id,
        "tool": SEMGREP,
        "rule_id": "py-eval-exec",
        "reason": "理由",
        "expires_at": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
    }
    too_late = (datetime.now(UTC) + timedelta(days=91)).isoformat()
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    for body in (
        {**base, "expires_at": too_late},
        {**base, "expires_at": past},
        {**base, "reason": "   "},
        {key: value for key, value in base.items() if key != "reason"},
        {key: value for key, value in base.items() if key != "expires_at"},
        {**base, "tool": "bandit"},
        {**base, "expires_at": "2027-01-01T00:00:00"},  # 沒有時區
    ):
        response = await world.it_admin.post(EXCEPTIONS, body)
        assert response.status_code == 422, (body, response.text)
    missing = await world.it_admin.post(EXCEPTIONS, {**base, "application_id": str(uuid.uuid4())})
    assert missing.status_code == 404
    unknown = await world.it_admin.delete(f"{EXCEPTIONS}/{uuid.uuid4()}")
    assert unknown.status_code == 404


# ---- 弱點資料庫過期：擋下並帶 SECURITY_DB_STALE ----


async def test_stale_vulnerability_db_blocks_with_security_db_stale(gate: World) -> None:
    world = gate
    build = await _build(world, Script(trivy_db_stale=True))

    assert build["status"] == "failed"
    assert build["error_code"] == "SECURITY_DB_STALE"
    assert "security_db_refresh" in build["error_message"]
    assert check_map(build)[TRIVY_IMAGE] == "error"
    assert build["failed_checks"] == [TRIVY_IMAGE]
    # Gitea 狀態檢查回報 error（平台問題，不是程式碼的錯）
    statuses = world.fake.repo(world.repo).statuses
    assert statuses[build["git_commit"]]["jb-one/checks"] == "error"


async def test_scan_tool_failure_is_a_platform_error(gate: World) -> None:
    world = gate
    build = await _build(world, Script(scan_errors={GITLEAKS: "gitleaks 當掉"}))
    assert build["status"] == "failed" and build["error_code"] == "SANDBOX_UNAVAILABLE"
    assert check_map(build)[GITLEAKS] == "error" and "gitleaks" in build["error_message"]

    unavailable = await _build(world, Script(scan_unavailable="找不到資安掃描 image"))
    assert unavailable["error_code"] == "SANDBOX_UNAVAILABLE"
    assert {check_map(unavailable)[n] for n in (SEMGREP, TRIVY_IMAGE, GITLEAKS)} == {"error"}


# ---- API：可見性、權限、最近掃描 ----


async def test_findings_follow_application_visibility(gate: World) -> None:
    world = gate
    build = await _build(world, Script(scan_findings={SEMGREP: (EVAL_HIGH,), GITLEAKS: (LEAK,)}))

    hidden = await world.outsider.get(f"{API}/builds/{build['id']}/findings")
    assert hidden.status_code == 404
    assert (await world.nobody.get(f"{API}/builds/{build['id']}/findings")).status_code == 403
    assert (await world.member.get(f"{API}/builds/{build['id']}/findings")).status_code == 200
    assert (await world.auditor.get(f"{API}/builds/{build['id']}/findings")).status_code == 200

    listed = await world.member.get(
        f"{API}/security/findings", application_id=world.application_id, severity="high"
    )
    assert listed.status_code == 200, listed.text
    assert {f["rule_id"] for f in listed.json()["data"]} >= {"py-eval-exec", "generic-api-key"}
    assert listed.json()["meta"]["total"] >= 2
    by_tool = await world.member.get(
        f"{API}/security/findings", application_id=world.application_id, tool=GITLEAKS
    )
    assert {f["tool"] for f in by_tool.json()["data"]} == {GITLEAKS}
    other = await world.outsider.get(
        f"{API}/security/findings", application_id=world.application_id
    )
    assert other.status_code == 404
    mine = await world.outsider.get(f"{API}/security/findings")
    assert mine.status_code == 200
    assert all(f["application_id"] != world.application_id for f in mine.json()["data"])

    scans = await world.member.get(f"{API}/security/scans")
    assert scans.status_code == 200, scans.text
    [scan] = [s for s in scans.json()["data"] if s["service_id"] == world.service_id]
    assert scan["build_id"] == build["id"] and scan["scan_status"] == "failed"
    assert scan["project_id"] == world.project_id
    assert scan["finding_counts"]["high"] == 2 and scan["excepted_count"] == 0
    assert {c["name"] for c in scan["checks"]} == {SEMGREP, TRIVY_IMAGE, GITLEAKS}
    outsider_scans = await world.outsider.get(f"{API}/security/scans")
    assert all(s["service_id"] != world.service_id for s in outsider_scans.json()["data"])


async def test_settings_and_exceptions_require_security_manage(gate: World) -> None:
    world = gate
    readable = await world.owner.get(SETTINGS)
    assert readable.status_code == 200
    assert readable.json()["data"] == {
        **readable.json()["data"],
        "severity_threshold": "high",
        "can_manage": False,
    }
    assert (await world.it_admin.get(SETTINGS)).json()["data"]["can_manage"] is True

    exception = await _exception(world)
    for actor in (world.owner, world.member, world.auditor):
        assert (await actor.put(SETTINGS, {"severity_threshold": "low"})).status_code == 403
        assert (await actor.get(EXCEPTIONS)).status_code == 403
        body = {
            "application_id": world.application_id,
            "tool": SEMGREP,
            "rule_id": "x",
            "reason": "r",
            "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        }
        assert (await actor.post(EXCEPTIONS, body)).status_code == 403
        assert (await actor.delete(f"{EXCEPTIONS}/{exception['id']}")).status_code == 403
    invalid = await world.it_admin.put(SETTINGS, {"severity_threshold": "unknown"})
    assert invalid.status_code == 422
    assert (await world.owner.get(SETTINGS)).json()["data"]["severity_threshold"] == "high"
