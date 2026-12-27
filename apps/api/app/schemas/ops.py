"""維運中心（Phase 7）的回應格式：資料庫備份（#46）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

BackupKind = Literal["postgres", "gitea", "registry"]
BackupStatus = Literal["queued", "running", "succeeded", "failed"]
BackupTrigger = Literal["scheduled", "manual"]


class BackupRunItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: BackupKind
    status: BackupStatus
    trigger: BackupTrigger
    requested_by: uuid.UUID | None = Field(description="手動觸發的人；排程為 null")
    size_bytes: int | None = Field(description="備份檔大小（位元組）；成功才有")
    location: str | None = Field(description="備份檔在 ops-worker 容器裡的路徑；成功才有")
    started_at: datetime | None
    finished_at: datetime | None
    error: str | None = Field(description="失敗原因（給人看的訊息）")
    details: dict[str, Any] = Field(
        description="成功時的摘要：tables（資料表數）、rows（總筆數）、pruned（這次清除的過期檔名）"
    )
    created_at: datetime


class LastBackup(BaseModel):
    """Dashboard「最近一次備份」：最後結束（成功或失敗）的一筆。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: BackupKind
    status: Literal["succeeded", "failed"]
    started_at: datetime | None
    finished_at: datetime
    size_bytes: int | None
