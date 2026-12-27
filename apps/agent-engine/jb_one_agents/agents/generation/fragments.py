"""DSL 片段的共用型別、驗證與組裝（#86）。

四個 DSL Agent（A03 應用架構、A05 資料模型、A04 UI、A08 流程）各交一段 Application DSL 片段，
存在子任務 `result.dsl_fragment`；`app_release` 把四段組成整份 DSL。這個模組是純函式（沒有 IO）：

- `FragmentModel`、`tool_schema()`：片段 Pydantic 模型的共用基底與提交工具的 input_schema。
- `stage_issues()`：片段驗證。用 `provisional_dsl()` 組一份「暫時 DSL」（還沒產生的段落放 stub），
  交給 `jb_one_dsl.validate()`，只保留路徑落在本階段段落的錯誤，再加上對照 skeleton 的自訂檢查。
- `assemble_dsl()`：四段片段 → 整份 DSL（`app.code` 一律用 `applications.code`）。
- `derive_skeleton()`：從整份 DSL 推導出 skeleton（prompt 範例與 `testing.sample_fragments` 用）。

暫時 DSL 的組成（實＝用片段內容，stub＝放能通過驗證的假資料，錯誤會被過濾掉）：

| 段落 | app_skeleton | data_model | ui | workflow／app_release |
|---|---|---|---|---|
| app、roles | 實 | 實 | 實 | 實 |
| menu | — | `[]` | 實 | 實 |
| entities、permissions | — | 實 | 實 | 實 |
| pages、dashboards | — | stub | 實 | 實 |
| approvals | — | `[]` | stub | 實 |
| reports | — | 不放 | 實（UI 片段沒有 `reports` 鍵時沿用上一版） | 同左 |
| services | 上一版 DSL 的 services，沒有就 `[]` | 同左 | 同左 | 同左 |

報表（P6-e #66 的 DSL 段落）由 A04 UI 階段產生（P6-g2 #72）：報表頁（`type: report`）、報表 widget
都引用 `reports` 的代碼，三者放在同一個片段才能一起驗證。skeleton 的頁面型別也有 `report`
（A03 規劃報表頁與選單），A04 照 skeleton 產出報表定義。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from jb_one_agents.agents.base import GenerationInputs
from jb_one_dsl import ValidationIssue, json_path, mvp_example, validate, validate_sections

STAGE_SKELETON = "app_skeleton"
STAGE_DATA_MODEL = "data_model"
STAGE_UI = "ui"
STAGE_WORKFLOW = "workflow"
STAGE_RELEASE = "app_release"

CODE_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
STUB_PAGE = "zz_stub_page"
STUB_DASHBOARD = "zz_stub_dashboard"
STUB_WIDGET = "zz_stub_widget"
STUB_TRANSITION = "zz_stub"
STUB_ENTITY = "zz_stub_entity"
STUB_ROLE = "zz_stub_role"

# 各階段負責的 DSL 路徑前綴（只保留這些路徑的 validate 錯誤）
_OWN_PREFIXES: dict[str, tuple[str, ...]] = {
    STAGE_DATA_MODEL: ("$.entities", "$.permissions"),
    STAGE_UI: ("$.pages", "$.dashboards", "$.menu", "$.reports"),
}

PAGE_TYPES = ("list", "form", "detail", "dashboard", "report")
ROW_SCOPES = ("own", "department", "department_tree", "all")


class FragmentModel(BaseModel):
    """片段的共用基底：每個片段都帶一段 `summary`（給人看的摘要，不進 DSL）。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    summary: str = Field(
        min_length=1, max_length=2000, description="這一段做了什麼的摘要（繁體中文）"
    )

    def fragment(self) -> dict[str, Any]:
        """存進子任務 `result.dsl_fragment` 的內容（不含 summary、省略未設定的選填欄位）。"""
        return self.model_dump(mode="json", exclude_none=True, exclude={"summary"})


