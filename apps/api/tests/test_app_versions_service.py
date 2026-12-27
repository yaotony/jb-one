"""`create_app_version` 與 `import_example_dsl.py`：驗證、版本號遞增、app.code 一致、錯誤路徑。"""

from __future__ import annotations

import copy
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

import jb_one_dsl
from app.core.errors import AppError
from app.core.permissions import GENERAL_USER
from app.models import AppVersion
from app.services.app_versions import create_app_version
from tests.application_helpers import application_of, dsl_for
from tests.conftest import REPO_ROOT, ClientFactory, create_user, run_tool
from tests.project_helpers import make_project, sign_in

pytestmark = pytest.mark.integration

IMPORT_SCRIPT = Path(REPO_ROOT) / "database" / "seeds" / "import_example_dsl.py"


async def _new_application(database_url: str, make_auth_client: ClientFactory) -> dict[str, object]:
    account = await create_user(database_url, roles=(GENERAL_USER,))
    async with make_auth_client() as client:
        actor = await sign_in(client, account)
        project = await make_project(actor, "版本測試")
        application = await application_of(actor, project)
    return {**application, "_project_id": project["id"], "_owner": account}


async def test_versions_increment_and_keep_original_dsl(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    application = await _new_application(migrated_database, make_auth_client)
    application_id = uuid.UUID(str(application["id"]))
    dsl = dsl_for(str(application["code"]))
    engine = create_async_engine(migrated_database)
    try:
        async with AsyncSession(engine) as session:
            first = await create_app_version(
                session, application_id, dsl, created_by=None, change_summary="第一版"
            )
            second = await create_app_version(session, application_id, dsl, created_by=None)
            assert (first.version, second.version) == (1, 2)
            assert first.dsl_version == "1.0"
            assert first.status == "validated"
            assert first.change_summary == "第一版"
            await session.commit()
        async with AsyncSession(engine) as session:
            rows = list(
                await session.scalars(
                    select(AppVersion)
                    .where(AppVersion.application_id == application_id)
                    .order_by(AppVersion.version)
                )
            )
            assert [row.version for row in rows] == [1, 2]
            assert rows[0].dsl == dsl  # 存呼叫端傳入的原始內容
    finally:
        await engine.dispose()


async def test_scan_status_not_applicable_without_services_and_inherited_for_dsl_only(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    """P5-c #74：沒有程式碼服務的版本 not_applicable；只改 DSL 沿用上一版的 services 與掃描狀態。"""
    application = await _new_application(migrated_database, make_auth_client)
    application_id = uuid.UUID(str(application["id"]))
    dsl = dsl_for(str(application["code"]))
    services = {"report_api": {"image_digest": "sha256:abc", "build_id": str(uuid.uuid4())}}
    engine = create_async_engine(migrated_database)
    try:
        async with AsyncSession(engine) as session:
            dsl_only = await create_app_version(session, application_id, dsl, created_by=None)
            empty = await create_app_version(
                session, application_id, dsl, created_by=None, services={}, scan_status="passed"
            )
            released = await create_app_version(
                session,
                application_id,
                dsl,
                created_by=None,
                services=services,
                scan_status="passed",
            )
            unknown = await create_app_version(
                session, application_id, dsl, created_by=None, services=services
            )
            inherited = await create_app_version(session, application_id, dsl, created_by=None)
            assert dsl_only.scan_status == "not_applicable"
            assert empty.scan_status == "not_applicable"  # 沒有服務一律 not_applicable
            assert released.scan_status == "passed"
            assert unknown.scan_status == "not_run"  # 有服務但呼叫端沒給結果
            # 只改 DSL：沿用最大版本號那一版（還沒有測試版本）的 services 與掃描狀態
            assert inherited.services == services and inherited.scan_status == "not_run"
            await session.commit()
    finally:
        await engine.dispose()


async def test_invalid_dsl_is_rejected_with_json_paths(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    application = await _new_application(migrated_database, make_auth_client)
    application_id = uuid.UUID(str(application["id"]))
    broken = dsl_for(str(application["code"]))
    del broken["entities"][0]["fields"]
    bad_version = {**dsl_for(str(application["code"])), "dsl_version": "9.9"}
    engine = create_async_engine(migrated_database)
    try:
        async with AsyncSession(engine) as session:
            with pytest.raises(AppError) as structure:
                await create_app_version(session, application_id, broken, created_by=None)
            with pytest.raises(AppError) as version:
                await create_app_version(session, application_id, bad_version, created_by=None)
            with pytest.raises(AppError) as not_object:
                await create_app_version(session, application_id, [], created_by=None)
            await session.rollback()
            saved = list(
                await session.scalars(
                    select(AppVersion).where(AppVersion.application_id == application_id)
                )
            )
    finally:
        await engine.dispose()

    for error in (structure.value, version.value, not_object.value):
        assert error.status_code == 422
        assert error.code == "DSL_INVALID"
        assert error.details
        assert all(d["path"].startswith("$") and d["code"] and d["message"] for d in error.details)
    assert any("entities[0]" in d["path"] for d in structure.value.details)
    assert [d["path"] for d in version.value.details] == ["$.dsl_version"]
    assert saved == []  # 驗證失敗不會留下版本


async def test_app_code_must_match_application(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    application = await _new_application(migrated_database, make_auth_client)
    application_id = uuid.UUID(str(application["id"]))
    engine = create_async_engine(migrated_database)
    try:
        async with AsyncSession(engine) as session:
            with pytest.raises(AppError) as mismatch:
                await create_app_version(
                    session, application_id, jb_one_dsl.mvp_example(), created_by=None
                )
            await session.rollback()
            rows = list(
                await session.scalars(
                    select(AppVersion).where(AppVersion.application_id == application_id)
                )
            )
    finally:
        await engine.dispose()
    assert mismatch.value.status_code == 422
    assert mismatch.value.code == "DSL_INVALID"
    assert [d["path"] for d in mismatch.value.details] == ["$.app.code"]
    assert mismatch.value.details[0]["code"] == "app.code_mismatch"
    assert rows == []


async def test_unknown_application_is_404(migrated_database: str) -> None:
    engine = create_async_engine(migrated_database)
    try:
        async with AsyncSession(engine) as session:
            with pytest.raises(AppError) as missing:
                await create_app_version(
                    session, uuid.uuid4(), copy.deepcopy(jb_one_dsl.mvp_example()), created_by=None
                )
    finally:
        await engine.dispose()
    assert missing.value.status_code == 404
    assert missing.value.code == "NOT_FOUND"


async def test_import_example_dsl_script(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    application = await _new_application(migrated_database, make_auth_client)
    project_id = str(application["_project_id"])
    owner = application["_owner"]
    result = run_tool(
        [
            str(IMPORT_SCRIPT),
            "--project-id",
            project_id,
            "--created-by",
            owner.employee_no,  # type: ignore[attr-defined]
        ],
        migrated_database,
    )
    assert result.returncode == 0, result.stderr
    assert f"已建立 {application['code']} v1（app_versions.id=" in result.stdout

    engine = create_async_engine(migrated_database)
    try:
        async with AsyncSession(engine) as session:
            rows = list(
                await session.scalars(
                    select(AppVersion).where(
                        AppVersion.application_id == uuid.UUID(str(application["id"]))
                    )
                )
            )
    finally:
        await engine.dispose()
    assert [row.version for row in rows] == [1]
    assert rows[0].dsl["app"]["code"] == application["code"]
    assert rows[0].created_by == owner.id  # type: ignore[attr-defined]
    assert rows[0].change_summary == "匯入範例 DSL：it_request"

    again = run_tool([str(IMPORT_SCRIPT), "--project-id", project_id], migrated_database)
    assert again.returncode == 0 and "v2" in again.stdout


async def test_import_example_dsl_script_errors(migrated_database: str) -> None:
    missing = run_tool([str(IMPORT_SCRIPT), "--project-id", str(uuid.uuid4())], migrated_database)
    assert missing.returncode != 0
    assert "找不到" in missing.stderr
