"""Project 與成員的請求、回應 schema。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.incidents import IncidentCounts
from app.schemas.ops import LastBackup

ProjectStatus = Literal["active", "published", "archived"]
MemberRole = Literal["owner", "member"]


def _strip(value: str) -> str:
    return value.strip()


class DepartmentRef(BaseModel):
    id: uuid.UUID
    code: str
    name: str


class UserRef(BaseModel):
    id: uuid.UUID
    employee_no: str
    username: str


class ProjectData(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    status: str
    department: DepartmentRef
    owner: UserRef
    member_count: int
    my_role: MemberRole | None = Field(description="目前使用者的成員角色；不是成員時為 null")
    can_write: bool = Field(description="能否修改、封存、異動成員")
    created_at: datetime
    updated_at: datetime


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    department_id: uuid.UUID | None = Field(default=None, description="預設為建立者所屬部門")

    _strip_name = field_validator("name")(_strip)

    @field_validator("name")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value:
            raise ValueError("名稱不可只有空白")
        return value


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)

    @model_validator(mode="after")
    def _at_least_one(self) -> Self:
        if not self.model_fields_set & {"name", "description"}:
            raise ValueError("至少要修改一個欄位")
        if "name" in self.model_fields_set:
            if self.name is None or not self.name.strip():
                raise ValueError("名稱不可為空")
            self.name = self.name.strip()
        return self


class MemberData(BaseModel):
    user_id: uuid.UUID
    employee_no: str
    username: str
    email: str
    role: MemberRole
    created_at: datetime


class MemberCreate(BaseModel):
    user_id: uuid.UUID | None = None
    employee_no: str | None = Field(default=None, min_length=1, max_length=50)
    role: MemberRole = "member"

    @model_validator(mode="after")
    def _exactly_one_identifier(self) -> Self:
        if (self.user_id is None) == (self.employee_no is None):
            raise ValueError("user_id 與 employee_no 請擇一提供")
        return self


class AiTasks7d(BaseModel):
    succeeded: int
    failed: int


class DeploymentsMonth(BaseModel):
    test: int
    production: int


class RollbacksMonth(BaseModel):
    auto: int
    manual: int


class DashboardSummary(BaseModel):
    projects_count: int = Field(description="目前使用者看得到、未封存的專案數")
    users_count: int | None = Field(
        default=None, description="只有管理者的回應才有這個欄位（欄位不存在，不是 null）"
    )
    ai_tasks_running: int | None = Field(
        default=None, description="我看得到的專案中，排隊或執行中的 AI 任務（父任務）數"
    )
    conversations_waiting_me: int | None = Field(
        default=None, description="我是成員、狀態為 waiting_user 的對話數"
    )
    ai_cost_month_twd: float | None = Field(
        default=None, description="只有管理者（ai.usage.read）的回應才有：本月模型成本（NT$）"
    )
    ai_budget_pct: float | None = Field(
        default=None, description="只有管理者的回應才有：本月成本佔每月上限的百分比"
    )
    ai_tasks_7d: AiTasks7d | None = Field(
        default=None, description="只有管理者的回應才有：近 7 日結束的任務（成功／失敗）"
    )
    approvals_waiting_me: int | None = Field(
        default=None,
        description="所有應用等我處理的簽核數（runtime 內部介面；取不到時欄位不存在，#84）",
    )
    my_apps_count: int | None = Field(
        default=None,
        description="我有任何角色、已部署到測試環境的應用數（同上，#84）",
    )
    qa_pass_rate_month: float | None = Field(
        default=None,
        description="我看得到應用的本月（台灣時間）QA 通過率（0～100，小數一位）；"
        "本月沒有計入的執行時為 null；看不到任何應用時欄位不存在（P5-f #78）",
    )
    deployments_month: DeploymentsMonth | None = Field(
        default=None,
        description="我看得到應用的本月成功部署數（不含回復），依環境；看不到應用時欄位不存在",
    )
    rollbacks_month: RollbacksMonth | None = Field(
        default=None,
        description="我看得到應用的本月回復部署數（所有環境）：自動與手動；看不到應用時欄位不存在",
    )
    last_backup: LastBackup | None = Field(
        default=None,
        description="有 ops.backups.read 且有備份紀錄才有：最後結束（成功或失敗）的一次備份",
    )
    open_incidents: IncidentCounts | None = Field(
        default=None,
        description="有 ops.incidents.read 才有：未關閉異常數（依嚴重度），0 筆也回",
    )
