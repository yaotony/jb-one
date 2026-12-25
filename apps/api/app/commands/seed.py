"""寫入平台基本資料：python -m app.commands.seed

可重複執行：以 code 判斷是否已存在，存在就略過，不覆蓋管理者改過的內容。
不建立任何使用者（ADR-0009；登入在 Phase 1 實作）。
"""

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import DatabaseSettings
from app.core.database import Database
from app.core.logging import configure_logging
from app.models import Department, Organization, Permission, Role

SEED_FILE = Path(__file__).resolve().parents[4] / "database" / "seeds" / "platform.json"

logger = logging.getLogger(__name__)


async def seed(session: AsyncSession, data: dict[str, Any]) -> None:
    await session.execute(
        insert(Organization).values(data["organization"]).on_conflict_do_nothing()
    )
    organization_id = await session.scalar(
        select(Organization.id).where(Organization.code == data["organization"]["code"])
    )
    await session.execute(
        insert(Department)
        .values({**data["department"], "organization_id": organization_id})
        .on_conflict_do_nothing()
    )
    await session.execute(insert(Role).values(data["roles"]).on_conflict_do_nothing())
    await session.execute(insert(Permission).values(data["permissions"]).on_conflict_do_nothing())


async def main() -> None:
    configure_logging("INFO")
    data = json.loads(SEED_FILE.read_text(encoding="utf-8"))
    database = Database(DatabaseSettings())
    try:
        async with database.session.begin() as session:
            await seed(session, data)
    finally:
        await database.close()
    logger.info("seed 完成")


if __name__ == "__main__":
    asyncio.run(main())