def _inline_refs(node: Any, defs: dict[str, Any]) -> Any:
    """把 Pydantic 產生的 `$ref` 展開成內嵌 schema（工具 schema 不帶 `$defs`），順便拿掉 title。"""
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str):
            return _inline_refs(defs[ref.rsplit("/", 1)[-1]], defs)
        return {
            k: _inline_refs(v, defs)
            for k, v in node.items()
            # 只拿掉 schema 註記的 title（字串），不能拿掉名為 title 的屬性
            if k != "$defs" and not (k == "title" and isinstance(v, str))
        }
    if isinstance(node, list):
        return [_inline_refs(item, defs) for item in node]
    return node


def tool_schema(model: type[BaseModel]) -> dict[str, Any]:
    """提交工具的 input_schema：頂層欄位寫型別，不內嵌整份 DSL `$defs`。"""
    schema = model.model_json_schema()
    inlined: dict[str, Any] = _inline_refs(schema, schema.get("$defs", {}))
    return inlined


def example_dsl() -> dict[str, Any]:
    """prompt 範例與測試樣本共用的 DSL：`jb_one_dsl.mvp_example()`。

    含報表：P6-g2 #72 起由 A04 產生 `reports`（之前這裡會把報表拿掉）。
    """
    return mvp_example()


def example_json(*keys: str) -> str:
    """`example_dsl()` 的對應段落（prompt 範例從套件讀，不複製進程式碼）。"""
    example = example_dsl()
    return json.dumps({key: example[key] for key in keys}, ensure_ascii=False, indent=1)


# ---- Pydantic 錯誤 → ValidationIssue ----


def pydantic_issues(exc: ValidationError) -> list[ValidationIssue]:
    return [
        ValidationIssue(json_path(error["loc"]), f"fragment.{error['type']}", str(error["msg"]))
        for error in exc.errors()
    ]


# ---- 暫時 DSL ----


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [item for item in _list(value) if isinstance(item, dict)]


def _skeleton(fragments: Mapping[str, Any]) -> dict[str, Any]:
    skeleton = fragments.get(STAGE_SKELETON, {}).get("skeleton")
    return skeleton if isinstance(skeleton, dict) else {}


def previous_services(inputs: GenerationInputs) -> list[Any]:
    services = (inputs.previous_dsl or {}).get("services")
    return _list(services)


def stage_reports(
    fragments: Mapping[str, Any], previous_dsl: Mapping[str, Any] | None
) -> list[Any]:
    """`reports`：UI 片段有 `reports` 鍵就用它（P6-g2 #72 起由 A04 產生），否則沿用上一版。

    舊任務（#72 之前）的 UI 片段沒有 `reports` 鍵；那時報表只能沿用上一版。
    """
    ui = fragments.get(STAGE_UI) or {}
    if "reports" in ui:
        return _list(ui.get("reports"))
    return _list((previous_dsl or {}).get("reports"))


def _put_reports(dsl: dict[str, Any], reports: list[Any]) -> dict[str, Any]:
    """`reports` 放在 `services` 之前（欄位順序同 `ApplicationDsl`）；空陣列不放這一段。"""
    if not reports:
        return dsl
    services = dsl.pop("services")
    dsl["reports"] = reports
    dsl["services"] = services
    return dsl


def _stub_dashboard(entity: str) -> dict[str, Any]:
    return {
        "code": STUB_DASHBOARD,
        "name": "stub",
        "widgets": [
            {
                "code": STUB_WIDGET,
                "type": "count",
                "title": "stub",
                "entity": entity,
            }
        ],
    }


def _stub_approvals(skeleton: Mapping[str, Any], roles: list[dict[str, Any]]) -> list[Any]:
    """skeleton 中每個有 `approval_states` 的實體一筆 stub 簽核（讓 `state` 欄位能被引用）。"""
    role = str(roles[0].get("code")) if roles else STUB_ROLE
    approvals: list[Any] = []
    for entity in _dicts(skeleton.get("entities")):
        states = _dicts(entity.get("approval_states"))
        if not states:
            continue
        first = states[0].get("code")
        approvals.append(
            {
                "entity": entity.get("code"),
                "initial_state": first,
                "states": [
                    {"code": s.get("code"), "name": s.get("name") or "stub"} for s in states
                ],
                "transitions": [
                    {
                        "code": STUB_TRANSITION,
                        "name": "stub",
                        "from": [first],
                        "to": first,
                        "roles": [role],
                    }
                ],
            }
        )
    return approvals


