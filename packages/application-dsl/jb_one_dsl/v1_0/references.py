"""DSL 1.0 的跨段落引用檢查（JSON Schema 表達不了的規則）。

輸入是已通過 JSON Schema、轉成模型的 DSL；每個錯誤都帶 JSON 路徑，指到出錯的那個值。
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from jb_one_dsl.issues import PathPart, ValidationIssue, json_path
from jb_one_dsl.v1_0 import models as m

# 標準庫的正規表示式剖析器（`sre_parse` 已棄用、typeshed 沒有 `re._parser` 的型別，所以動態載入）。
_sre_parser: Any = importlib.import_module("re._parser")

MAX_PATTERN_LENGTH = 200
_REPEAT_OPS = frozenset({"MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"})


def _has_catastrophic_repeat(items: Any, inside_repeat: bool) -> bool:
    """巢狀量詞（`(a+)+`、`(a*)*`、`(a{2})+`）或量詞內的多字元分支（`(a|aa)+`）→ True。

    這兩種寫法在比對失敗時可能指數級回溯（ReDoS）。單一字元的分支（`(a|b)+`）等同字元類別，允許。
    """
    for op, av in items:
        name = str(op)
        if name in _REPEAT_OPS:
            _, high, sub = av
            repeating = high > 1
            if repeating and inside_repeat:
                return True
            if _has_catastrophic_repeat(sub, inside_repeat or repeating):
                return True
        elif name == "BRANCH":
            alternatives = av[1]
            if inside_repeat and any(alt.getwidth() != (1, 1) for alt in alternatives):
                return True
            if any(_has_catastrophic_repeat(alt, inside_repeat) for alt in alternatives):
                return True
        elif name == "SUBPATTERN":
            if _has_catastrophic_repeat(av[3], inside_repeat):
                return True
        elif name == "ATOMIC_GROUP":
            if _has_catastrophic_repeat(av, inside_repeat):
                return True
        elif name in {"ASSERT", "ASSERT_NOT"}:
            if _has_catastrophic_repeat(av[1], inside_repeat):
                return True
        elif name == "GROUPREF_EXISTS":
            _, yes, no = av
            if _has_catastrophic_repeat(yes, inside_repeat) or (
                no is not None and _has_catastrophic_repeat(no, inside_repeat)
            ):
                return True
    return False


def pattern_problem(pattern: str) -> str | None:
    """string 欄位的 `pattern` 有問題時回傳原因（給 `ref.invalid_value` 的訊息），沒問題回 None。"""
    if len(pattern) > MAX_PATTERN_LENGTH:
        return f"pattern 最長 {MAX_PATTERN_LENGTH} 個字"
    try:
        tree = _sre_parser.parse(pattern)
    except re.error as exc:
        return f"pattern 不是合法的正規表示式：{exc}"
    if _has_catastrophic_repeat(tree, False):
        return (
            "pattern 不可有巢狀量詞或量詞內的多字元分支（例如 (a+)+、(a*)*、(a|aa)+），"
            "這類寫法比對時可能耗盡 CPU；請改寫成單層量詞或字元類別"
        )
    return None


# runtime 為每個實體自動建立的系統欄位（docs/APPLICATION_DSL.md「系統欄位」）
SYSTEM_FIELD_TYPES: dict[str, str] = {
    "id": "id",
    "state": "state",
    "created_by": "user",
    "created_department_id": "department",
    "created_at": "datetime",
    "updated_at": "datetime",
    "deleted_at": "datetime",
}
# 不能被引用的系統欄位：軟刪除的記錄 runtime 一律不回傳，引用 deleted_at 沒有意義
_UNREFERENCEABLE_SYSTEM_FIELDS = {"deleted_at"}
# runtime 在應用 schema 裡自己用的表名，實體代碼不能和它們相同
RESERVED_ENTITY_CODES = (
    "approval_instances",
    "approval_steps",
    "record_history",
    "outbox",
    "schema_meta",
)
# web 的路由用掉的頁面代碼：`/apps/{代碼}/test/...` 是測試環境入口（P5-e1 #139）
RESERVED_PAGE_CODES = ("test",)
WITHIN_VALUES = ("today", "this_week", "this_month", "this_year", "last_7_days", "last_30_days")

_PATH_PARAM = re.compile(r"\{([a-z][a-z0-9_]*)\}")

_NUMERIC = {"integer", "decimal"}
_ORDERED = {"integer", "decimal", "date", "datetime"}
_TEXTUAL = {"string", "text"}
_GROUPABLE = {"enum", "boolean", "user", "department", "reference", "state"}
_DATES = {"date", "datetime"}
# 報表：各聚合可以用的欄位型別（count 不帶欄位）
_REPORT_AGGREGATE_TYPES = {"sum": _NUMERIC, "avg": _NUMERIC, "min": _ORDERED, "max": _ORDERED}
# 報表的圖表型別需要的形狀：(需要統計報表, 分組欄位數的最小值, 最大值)
_CHART_SHAPES = {
    "bar": (1, 2),
    "line": (1, 2),
    "pie": (1, 1),
    "number": (0, 0),
}
# 這些型別的值是平台或應用裡的資料 id，DSL 不能寫死，只能由 runtime 帶入
_NO_LITERAL_TYPES = {"user", "department", "reference"}
_CONTEXT_SOURCE_TYPES = {
    "current_user": {"user"},
    "current_user_department": {"department"},
    "now": {"datetime"},
    "today": {"date"},
}


@dataclass(frozen=True)
class FieldInfo:
    code: str
    type: str
    system: bool
    options: tuple[str, ...] = ()


class _Checker:
    def __init__(self, dsl: m.ApplicationDsl) -> None:
        self.dsl = dsl
        self.issues: list[ValidationIssue] = []
        self.roles: set[str] = set()
        self.entities: dict[str, m.Entity] = {}
        self.approvals: dict[str, m.Approval] = {}
        self.dashboards: set[str] = set()
        self.reports: set[str] = set()
        self.services: dict[str, m.Service] = {}

    # ---- 共用 ----

    def add(self, path: Sequence[PathPart], code: str, message: str) -> None:
        self.issues.append(ValidationIssue(path=json_path(path), code=code, message=message))

    def unique(
        self, codes: Iterable[str], path: Sequence[PathPart], key: str, what: str
    ) -> set[str]:
        seen: set[str] = set()
        for i, code in enumerate(codes):
            if code in seen:
                self.add((*path, i, key), "ref.duplicate_code", f"{what}代碼 {code!r} 重複")
            seen.add(code)
        return seen

    def need_role(self, role: str, path: Sequence[PathPart]) -> None:
        if role not in self.roles:
            self.add(path, "ref.unknown_role", f"引用了不存在的角色 {role!r}")

    def need_roles(self, roles: Iterable[str], path: Sequence[PathPart]) -> None:
        for i, role in enumerate(roles):
            self.need_role(role, (*path, i))

    def need_entity(self, entity: str, path: Sequence[PathPart]) -> m.Entity | None:
        found = self.entities.get(entity)
        if found is None:
            self.add(path, "ref.unknown_entity", f"引用了不存在的實體 {entity!r}")
        return found

    def fields_of(self, entity: m.Entity) -> dict[str, FieldInfo]:
        infos: dict[str, FieldInfo] = {}
        approval = self.approvals.get(entity.code)
        for code, ftype in SYSTEM_FIELD_TYPES.items():
            if code == "state":
                if approval is None:
                    continue
                infos[code] = FieldInfo(code, ftype, True, tuple(s.code for s in approval.states))
            elif code in _UNREFERENCEABLE_SYSTEM_FIELDS:
                continue
            else:
                infos[code] = FieldInfo(code, ftype, True)
        for field in entity.fields:
            options = (
                tuple(o.value for o in field.options) if isinstance(field, m.EnumField) else ()
            )
            infos.setdefault(field.code, FieldInfo(field.code, field.type, False, options))
        return infos

    def need_field(
        self,
        entity: m.Entity,
        field: str,
        path: Sequence[PathPart],
        *,
        allow_system: bool = True,
    ) -> FieldInfo | None:
        info = self.fields_of(entity).get(field)
        if info is None:
            hint = _field_hint(field)
            self.add(
                path,
                "ref.unknown_field",
                f"引用了實體 {entity.code!r} 沒有宣告的欄位 {field!r}{hint}",
            )
            return None
        if info.system and not allow_system:
            self.add(
                path, "ref.system_field", f"系統欄位 {field!r} 由 runtime 維護，不能在這裡填寫"
            )
            return None
        return info

    # ---- 執行 ----

    def run(self) -> list[ValidationIssue]:
        dsl = self.dsl
        self.roles = self.unique((r.code for r in dsl.roles), ("roles",), "code", "角色")
        defaults = [i for i, r in enumerate(dsl.roles) if r.default]
        for i in defaults[1:]:
            self.add(
                ("roles", i, "default"),
                "ref.multiple_default_roles",
                f"default 角色最多一個，已經有 {dsl.roles[defaults[0]].code!r}",
            )
        self.unique((e.code for e in dsl.entities), ("entities",), "code", "實體")
        for i, entity in enumerate(dsl.entities):
            if entity.code in RESERVED_ENTITY_CODES:
                self.add(
                    ("entities", i, "code"),
                    "ref.reserved_entity",
                    f"{entity.code!r} 是 runtime 保留的表名，不能當實體代碼",
                )
        self.entities = {}
        for entity in dsl.entities:
            self.entities.setdefault(entity.code, entity)
        self.dashboards = self.unique(
            (d.code for d in dsl.dashboards), ("dashboards",), "code", "Dashboard"
        )
        self.reports = self.unique((r.code for r in dsl.reports), ("reports",), "code", "報表")
        self.unique((s.code for s in dsl.services), ("services",), "code", "服務")
        self.services = {}
        for service in dsl.services:
            self.services.setdefault(service.code, service)
        self.collect_approvals()

        for i, entity in enumerate(dsl.entities):
            self.check_entity(entity, ("entities", i))
        for i, approval in enumerate(dsl.approvals):
            self.check_approval(approval, ("approvals", i))
        self.check_permissions()
        self.unique((p.code for p in dsl.pages), ("pages",), "code", "頁面")
        for i, page in enumerate(dsl.pages):
            if page.code in RESERVED_PAGE_CODES:
                self.add(
                    ("pages", i, "code"),
                    "ref.reserved_page",
                    f"{page.code!r} 是保留的頁面代碼：網址 /apps/<應用代碼>/{page.code} "
                    "是測試環境的入口，頁面請換一個代碼",
                )
            self.check_page(page, ("pages", i))
        for i, item in enumerate(dsl.menu):
            self.check_menu_item(item, ("menu", i))
        for i, dashboard in enumerate(dsl.dashboards):
            self.check_dashboard(dashboard, ("dashboards", i))
        for i, report in enumerate(dsl.reports):
            self.check_report(report, ("reports", i))
        for i, service in enumerate(dsl.services):
            self.check_service(service, ("services", i))
        if not dsl.permissions and not any(r.default for r in dsl.roles):
            self.add(
                ("permissions",),
                "ref.no_access",
                "permissions 是空的且沒有 default 角色，沒有任何人能使用這個應用",
            )
        return self.issues

    def collect_approvals(self) -> None:
        self.approvals = {}
        for i, approval in enumerate(self.dsl.approvals):
            if approval.entity in self.approvals:
                self.add(
                    ("approvals", i, "entity"),
                    "ref.duplicate_approval",
                    f"實體 {approval.entity!r} 已經有簽核流程，每個實體只能有一個",
                )
                continue
            self.approvals[approval.entity] = approval

    # ---- entities ----

    def check_entity(self, entity: m.Entity, path: tuple[PathPart, ...]) -> None:
        self.unique((f.code for f in entity.fields), (*path, "fields"), "code", "欄位")
        for j, field in enumerate(entity.fields):
            fpath = (*path, "fields", j)
            if field.code in SYSTEM_FIELD_TYPES:
                self.add(
                    (*fpath, "code"),
                    "ref.reserved_field",
                    f"{field.code!r} 是系統欄位名稱，不能自訂",
                )
            self.check_field(field, fpath)
        if entity.title_field is not None:
            declared = {f.code for f in entity.fields}
            if entity.title_field not in declared:
                self.add(
                    (*path, "title_field"),
                    "ref.unknown_field",
                    f"title_field 引用了實體 {entity.code!r} 沒有宣告的欄位 {entity.title_field!r}",
                )
        for j, index in enumerate(entity.indexes):
            for k, code in enumerate(index.fields):
                self.need_field(entity, code, (*path, "indexes", j, "fields", k))

    def check_field(self, field: m.EntityField, path: tuple[PathPart, ...]) -> None:
        if isinstance(field, m.ReferenceField):
            self.need_entity(field.entity, (*path, "entity"))
        if isinstance(field, m.EnumField):
            self.unique((o.value for o in field.options), (*path, "options"), "value", "選項")
        if isinstance(field, m.StringField) and field.pattern is not None:
            problem = pattern_problem(field.pattern)
            if problem is not None:
                self.add((*path, "pattern"), "ref.invalid_value", problem)
        if (
            isinstance(field, (m.StringField, m.TextField))
            and field.min_length is not None
            and field.max_length is not None
            and field.min_length > field.max_length
        ):
            self.add((*path, "min_length"), "ref.invalid_value", "min_length 不能大於 max_length")
        if (
            isinstance(field, (m.IntegerField, m.DecimalField))
            and field.min is not None
            and field.max is not None
            and field.min > field.max
        ):
            self.add((*path, "min"), "ref.invalid_value", "min 不能大於 max")
        if field.default is not None:
            options = (
                tuple(o.value for o in field.options) if isinstance(field, m.EnumField) else ()
            )
            info = FieldInfo(field.code, field.type, False, options)
            self.check_value_source(field.default, info, (*path, "default"))

    def check_value_source(
        self, source: m.ValueSource, info: FieldInfo, path: tuple[PathPart, ...]
    ) -> None:
        if isinstance(source, m.ContextValue):
            allowed = _CONTEXT_SOURCE_TYPES[source.from_]
            if info.type not in allowed:
                self.add(
                    (*path, "from"),
                    "ref.invalid_value",
                    f"{source.from_!r} 只能用在 {'／'.join(sorted(allowed))} 型別，"
                    f"欄位 {info.code!r} 是 {info.type}",
                )
            return
        if info.type in _NO_LITERAL_TYPES:
            hint = {
                "user": '請改用 {"from": "current_user"}',
                "department": '請改用 {"from": "current_user_department"}',
                "reference": "reference 欄位不能有預設值",
            }[info.type]
            self.add(
                (*path, "literal"),
                "ref.invalid_value",
                f"{info.type} 欄位 {info.code!r} 不能寫死固定值，{hint}",
            )
            return
        problem = _literal_problem(source.literal, info)
        if problem is not None:
            self.add((*path, "literal"), "ref.invalid_value", problem)

    # ---- approvals ----

    def check_approval(self, approval: m.Approval, path: tuple[PathPart, ...]) -> None:
        entity = self.need_entity(approval.entity, (*path, "entity"))
        states = self.unique((s.code for s in approval.states), (*path, "states"), "code", "狀態")

        def need_state(code: str, spath: Sequence[PathPart]) -> None:
            if code not in states:
                self.add(spath, "ref.unknown_state", f"引用了不存在的狀態 {code!r}")

        need_state(approval.initial_state, (*path, "initial_state"))
        self.unique(
            (t.code for t in approval.transitions), (*path, "transitions"), "code", "transition "
        )
        for i, transition in enumerate(approval.transitions):
            tpath = (*path, "transitions", i)
            for j, code in enumerate(transition.from_):
                need_state(code, (*tpath, "from", j))
            need_state(transition.to, (*tpath, "to"))
            self.need_roles(transition.roles, (*tpath, "roles"))
            if transition.reject_to is not None:
                need_state(transition.reject_to, (*tpath, "reject_to"))
            elif transition.steps:
                self.add(
                    (*tpath, "reject_to"),
                    "ref.missing_reject_to",
                    "有簽核步驟的 transition 必須指定 reject_to（退回後回到哪個狀態）",
                )
            self.unique((s.code for s in transition.steps), (*tpath, "steps"), "code", "簽核步驟")
            for j, step in enumerate(transition.steps):
                spath = (*tpath, "steps", j)
                need_state(step.state, (*spath, "state"))
                for k, approver in enumerate(step.approvers):
                    self.check_approver(approver, entity, (*spath, "approvers", k))
                if entity is not None and step.condition is not None:
                    self.check_condition(step.condition, entity, (*spath, "condition"))
            if entity is None:
                continue
            if transition.condition is not None:
                self.check_condition(transition.condition, entity, (*tpath, "condition"))
            for j, tfield in enumerate(transition.fields):
                self.need_field(
                    entity, tfield.field, (*tpath, "fields", j, "field"), allow_system=False
                )
            for j, setter in enumerate(transition.set_fields):
                spath = (*tpath, "set_fields", j)
                info = self.need_field(entity, setter.field, (*spath, "field"), allow_system=False)
                if info is not None:
                    self.check_value_source(setter.source, info, (*spath, "source"))

    def check_approver(
        self, approver: m.Approver, entity: m.Entity | None, path: tuple[PathPart, ...]
    ) -> None:
        if isinstance(approver, m.RoleApprover):
            self.need_role(approver.role, (*path, "role"))
            return
        if entity is None or isinstance(approver, m.UserApprover):
            return
        if isinstance(approver, m.DepartmentManagerApprover):
            field, expected = approver.field or "created_department_id", "department"
        else:
            field, expected = approver.field, "user"
        info = self.need_field(entity, field, (*path, "field"))
        if info is not None and info.type != expected:
            self.add(
                (*path, "field"),
                "ref.invalid_field_type",
                f"{approver.type} 需要 {expected} 型別的欄位，{field!r} 是 {info.type}",
            )

    # ---- 條件 ----

    def check_condition(
        self, condition: m.Condition, entity: m.Entity, path: tuple[PathPart, ...]
    ) -> None:
        if isinstance(condition, m.AndCondition):
            for i, sub in enumerate(condition.and_):
                self.check_condition(sub, entity, (*path, "and", i))
            return
        if isinstance(condition, m.OrCondition):
            for i, sub in enumerate(condition.or_):
                self.check_condition(sub, entity, (*path, "or", i))
            return
        if isinstance(condition, m.NotCondition):
            self.check_condition(condition.not_, entity, (*path, "not"))
            return
        info = self.fields_of(entity).get(condition.field)
        if info is None:
            hint = _field_hint(condition.field)
            self.add(
                (*path, "field"),
                "ref.unknown_field",
                f"條件引用了實體 {entity.code!r} 沒有宣告的欄位 {condition.field!r}{hint}",
            )
            return
        self.check_field_condition(condition, info, path)

    def check_field_condition(
        self, cond: m.FieldCondition, info: FieldInfo, path: tuple[PathPart, ...]
    ) -> None:
        op, value, vpath = cond.op, cond.value, (*path, "value")
        has_value = "value" in cond.model_fields_set

        def bad(message: str, at: tuple[PathPart, ...] = vpath) -> None:
            self.add(at, "ref.invalid_condition", message)

        if op in ("is_empty", "is_not_empty"):
            if has_value:
                bad(f"{op} 不需要 value")
            return
        if not has_value or value is None:
            bad(f"運算子 {op} 需要 value")
            return
        if op in ("in", "not_in"):
            if not isinstance(value, list):
                bad(f"運算子 {op} 的 value 必須是陣列")
                return
            items: list[m.Scalar] = list(value)
        else:
            if isinstance(value, list):
                bad(f"運算子 {op} 的 value 不能是陣列")
                return
            items = [value]

        if op in ("gt", "gte", "lt", "lte") and info.type not in _ORDERED:
            bad(f"運算子 {op} 只能用在數字或日期欄位，{info.code!r} 是 {info.type}", (*path, "op"))
            return
        if op == "contains" and info.type not in _TEXTUAL:
            bad(f"contains 只能用在文字欄位，{info.code!r} 是 {info.type}", (*path, "op"))
            return
        if op == "within":
            if info.type not in ("date", "datetime"):
                bad(f"within 只能用在日期欄位，{info.code!r} 是 {info.type}", (*path, "op"))
            elif value not in WITHIN_VALUES:
                bad(f"within 的 value 必須是 {'、'.join(WITHIN_VALUES)} 其中之一")
            return
        for item in items:
            if info.type == "state" and item not in info.options:
                self.add(vpath, "ref.unknown_state", f"條件引用了不存在的狀態 {item!r}")
                return
            problem = _literal_problem(item, info)
            if problem is not None:
                bad(problem)
                return

    # ---- permissions ----

    def check_permissions(self) -> None:
        seen: set[tuple[str, str]] = set()
        for i, perm in enumerate(self.dsl.permissions):
            path = ("permissions", i)
            self.need_role(perm.role, (*path, "role"))
            self.need_entity(perm.entity, (*path, "entity"))
            key = (perm.role, perm.entity)
            if key in seen:
                self.add(
                    path,
                    "ref.duplicate_permission",
                    f"角色 {perm.role!r} 對實體 {perm.entity!r} 的權限重複宣告",
                )
            seen.add(key)

    # ---- pages ----

    def check_page(self, page: m.Page, path: tuple[PathPart, ...]) -> None:
        self.need_roles(page.roles, (*path, "roles"))
        if isinstance(page, m.EmbeddedServicePage):
            self.check_embedded_service_page(page, path)
            return
        if isinstance(page, m.ListPage | m.DetailPage):
            self.check_actions(page, path)
        if isinstance(page, m.DashboardPage):
            if page.dashboard not in self.dashboards:
                self.add(
                    (*path, "dashboard"),
                    "ref.unknown_dashboard",
                    f"引用了不存在的 Dashboard {page.dashboard!r}",
                )
            return
        if isinstance(page, m.ReportPage):
            self.need_report(page.report, (*path, "report"))
            return
        entity = self.need_entity(page.entity, (*path, "entity"))
        if entity is None:
            return
        if isinstance(page, m.ListPage):
            for key, codes in (
                ("columns", page.columns),
                ("filters", page.filters),
                ("search_fields", page.search_fields),
            ):
                for j, code in enumerate(codes):
                    info = self.need_field(entity, code, (*path, key, j))
                    if key == "search_fields" and info is not None and info.type not in _TEXTUAL:
                        self.add(
                            (*path, key, j),
                            "ref.invalid_field_type",
                            f"關鍵字搜尋只能用文字欄位，{code!r} 是 {info.type}",
                        )
            if page.default_sort is not None:
                self.need_field(entity, page.default_sort.field, (*path, "default_sort", "field"))
            return
        editable = isinstance(page, m.FormPage)
        for j, section in enumerate(page.sections):
            for k, code in enumerate(section.fields):
                self.need_field(
                    entity, code, (*path, "sections", j, "fields", k), allow_system=not editable
                )

    # ---- menu ----

    def check_menu_item(self, item: m.MenuItem | m.MenuLink, path: tuple[PathPart, ...]) -> None:
        self.need_roles(item.roles, (*path, "roles"))
        if isinstance(item, m.MenuGroup):
            for i, child in enumerate(item.children):
                self.check_menu_item(child, (*path, "children", i))
        elif isinstance(item, m.MenuPageItem):
            if item.page not in {p.code for p in self.dsl.pages}:
                self.add((*path, "page"), "ref.unknown_page", f"引用了不存在的頁面 {item.page!r}")
        else:
            ref = item.service_page
            service = self.services.get(ref.service)
            if service is None:
                self.add(
                    (*path, "service_page", "service"),
                    "ref.unknown_service",
                    f"引用了 services 段落沒有宣告的程式碼服務 {ref.service!r}",
                )
            elif ref.page not in {p.code for p in service.pages}:
                self.add(
                    (*path, "service_page", "page"),
                    "ref.unknown_page",
                    f"程式碼服務 {ref.service!r} 沒有宣告頁面 {ref.page!r}",
                )

    # ---- dashboards ----

    def check_dashboard(self, dashboard: m.Dashboard, path: tuple[PathPart, ...]) -> None:
        self.unique((w.code for w in dashboard.widgets), (*path, "widgets"), "code", "widget ")
        for i, widget in enumerate(dashboard.widgets):
            wpath = (*path, "widgets", i)
            if isinstance(widget, m.ReportWidget):
                self.need_report(widget.report, (*wpath, "report"))
                continue
            entity = self.need_entity(widget.entity, (*wpath, "entity"))
            if entity is None:
                continue
            if widget.condition is not None:
                self.check_condition(widget.condition, entity, (*wpath, "condition"))
            sum_field: str | None = None
            if isinstance(widget, m.SumWidget):
                sum_field = widget.field
            elif isinstance(widget, m.GroupByWidget):
                info = self.need_field(entity, widget.group_by, (*wpath, "group_by"))
                if info is not None and info.type not in _GROUPABLE:
                    self.add(
                        (*wpath, "group_by"),
                        "ref.invalid_field_type",
                        f"不能依 {info.type} 型別的欄位 {widget.group_by!r} 分組",
                    )
                if widget.aggregate == "sum":
                    if widget.field is None:
                        self.add(
                            (*wpath, "field"),
                            "ref.invalid_value",
                            "aggregate 為 sum 時必須指定 field",
                        )
                    sum_field = widget.field
            if sum_field is not None:
                info = self.need_field(entity, sum_field, (*wpath, "field"))
                if info is not None and info.type not in _NUMERIC:
                    self.add(
                        (*wpath, "field"),
                        "ref.invalid_field_type",
                        f"只能加總數字欄位，{sum_field!r} 是 {info.type}",
                    )

    # ---- reports（P6-e） ----

    def need_report(self, report: str, path: Sequence[PathPart]) -> None:
        if report not in self.reports:
            self.add(path, "ref.unknown_report", f"引用了不存在的報表 {report!r}")

    def check_report(self, report: m.Report, path: tuple[PathPart, ...]) -> None:
        self.need_roles(report.roles, (*path, "roles"))
        entity = self.need_entity(report.entity, (*path, "entity"))
        if report.measures and report.columns:
            self.add(
                (*path, "columns"),
                "ref.invalid_report",
                "報表只能是統計（measures）或明細（columns）其中一種，不能兩者都寫",
            )
        elif not report.measures and not report.columns:
            self.add(
                path,
                "ref.invalid_report",
                "報表必須有 measures（統計報表）或 columns（明細報表）其中之一",
            )
        if report.group_by and not report.measures:
            self.add(
                (*path, "group_by"),
                "ref.invalid_report",
                "group_by 只能用在統計報表（有 measures）",
            )
        measures = self.unique(
            (x.code for x in report.measures), (*path, "measures"), "code", "measure "
        )
        if entity is None:
            self.check_report_chart(report, measures, path)
            return
        if report.condition is not None:
            self.check_condition(report.condition, entity, (*path, "condition"))
        if report.parameters is not None:
            self.check_report_parameters(report.parameters, entity, (*path, "parameters"))
        group_codes: list[str] = []
        for i, group in enumerate(report.group_by):
            gpath = (*path, "group_by", i)
            if group.field in group_codes:
                self.add((*gpath, "field"), "ref.duplicate_code", f"分組欄位 {group.field!r} 重複")
            group_codes.append(group.field)
            info = self.need_field(entity, group.field, (*gpath, "field"))
            if info is None:
                continue
            if info.type in _DATES:
                if group.period is None:
                    self.add(
                        (*gpath, "period"),
                        "ref.invalid_value",
                        f"日期欄位 {group.field!r} 分組必須指定 period（day、week、month、year）",
                    )
            elif info.type not in _GROUPABLE:
                self.add(
                    (*gpath, "field"),
                    "ref.invalid_field_type",
                    f"不能依 {info.type} 型別的欄位 {group.field!r} 分組",
                )
            elif group.period is not None:
                self.add(
                    (*gpath, "period"),
                    "ref.invalid_value",
                    f"period 只能用在日期欄位，{group.field!r} 是 {info.type}",
                )
        for i, measure in enumerate(report.measures):
            mpath = (*path, "measures", i)
            if measure.code in group_codes:
                self.add(
                    (*mpath, "code"),
                    "ref.duplicate_code",
                    f"measure 代碼 {measure.code!r} 和分組欄位同名，請換一個代碼",
                )
            if measure.aggregate == "count":
                if measure.field is not None:
                    self.add((*mpath, "field"), "ref.invalid_value", "count 不需要 field")
                continue
            if measure.field is None:
                self.add(
                    (*mpath, "field"),
                    "ref.invalid_value",
                    f"aggregate 為 {measure.aggregate} 時必須指定 field",
                )
                continue
            info = self.need_field(entity, measure.field, (*mpath, "field"))
            allowed = _REPORT_AGGREGATE_TYPES[measure.aggregate]
            if info is not None and info.type not in allowed:
                kinds = "數字" if allowed == _NUMERIC else "數字或日期"
                self.add(
                    (*mpath, "field"),
                    "ref.invalid_field_type",
                    f"{measure.aggregate} 只能用在{kinds}欄位，{measure.field!r} 是 {info.type}",
                )
        for i, code in enumerate(report.columns):
            self.need_field(entity, code, (*path, "columns", i))
        for i, sort in enumerate(report.sort):
            spath = (*path, "sort", i, "by")
            if report.measures:
                if sort.by not in measures and sort.by not in group_codes:
                    self.add(
                        spath,
                        "ref.unknown_measure",
                        f"排序 {sort.by!r} 必須是這份報表的 measure 代碼或分組欄位",
                    )
            else:
                self.need_field(entity, sort.by, spath)
        self.check_report_chart(report, measures, path)

    def check_report_parameters(
        self, params: m.ReportParameters, entity: m.Entity, path: tuple[PathPart, ...]
    ) -> None:
        if params.date_field is not None:
            info = self.need_field(entity, params.date_field, (*path, "date_field"))
            if info is not None and info.type not in _DATES:
                self.add(
                    (*path, "date_field"),
                    "ref.invalid_field_type",
                    "date_field 必須是 date 或 datetime 欄位，"
                    f"{params.date_field!r} 是 {info.type}",
                )
        elif params.default_range is not None:
            self.add(
                (*path, "default_range"),
                "ref.invalid_value",
                "default_range 需要 date_field（日期區間套用在哪個欄位）",
            )
        if params.department_field is not None:
            info = self.need_field(entity, params.department_field, (*path, "department_field"))
            if info is not None and info.type != "department":
                self.add(
                    (*path, "department_field"),
                    "ref.invalid_field_type",
                    "department_field 必須是 department 欄位，"
                    f"{params.department_field!r} 是 {info.type}",
                )

    def check_report_chart(
        self, report: m.Report, measures: set[str], path: tuple[PathPart, ...]
    ) -> None:
        chart = report.chart
        if chart is None:
            return
        cpath = (*path, "chart")
        if chart.measure is not None:
            if not report.measures:
                self.add(
                    (*cpath, "measure"),
                    "ref.invalid_report",
                    "明細報表沒有 measures，chart 不能指定 measure",
                )
            elif chart.measure not in measures:
                self.add(
                    (*cpath, "measure"),
                    "ref.unknown_measure",
                    f"chart 引用了這份報表沒有的 measure {chart.measure!r}",
                )
        shape = _CHART_SHAPES.get(chart.type)
        if shape is None:  # table：任何報表都可以
            return
        low, high = shape
        groups = len(report.group_by)
        if not report.measures or not low <= groups <= high:
            need = {
                "bar": "統計報表、1～2 個分組欄位",
                "line": "統計報表、1～2 個分組欄位",
                "pie": "統計報表、剛好 1 個分組欄位",
                "number": "統計報表、沒有分組欄位",
            }[chart.type]
            self.add((*cpath, "type"), "ref.invalid_report", f"{chart.type} 圖需要{need}")

    # ---- services ----

    def check_service(self, service: m.Service, path: tuple[PathPart, ...]) -> None:
        self.unique((e.code for e in service.endpoints), (*path, "endpoints"), "code", "端點")
        self.unique((p.code for p in service.pages), (*path, "pages"), "code", "服務頁面")
        if service.endpoints and service.pages:
            self.add(
                path,
                "ref.invalid_service_kind",
                f"程式碼服務 {service.code!r} 同時有 endpoints 與 pages；"
                "一個服務只能是 api 或 page，請拆成兩個服務",
            )
        if service.kind == "api" and service.pages:
            self.add(
                (*path, "pages"),
                "ref.invalid_service_kind",
                f"程式碼服務 {service.code!r} 的 kind 是 api，不能有 pages",
            )
        if service.kind == "page" and service.endpoints:
            self.add(
                (*path, "endpoints"),
                "ref.invalid_service_kind",
                f"程式碼服務 {service.code!r} 的 kind 是 page，不能有 endpoints",
            )
        for i, page in enumerate(service.pages):
            if "{" in page.path:
                self.add(
                    (*path, "pages", i, "path"),
                    "ref.invalid_service_path",
                    f"服務頁面的路徑不能帶參數：{page.path!r}",
                )

    def check_embedded_service_page(
        self, page: m.EmbeddedServicePage, path: tuple[PathPart, ...]
    ) -> None:
        service = self.services.get(page.service)
        if service is None:
            self.add(
                (*path, "service"),
                "ref.unknown_service",
                f"引用了 services 段落沒有宣告的程式碼服務 {page.service!r}",
            )
            return
        if _is_api_service(service):
            self.add(
                (*path, "service"),
                "ref.invalid_service_kind",
                f"程式碼服務 {page.service!r} 是 api，嵌入頁只能引用 page 服務",
            )
            return
        if page.path not in {p.path for p in service.pages}:
            self.add(
                (*path, "path"),
                "ref.unknown_service_path",
                f"程式碼服務 {page.service!r} 沒有宣告路徑為 {page.path!r} 的頁面",
            )

    def check_actions(self, page: m.ListPage | m.DetailPage, path: tuple[PathPart, ...]) -> None:
        apath = (*path, "actions")
        self.unique((a.code for a in page.actions), apath, "code", "動作")
        is_detail = isinstance(page, m.DetailPage)
        for i, action in enumerate(page.actions):
            ipath = (*apath, i)
            self.need_roles(action.roles, (*ipath, "roles"))
            params = set(_PATH_PARAM.findall(action.path))
            allowed = {"id"} if is_detail else set()
            if params - allowed:
                where = "detail 頁只能用 {id} 參數" if is_detail else "list 頁的動作路徑不能帶參數"
                self.add(
                    (*ipath, "path"),
                    "ref.invalid_service_path",
                    f"動作路徑 {action.path!r} 不合規則：{where}",
                )
            service = self.services.get(action.service)
            if service is None:
                self.add(
                    (*ipath, "service"),
                    "ref.unknown_service",
                    f"引用了 services 段落沒有宣告的程式碼服務 {action.service!r}",
                )
                continue
            if _is_page_service(service):
                self.add(
                    (*ipath, "service"),
                    "ref.invalid_service_kind",
                    f"程式碼服務 {action.service!r} 是 page，動作只能呼叫 api 服務的端點",
                )
                continue
            if (action.method, action.path) not in {(e.method, e.path) for e in service.endpoints}:
                self.add(
                    (*ipath, "path"),
                    "ref.unknown_service_path",
                    f"程式碼服務 {action.service!r} 沒有宣告端點 {action.method} {action.path}",
                )


def _is_api_service(service: m.Service) -> bool:
    return service.kind == "api" or (service.kind is None and bool(service.endpoints))


def _is_page_service(service: m.Service) -> bool:
    return service.kind == "page" or (service.kind is None and bool(service.pages))


def _field_hint(field: str) -> str:
    if field == "state":
        return "（state 只在實體有簽核流程時存在）"
    if field in _UNREFERENCEABLE_SYSTEM_FIELDS:
        return "（軟刪除的記錄不會被查出，deleted_at 不能引用）"
    return ""


def _literal_problem(value: m.Scalar, info: FieldInfo) -> str | None:
    """固定值與欄位型別不相容時回傳錯誤訊息。"""
    ftype = info.type
    if ftype == "boolean":
        ok = isinstance(value, bool)
    elif ftype == "integer":
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif ftype == "decimal":
        ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    elif ftype == "enum":
        if value not in info.options:
            return f"{value!r} 不是欄位 {info.code!r} 的選項（{'、'.join(info.options)}）"
        return None
    else:
        ok = isinstance(value, str)
    if ok:
        return None
    return f"值 {value!r} 與欄位 {info.code!r} 的型別 {ftype} 不相容"


def check_references(dsl: m.ApplicationDsl) -> list[ValidationIssue]:
    return _Checker(dsl).run()
