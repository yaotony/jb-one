"""Application DSL 1.0 的 Pydantic 模型。

結構的正本是 `schemas/dsl-1.0.schema.json`；這裡的類別名稱與 Schema 的 `$defs` 同名，
欄位與 Schema 的 `properties` 一一對應（`tests/test_dsl_alignment.py` 守住）。
模型只負責型別，跨段落的引用檢查在 `references.py`。
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

DSL_VERSION: Literal["1.0"] = "1.0"

FieldType = Literal[
    "string",
    "text",
    "integer",
    "decimal",
    "boolean",
    "date",
    "datetime",
    "enum",
    "reference",
    "user",
    "department",
]
ContextSource = Literal["current_user", "current_user_department", "now", "today"]
ConditionOp = Literal[
    "eq",
    "ne",
    "gt",
    "gte",
    "lt",
    "lte",
    "in",
    "not_in",
    "contains",
    "is_empty",
    "is_not_empty",
    "within",
]
PermissionAction = Literal["create", "read", "update", "delete"]
RowScope = Literal["own", "department", "department_tree", "all"]
ApprovalMode = Literal["all", "any"]
SortDirection = Literal["asc", "desc"]
WidgetAggregate = Literal["count", "sum"]
HttpMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
ServiceKind = Literal["api", "page"]

Scalar = str | int | float | bool
ConditionValue = Scalar | None | list[Scalar]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


# ---- app、roles ----


class App(_Model):
    code: str
    name: str
    description: str | None = None


class Role(_Model):
    code: str
    name: str
    description: str | None = None
    default: bool = False


# ---- 值來源 ----


class LiteralValue(_Model):
    literal: Scalar


class ContextValue(_Model):
    from_: ContextSource = Field(alias="from")


ValueSource = LiteralValue | ContextValue


# ---- 欄位 ----


class _FieldBase(_Model):
    code: str
    name: str
    description: str | None = None
    required: bool = False
    unique: bool = False
    default: ValueSource | None = None


class StringField(_FieldBase):
    type: Literal["string"]
    min_length: int | None = None
    max_length: int | None = None
    pattern: str | None = None


class TextField(_FieldBase):
    type: Literal["text"]
    min_length: int | None = None
    max_length: int | None = None


class IntegerField(_FieldBase):
    type: Literal["integer"]
    min: int | None = None
    max: int | None = None


class DecimalField(_FieldBase):
    type: Literal["decimal"]
    min: float | None = None
    max: float | None = None
    scale: int | None = None


class BooleanField(_FieldBase):
    type: Literal["boolean"]


class DateField(_FieldBase):
    type: Literal["date"]


class DatetimeField(_FieldBase):
    type: Literal["datetime"]


class EnumOption(_Model):
    value: str
    label: str


class EnumField(_FieldBase):
    type: Literal["enum"]
    options: list[EnumOption]


class ReferenceField(_FieldBase):
    type: Literal["reference"]
    entity: str


class UserField(_FieldBase):
    type: Literal["user"]


class DepartmentField(_FieldBase):
    type: Literal["department"]


EntityField = Annotated[
    StringField
    | TextField
    | IntegerField
    | DecimalField
    | BooleanField
    | DateField
    | DatetimeField
    | EnumField
    | ReferenceField
    | UserField
    | DepartmentField,
    Field(discriminator="type"),
]


class Index(_Model):
    fields: list[str]
    unique: bool = False


class Entity(_Model):
    code: str
    name: str
    description: str | None = None
    soft_delete: bool = True
    title_field: str | None = None
    fields: list[EntityField]
    indexes: list[Index] = Field(default_factory=list)


# ---- 條件 ----


class FieldCondition(_Model):
    field: str
    op: ConditionOp
    value: ConditionValue = None


class AndCondition(_Model):
    and_: list[Condition] = Field(alias="and")


class OrCondition(_Model):
    or_: list[Condition] = Field(alias="or")


class NotCondition(_Model):
    not_: Condition = Field(alias="not")


Condition = FieldCondition | AndCondition | OrCondition | NotCondition


# ---- 頁面 ----


class FormSection(_Model):
    title: str | None = None
    fields: list[str]


class SortSpec(_Model):
    field: str
    direction: SortDirection


class ServiceAction(_Model):
    code: str
    name: str
    service: str
    method: HttpMethod
    path: str
    roles: list[str] = Field(default_factory=list)
    confirm: bool | None = None


class ListPage(_Model):
    code: str
    type: Literal["list"]
    title: str
    roles: list[str] = Field(default_factory=list)
    entity: str
    columns: list[str]
    filters: list[str] = Field(default_factory=list)
    search_fields: list[str] = Field(default_factory=list)
    default_sort: SortSpec | None = None
    page_size: int | None = None
    actions: list[ServiceAction] = Field(default_factory=list)


class FormPage(_Model):
    code: str
    type: Literal["form"]
    title: str
    roles: list[str] = Field(default_factory=list)
    entity: str
    sections: list[FormSection]


class DetailPage(_Model):
    code: str
    type: Literal["detail"]
    title: str
    roles: list[str] = Field(default_factory=list)
    entity: str
    sections: list[FormSection]
    show_history: bool = True
    show_approvals: bool = True
    actions: list[ServiceAction] = Field(default_factory=list)


class DashboardPage(_Model):
    code: str
    type: Literal["dashboard"]
    title: str
    roles: list[str] = Field(default_factory=list)
    dashboard: str


class EmbeddedServicePage(_Model):
    code: str
    type: Literal["service"]
    title: str
    roles: list[str] = Field(default_factory=list)
    service: str
    path: str


Page = Annotated[
    ListPage | FormPage | DetailPage | DashboardPage | EmbeddedServicePage,
    Field(discriminator="type"),
]


# ---- 選單 ----


class ServicePageRef(_Model):
    service: str
    page: str


class MenuPageItem(_Model):
    name: str
    page: str
    roles: list[str] = Field(default_factory=list)


class MenuServicePageItem(_Model):
    name: str
    service_page: ServicePageRef
    roles: list[str] = Field(default_factory=list)


MenuLink = MenuPageItem | MenuServicePageItem


class MenuGroup(_Model):
    name: str
    roles: list[str] = Field(default_factory=list)
    children: list[MenuLink]


MenuItem = MenuPageItem | MenuServicePageItem | MenuGroup


# ---- 權限 ----


class Permission(_Model):
    role: str
    entity: str
    actions: list[PermissionAction]
    scope: RowScope


# ---- 簽核 ----


class State(_Model):
    code: str
    name: str
    editable: bool = False
    final: bool = False


class TransitionField(_Model):
    field: str
    required: bool = False


class TransitionSetField(_Model):
    field: str
    source: ValueSource


class RoleApprover(_Model):
    type: Literal["role"]
    role: str


class DepartmentManagerApprover(_Model):
    type: Literal["department_manager"]
    field: str | None = None


class RecordUserFieldApprover(_Model):
    type: Literal["record_user_field"]
    field: str


class UserApprover(_Model):
    type: Literal["user"]
    employee_no: str


Approver = Annotated[
    RoleApprover | DepartmentManagerApprover | RecordUserFieldApprover | UserApprover,
    Field(discriminator="type"),
]


class ApprovalStep(_Model):
    code: str
    name: str
    state: str
    condition: Condition | None = None
    approvers: list[Approver]
    mode: ApprovalMode


class Transition(_Model):
    code: str
    name: str
    from_: list[str] = Field(alias="from")
    to: str
    roles: list[str]
    condition: Condition | None = None
    fields: list[TransitionField] = Field(default_factory=list)
    set_fields: list[TransitionSetField] = Field(default_factory=list)
    steps: list[ApprovalStep] = Field(default_factory=list)
    reject_to: str | None = None
    require_comment: bool = False


class Approval(_Model):
    entity: str
    initial_state: str
    states: list[State]
    transitions: list[Transition]


# ---- Dashboard ----


class CountWidget(_Model):
    code: str
    type: Literal["count"]
    title: str
    entity: str
    condition: Condition | None = None


class SumWidget(_Model):
    code: str
    type: Literal["sum"]
    title: str
    entity: str
    condition: Condition | None = None
    field: str


class GroupByWidget(_Model):
    code: str
    type: Literal["group_by"]
    title: str
    entity: str
    condition: Condition | None = None
    group_by: str
    aggregate: WidgetAggregate
    field: str | None = None


Widget = Annotated[CountWidget | SumWidget | GroupByWidget, Field(discriminator="type")]


class Dashboard(_Model):
    code: str
    name: str
    widgets: list[Widget]


# ---- 程式碼服務（ADR-0002、P4-b） ----


class ServiceEndpoint(_Model):
    code: str
    method: HttpMethod
    path: str


class ServicePage(_Model):
    code: str
    title: str
    path: str


class Service(_Model):
    code: str
    name: str
    description: str | None = None
    kind: ServiceKind | None = None
    endpoints: list[ServiceEndpoint] = Field(default_factory=list)
    pages: list[ServicePage] = Field(default_factory=list)


# ---- 整份 DSL ----


class ApplicationDsl(_Model):
    dsl_version: Literal["1.0"]
    app: App
    roles: list[Role]
    entities: list[Entity]
    pages: list[Page]
    menu: list[MenuItem]
    permissions: list[Permission]
    approvals: list[Approval]
    dashboards: list[Dashboard]
    services: list[Service]

    def to_json(self) -> dict[str, object]:
        """轉回 DSL JSON（使用原始鍵名 `from`／`and`／`or`／`not`，省略未設定的選填欄位）。"""
        return self.model_dump(mode="json", by_alias=True, exclude_unset=True)


for _model in (AndCondition, OrCondition, NotCondition, ApprovalStep, Transition):
    _model.model_rebuild()