def provisional_dsl(
    stage: str, inputs: GenerationInputs, fragment: Mapping[str, Any]
) -> dict[str, Any]:
    """組一份暫時 DSL（見模組說明的表格）。`stage` 是 app_skeleton 以外的階段。"""
    fragments: dict[str, Any] = {**inputs.fragments, stage: dict(fragment)}
    skeleton_fragment: dict[str, Any] = fragments.get(STAGE_SKELETON, {})
    roles = _dicts(skeleton_fragment.get("roles"))
    entities = _dicts(fragments.get(STAGE_DATA_MODEL, {}).get("entities"))
    dsl: dict[str, Any] = {
        "dsl_version": "1.0",
        "app": {"code": inputs.app_code, **(skeleton_fragment.get("app") or {})},
        "roles": roles,
        "entities": entities,
        "pages": _list(fragments.get(STAGE_UI, {}).get("pages")),
        "menu": _list(skeleton_fragment.get("menu")),
        "permissions": _list(fragments.get(STAGE_DATA_MODEL, {}).get("permissions")),
        "approvals": _list(fragments.get(STAGE_WORKFLOW, {}).get("approvals")),
        "dashboards": _list(fragments.get(STAGE_UI, {}).get("dashboards")),
        "services": previous_services(inputs),
    }
    if stage == STAGE_DATA_MODEL:
        first = str(entities[0].get("code")) if entities else STUB_ENTITY
        dsl["menu"] = []
        dsl["pages"] = [
            {"code": STUB_PAGE, "type": "dashboard", "title": "stub", "dashboard": STUB_DASHBOARD}
        ]
        dsl["dashboards"] = [_stub_dashboard(first)]
        dsl["approvals"] = []
    elif stage == STAGE_UI:
        dsl["approvals"] = _stub_approvals(_skeleton(fragments), roles)
    if stage != STAGE_DATA_MODEL:
        # data_model 階段的頁面與 Dashboard 是 stub，沒有報表頁，不放報表也能驗
        _put_reports(dsl, stage_reports(fragments, inputs.previous_dsl))
    return dsl


