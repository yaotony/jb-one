"""白名單動作 `release_temp_attachments`：釋放過期的附件暫存檔。

- 「暫存檔」：使用者上傳了附件（`attachments.message_id IS NULL`）但沒有送出訊息，超過
  `OPS_TEMP_ATTACHMENT_MAX_AGE_HOURS`（預設 24 小時）。送出後的附件（有 message_id）一律不動。
- 目標：固定為 `attachments`（附件儲存區）。
- 前置檢查：附件儲存目錄存在、確實有過期暫存檔。
- 執行：刪檔（原檔與縮圖，路徑一律經 `resolve_stored` 限制在儲存根目錄內）再刪資料列；
  一次最多 `BATCH_LIMIT` 筆。
- 驗證：過期暫存檔數為 0，且刪掉的檔案已不存在。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select

from app.models import Attachment, Incident
from app.services.attachment_files import resolve_stored
from app.services.remediation.base import (
    ActionContext,
    CheckResult,
    ExecutionResult,
    VerificationResult,
)
from app.services.remediation.base import RemediationAction as Action

CODE = "release_temp_attachments"
TARGET = "attachments"
BATCH_LIMIT = 500


def _cutoff(ctx: ActionContext) -> datetime:
    return ctx.deps.now() - ctx.deps.temp_attachment_max_age


async def _count(ctx: ActionContext) -> int:
    return int(
        await ctx.session.scalar(
            select(func.count())
            .select_from(Attachment)
            .where(Attachment.message_id.is_(None), Attachment.created_at < _cutoff(ctx))
        )
        or 0
    )


def _unlink(root: Path, stored: str) -> bool:
    try:
        path = resolve_stored(root, stored)
    except ValueError:
        return False
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return False
    return True


def _exists(root: Path, stored: str) -> bool:
    try:
        return resolve_stored(root, stored).exists()
    except ValueError:
        return False


class ReleaseTempAttachments(Action):
    code = CODE
    name = "釋放過期的附件暫存檔"
    description = "刪掉上傳後沒有送出、超過保留時間的附件暫存檔（已送出的附件不動）"
    target_type = "attachment_temp"
    target_hint = "固定為 attachments"

    def suggest_target(self, incident: Incident) -> str | None:
        return TARGET

    async def precheck(self, ctx: ActionContext) -> CheckResult:
        if ctx.target != TARGET:
            return CheckResult(False, f"target 只能是 {TARGET}")
        root = ctx.deps.attachment_root
        if not await asyncio.to_thread(root.is_dir):
            return CheckResult(False, "附件儲存目錄不存在或無法存取")
        count = await _count(ctx)
        details = {
            "expired": count,
            "max_age_hours": ctx.deps.temp_attachment_max_age.total_seconds() / 3600,
        }
        if count == 0:
            return CheckResult(False, "沒有過期的附件暫存檔，不需要釋放", details)
        return CheckResult(True, f"有 {count} 個過期的附件暫存檔", details)

    async def execute(self, ctx: ActionContext) -> ExecutionResult:
        rows = list(
            await ctx.session.scalars(
                select(Attachment)
                .where(Attachment.message_id.is_(None), Attachment.created_at < _cutoff(ctx))
                .order_by(Attachment.created_at)
                .limit(BATCH_LIMIT)
                .with_for_update(skip_locked=True)
            )
        )
        root = ctx.deps.attachment_root
        files = 0
        paths: list[str] = []
        for row in rows:
            for stored in (row.storage_path, row.thumbnail_path):
                if stored is None:
                    continue
                if await asyncio.to_thread(_unlink, root, stored):
                    files += 1
                    paths.append(stored)
            await ctx.session.delete(row)
        await ctx.session.flush()
        ctx.state["paths"] = paths
        return ExecutionResult(
            f"已釋放 {len(rows)} 個附件暫存檔", {"attachments": len(rows), "files": files}
        )

    async def verify(self, ctx: ActionContext) -> VerificationResult:
        remaining = await _count(ctx)
        root = ctx.deps.attachment_root
        leftovers = [
            stored
            for stored in ctx.state.get("paths", [])
            if await asyncio.to_thread(_exists, root, stored)
        ]
        details = {"remaining": remaining, "files_left": len(leftovers)}
        if remaining or leftovers:
            return VerificationResult(False, f"仍有 {remaining} 個過期暫存檔或檔案沒刪掉", details)
        return VerificationResult(True, "已沒有過期的附件暫存檔", details)
