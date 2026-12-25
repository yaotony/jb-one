"""把範例 Application DSL 匯入成某個 Project 的應用版本（開發與驗收用）。

流程：找 Project 的 Application → 讀範例並把 `app.code` 改成該應用的代碼 →
`create_app_version`（驗證、版本號 +1）→ commit。DSL 不合格時印出每個錯誤的路徑與說明並以 1 結束。

執行：DATABASE_URL=postgresql+asyncpg://... python database/seeds/import_example_dsl.py \
        --project-id <uuid> [--example it_request] [--created-by <員工編號>] [--change-summary 文字]
（需要 apps/api 的 Python 環境；見 Makefile 的 import-example-dsl／import-example-dsl-local）
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from collections.abc import Sequence

import jb_one_dsl
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import ConfigurationError, load_database_settings
from app.core.errors import AppError
from app.models import Application, User
from app.services.app_versions import create_app_version


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="把範例 DSL 匯入成某個 Project 的應用版本")
    parser.add_argument("--project-id", type=uuid.UUID, required=True, help="Project 的 id（UUID）")
    parser.add_argument(
        "--example", default=jb_one_dsl.MVP_EXAMPLE, help="範例名稱（預設 %(default)s）"
    )
    parser.add_argument("--created-by", default=None, help="建立者的員工編號（選填）")
    parser.add_argument(
        "--change-summary", default=None, help="修改摘要（預設為「匯入範例 DSL：名稱」）"
    )
    return parser.parse_args(argv)


async def import_example(
    database_url: str,
    *,
    project_id: uuid.UUID,
    example: str,
    created_by: str | None,
    change_summary: str | None,
) -> int:
    try:
        dsl = jb_one_dsl.load_example(example)
    except KeyError as exc:
        print(f"匯入失敗：{exc.args[0]}", file=sys.stderr)
        return 1
    engine = create_async_engine(database_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            return await _import(session, dsl, project_id, example, created_by, change_summary)
    finally:
        await engine.dispose()


async def _import(
    session: AsyncSession,
    dsl: dict[str, object],
    project_id: uuid.UUID,
    example: str,
    created_by: str | None,
    change_summary: str | None,
) -> int:
    application = await session.scalar(
        select(Application).where(Application.project_id == project_id)
    )
    if application is None:
        print(f"匯入失敗：找不到 Project {project_id} 的應用", file=sys.stderr)
        return 1
    creator_id: uuid.UUID | None = None
    if created_by is not None:
        creator_id = await session.scalar(select(User.id).where(User.employee_no == created_by))
        if creator_id is None:
            print(f"匯入失敗：找不到員工編號 {created_by}", file=sys.stderr)
            return 1
    app_section = dsl.get("app")
    if isinstance(app_section, dict):
        app_section["code"] = application.code
    try:
        version = await create_app_version(
            session,
            application.id,
            dsl,
            created_by=creator_id,
            change_summary=change_summary or f"匯入範例 DSL：{example}",
        )
    except AppError as exc:
        print(f"匯入失敗：{exc.message}", file=sys.stderr)
        for detail in exc.details or []:
            print(f"  {detail['path']}: {detail['message']}", file=sys.stderr)
        await session.rollback()
        return 1
    await session.commit()
    print(f"已建立 {application.code} v{version.version}（app_versions.id={version.id}）")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        settings = load_database_settings()
    except ConfigurationError as exc:
        print(f"匯入無法執行：{exc}", file=sys.stderr)
        return 2
    return asyncio.run(
        import_example(
            settings.database_url,
            project_id=args.project_id,
            example=args.example,
            created_by=args.created_by,
            change_summary=args.change_summary,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