def assemble_dsl(
    fragments: Mapping[str, Mapping[str, Any]],
    *,
    app_code: str,
    previous_dsl: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """四段片段 → 整份 DSL（欄位順序同 `ApplicationDsl`）；`services` 沿用上一版，`reports` 見
    `stage_reports()`。純函式。"""
    skeleton = fragments.get(STAGE_SKELETON, {})
    data_model = fragments.get(STAGE_DATA_MODEL, {})
    ui = fragments.get(STAGE_UI, {})
    workflow = fragments.get(STAGE_WORKFLOW, {})
    app: dict[str, Any] = {"code": app_code}
    for key, value in (skeleton.get("app") or {}).items():
        if key != "code":
            app[key] = value
    services = (previous_dsl or {}).get("services")
    assembled: dict[str, Any] = {
        "dsl_version": "1.0",
        "app": app,
        "roles": _list(skeleton.get("roles")),
        "entities": _list(data_model.get("entities")),
        "pages": _list(ui.get("pages")),
        "menu": _list(skeleton.get("menu")),
        "permissions": _list(data_model.get("permissions")),
        "approvals": _list(workflow.get("approvals")),
        "dashboards": _list(ui.get("dashboards")),
        "services": _list(services),
    }
    return _put_reports(assembled, stage_reports(fragments, previous_dsl))


# ---- 驗證 ----


class _Issues:
    def __init__(self) -> None:
        self.items: list[ValidationIssue] = []

    def add(self, path: str, code: str, message: str) -> None:
        self.items.append(ValidationIssue(path, code, message))


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith((f"{prefix}.", f"{prefix}["))


def _keep(issues: Iterable[ValidationIssue], prefixes: tuple[str, ...]) -> list[ValidationIssue]:
    return [i for i in issues if any(_under(i.path, p) for p in prefixes)]


def _walk_menu(items: list[Any], base: str, visit: Callable[[dict[str, Any], str], None]) -> None:
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        path = f"{base}[{index}]"
        visit(item, path)
        _walk_menu(_list(item.get("children")), f"{path}.children", visit)


def _check_codes(
    out: _Issues, items: list[dict[str, Any]], base: str, what: str, key: str = "code"
) -> set[str]:
    seen: set[str] = set()
    for index, item in enumerate(items):
        code = str(item.get(key))
        path = f"{base}[{index}].{key}"
        if not CODE_PATTERN.match(code):
            out.add(
                path,
                "skeleton.invalid_code",
                f"{what}代碼 {code!r} 只能用小寫英文、數字與底線，且以英文字母開頭",
            )
        if code in seen:
            out.add(path, "skeleton.duplicate_code", f"{what}代碼 {code!r} 重複")
        seen.add(code)
    return seen


def _skeleton_issues(
    inputs: GenerationInputs, fragment: Mapping[str, Any]
) -> list[ValidationIssue]:
    # 這時還沒有實體與頁面（Schema 要求至少一個），只驗這三段的結構；引用由下面的自訂檢查負責
    instance = {
        "app": {"code": inputs.app_code, **(fragment.get("app") or {})},
        "roles": fragment.get("roles"),
        "menu": fragment.get("menu"),
    }
    found = list(validate_sections(instance))
    out = _Issues()
    out.items.extend(found)

    skeleton = fragment.get("skeleton") or {}
    roles = {str(r.get("code")) for r in _dicts(fragment.get("roles"))}
    modules = _dicts(skeleton.get("modules"))
    entities = _dicts(skeleton.get("entities"))
    pages = _dicts(skeleton.get("pages"))
    _check_codes(out, modules, "$.skeleton.modules", "模組")
    entity_codes = _check_codes(out, entities, "$.skeleton.entities", "實體")
    page_codes = _check_codes(out, pages, "$.skeleton.pages", "頁面")
    if not entities:
        out.add("$.skeleton.entities", "skeleton.min_items", "至少要規劃一個實體")
    if not pages:
        out.add("$.skeleton.pages", "skeleton.min_items", "至少要規劃一個頁面")
    for i, entity in enumerate(entities):
        _check_codes(
            out,
            _dicts(entity.get("approval_states")),
            f"$.skeleton.entities[{i}].approval_states",
            "簽核狀態",
        )

    def need_roles(values: Any, path: str) -> None:
        for k, role in enumerate(_list(values)):
            if role not in roles:
                out.add(f"{path}[{k}]", "skeleton.unknown_role", f"引用了不存在的角色 {role!r}")

    for i, page in enumerate(pages):
        base = f"$.skeleton.pages[{i}]"
        page_entity, dashboard = page.get("entity"), page.get("dashboard")
        if page_entity is not None and page_entity not in entity_codes:
            out.add(
                f"{base}.entity", "skeleton.unknown_entity", f"引用了不存在的實體 {page_entity!r}"
            )
        if page.get("type") == "dashboard":
            if not dashboard:
                out.add(
                    f"{base}.dashboard", "skeleton.required", "dashboard 頁必須指定 dashboard 代碼"
                )
        elif page.get("type") == "report":
            if not page.get("report"):
                out.add(f"{base}.report", "skeleton.required", "report 頁必須指定報表代碼 report")
            elif not CODE_PATTERN.match(str(page.get("report"))):
                out.add(
                    f"{base}.report",
                    "skeleton.invalid_code",
                    f"報表代碼 {page.get('report')!r} 只能用小寫英文、數字與底線，且以英文字母開頭",
                )
        elif not page_entity:
            out.add(f"{base}.entity", "skeleton.required", f"{page.get('type')} 頁必須指定 entity")
        need_roles(page.get("roles"), f"{base}.roles")
    for i, module in enumerate(modules):
        for k, code in enumerate(_list(module.get("entities"))):
            if code not in entity_codes:
                out.add(
                    f"$.skeleton.modules[{i}].entities[{k}]",
                    "skeleton.unknown_entity",
                    f"引用了不存在的實體 {code!r}",
                )
        for k, code in enumerate(_list(module.get("pages"))):
            if code not in page_codes:
                out.add(
                    f"$.skeleton.modules[{i}].pages[{k}]",
                    "skeleton.unknown_page",
                    f"引用了不在 skeleton.pages 的頁面 {code!r}",
                )
    for i, scope in enumerate(_dicts(skeleton.get("row_scopes"))):
        if scope.get("role") not in roles:
            out.add(
                f"$.skeleton.row_scopes[{i}].role",
                "skeleton.unknown_role",
                f"引用了不存在的角色 {scope.get('role')!r}",
            )

    def visit(item: dict[str, Any], path: str) -> None:
        page = item.get("page")
        if isinstance(page, str) and page not in page_codes:
            out.add(
                f"{path}.page",
                "skeleton.unknown_page",
                f"選單引用了不在 skeleton.pages 的頁面 {page!r}",
            )
        need_roles(item.get("roles"), f"{path}.roles")

    _walk_menu(_list(fragment.get("menu")), "$.menu", visit)
    return sorted(
        {(i.path, i.code, i.message): i for i in out.items}.values(), key=lambda i: i.path
    )


def _data_model_custom(
    inputs: GenerationInputs, fragment: Mapping[str, Any]
) -> list[ValidationIssue]:
    out = _Issues()
    have = {str(e.get("code")) for e in _dicts(fragment.get("entities"))}
    for entity in _dicts(_skeleton(inputs.fragments).get("entities")):
        if entity.get("code") not in have:
            out.add(
                "$.entities",
                "skeleton.missing_entity",
                f"缺少應用架構（skeleton）規劃的實體 {entity.get('code')!r}",
            )
    return out.items


def _ui_custom(inputs: GenerationInputs, fragment: Mapping[str, Any]) -> list[ValidationIssue]:
    out = _Issues()
    pages = _dicts(fragment.get("pages"))
    by_code = {str(p.get("code")): (i, p) for i, p in enumerate(pages)}
    for planned in _dicts(_skeleton(inputs.fragments).get("pages")):
        code = str(planned.get("code"))
        found = by_code.get(code)
        if found is None:
            out.add(
                "$.pages", "skeleton.missing_page", f"缺少應用架構（skeleton）規劃的頁面 {code!r}"
            )
            continue
        index, page = found
        if page.get("type") != planned.get("type"):
            out.add(
                f"$.pages[{index}].type",
                "skeleton.page_type",
                f"頁面 {code!r} 在 skeleton 的 type 是 {planned.get('type')!r}",
            )
        for key in ("entity", "dashboard", "report"):
            if planned.get(key) is not None and page.get(key) != planned.get(key):
                out.add(
                    f"$.pages[{index}].{key}",
                    "skeleton.page_ref",
                    f"頁面 {code!r} 在 skeleton 的 {key} 是 {planned.get(key)!r}",
                )
    return out.items


def _workflow_custom(
    inputs: GenerationInputs, fragment: Mapping[str, Any]
) -> list[ValidationIssue]:
    out = _Issues()
    approvals = _dicts(fragment.get("approvals"))
    by_entity = {str(a.get("entity")): (i, a) for i, a in enumerate(approvals)}
    for entity in _dicts(_skeleton(inputs.fragments).get("entities")):
        planned = [str(s.get("code")) for s in _dicts(entity.get("approval_states"))]
        if not planned:
            continue
        code = entity.get("code")
        found = by_entity.get(str(code))
        if found is None:
            out.add(
                "$.approvals",
                "skeleton.missing_approval",
                f"實體 {code!r} 在 skeleton 規劃了簽核狀態，但沒有簽核流程",
            )
            continue
        index, approval = found
        have = {str(s.get("code")) for s in _dicts(approval.get("states"))}
        for state in planned:
            if state not in have:
                out.add(
                    f"$.approvals[{index}].states",
                    "skeleton.missing_state",
                    f"缺少 skeleton 規劃的狀態 {state!r}",
                )
    return out.items


def stage_issues(
    stage: str, inputs: GenerationInputs, fragment: Mapping[str, Any]
) -> list[ValidationIssue]:
    """驗證本階段的片段；回傳路徑落在本階段段落的錯誤（空＝合格）。

    `fragment` 是 `FragmentModel.fragment()` 的內容；前面階段的片段由 `inputs.fragments` 提供。
    """
    if stage == STAGE_SKELETON:
        return _skeleton_issues(inputs, fragment)
    result = validate(provisional_dsl(stage, inputs, fragment))
    issues = list(result.issues)
    if stage in _OWN_PREFIXES:
        issues = _keep(issues, _OWN_PREFIXES[stage])
    custom = {
        STAGE_DATA_MODEL: _data_model_custom,
        STAGE_UI: _ui_custom,
        STAGE_WORKFLOW: _workflow_custom,
    }.get(stage)
    if custom is not None:
        issues.extend(custom(inputs, fragment))
    return sorted(issues, key=lambda i: i.path)


# ---- 由整份 DSL 推導 skeleton ----


def derive_skeleton(dsl: Mapping[str, Any]) -> dict[str, Any]:
    """整份 DSL → skeleton（模組由選單群組推導、簽核狀態取自 approvals、資料列範圍取最寬權限）。"""
    pages = [p for p in _dicts(dsl.get("pages")) if p.get("type") in PAGE_TYPES]
    page_by_code = {str(p["code"]): p for p in pages}
    approvals = {str(a.get("entity")): a for a in _dicts(dsl.get("approvals"))}
    entities = [
        {
            "code": e["code"],
            "name": e["name"],
            "purpose": e.get("description") or f"管理{e['name']}",
            "approval_states": [
                {"code": s["code"], "name": s["name"]}
                for s in _dicts(approvals.get(str(e["code"]), {}).get("states"))
            ],
        }
        for e in _dicts(dsl.get("entities"))
    ]

    def page_codes(item: dict[str, Any]) -> list[str]:
        if isinstance(item.get("page"), str):
            return [item["page"]]
        return [c["page"] for c in _dicts(item.get("children")) if isinstance(c.get("page"), str)]

    modules: list[dict[str, Any]] = []
    used: set[str] = set()
    for item in _dicts(dsl.get("menu")):
        codes = [c for c in page_codes(item) if c in page_by_code]
        owned = [str(page_by_code[c]["entity"]) for c in codes if page_by_code[c].get("entity")]
        first = page_by_code[codes[0]] if codes else {}
        # 沒有實體的群組：儀表板用 dashboard 代碼，報表頁（P6-g2 #72）統一叫 reports
        base = (
            owned[0]
            if owned
            else str(first.get("dashboard") or ("reports" if first.get("report") else ""))
            or f"module_{len(modules) + 1}"
        )
        code, n = base, 2
        while code in used:
            code, n = f"{base}_{n}", n + 1
        used.add(code)
        modules.append(
            {
                "code": code,
                "name": item["name"],
                "entities": list(dict.fromkeys(owned)),
                "pages": codes,
            }
        )
    # 沒在選單的頁面（例如明細頁）併入同一個實體的模組
    listed = {c for m in modules for c in m["pages"]}
    for page in pages:
        if page["code"] in listed or not modules:
            continue
        home = next((m for m in modules if page.get("entity") in m["entities"]), modules[0])
        home["pages"].append(page["code"])
    skeleton_pages = [
        {
            "code": p["code"],
            "type": p["type"],
            "title": p["title"],
            **({"entity": p["entity"]} if p.get("entity") else {}),
            **({"dashboard": p["dashboard"]} if p.get("dashboard") else {}),
            **({"report": p["report"]} if p.get("report") else {}),
            "roles": list(p.get("roles") or []),
        }
        for p in pages
    ]
    widest: dict[str, str] = {}
    for permission in _dicts(dsl.get("permissions")):
        role, scope = str(permission["role"]), str(permission["scope"])
        if role not in widest or ROW_SCOPES.index(scope) > ROW_SCOPES.index(widest[role]):
            widest[role] = scope
    names = {str(r["code"]): r["name"] for r in _dicts(dsl.get("roles"))}
    row_scopes = [
        {
            "role": role,
            "scope": scope,
            "reason": f"{names.get(role, role)}依職責只需要這個範圍的資料",
        }
        for role, scope in widest.items()
    ]
    return {
        "modules": modules,
        "entities": entities,
        "pages": skeleton_pages,
        "row_scopes": row_scopes,
    }
