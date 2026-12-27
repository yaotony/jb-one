"""建立應用版本（Application DSL → `app_versions`，P3-b #81）。

- 先鎖住 `applications` 那一列，同一個應用同時建立版本會排隊，版本號不會重複。
- DSL 一律經 `jb_one_dsl.validate` 驗證，不合格回 422 `DSL_INVALID`，
  `details` 帶每個錯誤的 JSON 路徑（`path`、`code`、`message`）。
- DSL 的 `app.code` 必須等於應用代碼（應用代碼同時是 repo 名稱與之後的 schema 名稱）。
- 版本號＝該應用目前最大版本號 + 1；新版本狀態預設 `validated`。
- 只 `flush`，不 commit（呼叫端決定交易邊界）；也不改 `test_version_id`
  （部署到測試環境是 #82 的事）。
- 程式碼服務（P4-f #54）：沒有指定 `services` 的版本（只改 DSL）**不重新 build**，`services` 與
  `git_commit_hash` 沿用**目前的測試版本**（還沒有測試版本時用最大版本號的那一版）：測試版本是
  正在跑、確定健康的組合，不會沿用到部署失敗被退回的 image。合併 PR 後產生的版本由呼叫端明確
  帶入新的 image digest 與 main commit（DSL 同樣取自測試版本）。
- 資安掃描（P5-c #74）：`scan_status` 由呼叫端依合併建置的 trivy_image 結果帶入；
  版本沒有程式碼服務（`services` 為空）一律 `not_applicable`；只改 DSL 而沿用測試版本的
  `services` 時，image 沒變，掃描狀態也沿用那一版。
"""

from __future__ import annotations

import copy
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import jb_one_dsl
from app.core.errors import AppError
from app.models import Application, AppVersion
from app.schemas.common import ErrorCode


def _invalid(details: list[dict[str, str]]) -> AppError:
    return AppError(
        422,
        ErrorCode.DSL_INVALID,
        f"Application DSL 驗證失敗（{len(details)} 個錯誤）",
        details=list(details),
    )


async def create_app_version(
    session: AsyncSession,
    application_id: uuid.UUID,
    dsl: object,
    *,
    created_by: uuid.UUID | None,
    change_summary: str | None = None,
    source_task_id: uuid.UUID | None = None,
    source_specification_id: uuid.UUID | None = None,
    services: dict[str, Any] | None = None,
    git_commit_hash: str | None = None,
    scan_status: str | None = None,
) -> AppVersion:
    """驗證 DSL 並建立該應用的下一個版本（不 commit）。"""
    application = await session.scalar(
        select(Application)
        .where(Application.id == application_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if application is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到這個應用")

    result = jb_one_dsl.validate(dsl)
    if not result.ok:
        raise _invalid(
            [{"path": i.path, "code": i.code, "message": i.message} for i in result.issues]
        )
    assert isinstance(dsl, dict)  # noqa: S101 - validate 通過代表是 JSON 物件
    if dsl["app"]["code"] != application.code:
        raise _invalid(
            [
                {
                    "path": "$.app.code",
                    "code": "app.code_mismatch",
                    "message": f"DSL 的 app.code 必須是這個應用的代碼 {application.code}",
                }
            ]
        )

    previous = await session.scalar(
        select(AppVersion)
        .where(AppVersion.application_id == application.id)
        .order_by(AppVersion.version.desc())
        .limit(1)
    )
    latest = previous.version if previous is not None else None
    if services is None:
        # 只改 DSL：程式碼服務沿用測試版本（不重新 build，image digest 與 commit 不變）
        base = previous
        if application.test_version_id is not None:
            base = await session.get(AppVersion, application.test_version_id) or previous
        services = copy.deepcopy(base.services) if base is not None else {}
        if git_commit_hash is None and base is not None:
            git_commit_hash = base.git_commit_hash
        if scan_status is None and base is not None:
            scan_status = base.scan_status
    if not services:
        scan_status = "not_applicable"
    stored: dict[str, Any] = copy.deepcopy(dsl)
    assert result.dsl_version is not None  # noqa: S101 - 驗證通過一定有版本
    version = AppVersion(
        application_id=application.id,
        version=(latest or 0) + 1,
        dsl=stored,
        dsl_version=result.dsl_version,
        change_summary=change_summary,
        source_task_id=source_task_id,
        source_specification_id=source_specification_id,
        created_by=created_by,
        services=services,
        git_commit_hash=git_commit_hash,
        scan_status=scan_status or "not_run",
    )
    session.add(version)
    application.updated_at = func.now()
    await session.flush()
    return version
