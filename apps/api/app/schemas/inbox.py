"""`GET /api/v1/me/inbox`：跨應用的我的待簽（資料由 runtime 內部介面提供，#84）。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class InboxRef(BaseModel):
    code: str
    name: str


class InboxUserRef(BaseModel):
    id: str
    name: str


class InboxDepartmentRef(BaseModel):
    id: str
    name: str | None


class InboxApp(BaseModel):
    code: str
    name: str
    has_access: bool = Field(description="使用者在這個應用有任何角色（false 表示只是核准人）")
    roles: list[InboxRef]
    pending_count: int


class InboxItem(BaseModel):
    app: InboxRef
    instance_id: str
    entity: InboxRef
    detail_page: str | None = Field(
        description="該實體在 DSL 裡第一個 detail 頁的代碼（開明細頁用）；沒有 detail 頁為 null"
    )
    record_id: str
    title: str | None
    state: InboxRef | None
    transition: InboxRef
    step: InboxRef
    requested_by: InboxUserRef
    requested_department: InboxDepartmentRef | None
    submitted_at: str
    pending_since: str


class MeInbox(BaseModel):
    pending_total: int = Field(description="所有應用等我處理的簽核數（不受 limit 影響）")
    my_apps_count: int = Field(description="我有任何角色、已部署到測試環境的應用數")
    apps: list[InboxApp]
    items: list[InboxItem] = Field(description="等我處理的簽核，舊到新，最多 limit 筆")
    unavailable_apps: list[str] = Field(description="暫時讀不到的應用代碼（不影響其他應用）")
