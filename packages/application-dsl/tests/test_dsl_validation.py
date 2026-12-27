"""validate()／load_dsl() 的對外行為：MVP 範例通過、每一類違規都回報到正確的 JSON 路徑。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from jb_one_dsl import (
    LATEST_DSL_VERSION,
    MVP_EXAMPLE,
    SUPPORTED_DSL_VERSIONS,
    DslValidationError,
    example_names,
    json_schema,
    load_dsl,
    load_example,
    mvp_example,
    validate,
)

Dsl = dict[str, Any]
Mutation = Callable[[Dsl], object]


def _submit(dsl: Dsl) -> Dsl:
    transition: Dsl = dsl["approvals"][0]["transitions"][0]
    assert transition["code"] == "submit"
    return transition


def _issues(mutate: Mutation) -> list[tuple[str, str]]:
    dsl = mvp_example()
    mutate(dsl)
    result = validate(dsl)
    assert not result.ok
    assert result.dsl is None
    return [(issue.path, issue.code) for issue in result.issues]


# ---- MVP 範例 ----


def test_mvp_example_passes_validation() -> None:
    result = validate(mvp_example())

    assert result.ok, [str(i) for i in result.issues]
    assert result.issues == ()
    assert result.dsl_version == "1.0"
    assert result.dsl is not None
    assert result.dsl.app.code == "it_request"


def test_mvp_example_round_trips_through_model() -> None:
    dsl = load_dsl(mvp_example())

    assert dsl.to_json() == mvp_example()


def test_mvp_example_covers_the_it_request_scenario() -> None:
    dsl = mvp_example()

    assert [e["code"] for e in dsl["entities"]] == ["work_request"]
    roles = {r["code"]: r for r in dsl["roles"]}
    assert set(roles) == {"applicant", "it_staff", "manager"}
    assert roles["applicant"].get("default") is True

    approval = dsl["approvals"][0]
    states = [s["code"] for s in approval["states"]]
    for state in ("draft", "pending_manager", "pending_assignment", "assigned", "in_progress"):
        assert state in states
    assert approval["initial_state"] == "draft"
    transitions = {t["code"]: t for t in approval["transitions"]}
    assert transitions["submit"]["reject_to"] == "returned"
    steps = transitions["submit"]["steps"]
    assert steps[0]["approvers"] == [{"type": "department_manager"}]
    assert steps[1]["condition"] == {"field": "estimated_hours", "op": "gt", "value": 40}
    assert transitions["assign"]["to"] == "assigned"
    assert transitions["start"]["to"] == "in_progress"
    assert transitions["close"]["to"] == "closed"

    scopes = {p["role"]: p["scope"] for p in dsl["permissions"]}
    assert scopes == {"applicant": "own", "manager": "department", "it_staff": "all"}
    assert len(dsl["dashboards"][0]["widgets"]) == 3
    assert dsl["services"] == []


def test_examples_are_listed_and_returned_as_fresh_copies() -> None:
    assert MVP_EXAMPLE in example_names()
    first = load_example(MVP_EXAMPLE)
    first["app"]["name"] = "改掉"

    assert mvp_example()["app"]["name"] == "IT 工作需求管理系統"
    with pytest.raises(KeyError):
        load_example("not_there")


# ---- 每一類違規 ----

VIOLATIONS: list[tuple[str, Mutation, str, str]] = [
    # 字串運算式
    (
        "簽核步驟條件寫成字串運算式",
        lambda d: _submit(d)["steps"][1].__setitem__("condition", "estimated_hours > 40"),
        "$.approvals[0].transitions[0].steps[1].condition",
        "schema.expression_not_allowed",
    ),
    (
        "巢狀 and 裡的字串運算式",
        lambda d: d["dashboards"][0]["widgets"][2]["condition"]["and"].__setitem__(
            1, "closed_at >= now()"
        ),
        "$.dashboards[0].widgets[2].condition.and[1]",
        "schema.expression_not_allowed",
    ),
    (
        "條件物件夾帶 expr 鍵",
        lambda d: _submit(d)["steps"][1].__setitem__("condition", {"expr": "a > b"}),
        "$.approvals[0].transitions[0].steps[1].condition",
        "schema.one_of",
    ),
    # 引用不存在的欄位
    (
        "列表頁欄位不存在",
        lambda d: d["pages"][0]["columns"].append("budget"),
        "$.pages[0].columns[8]",
        "ref.unknown_field",
    ),
    (
        "表單頁欄位不存在",
        lambda d: d["pages"][1]["sections"][0]["fields"].append("budget"),
        "$.pages[1].sections[0].fields[4]",
        "ref.unknown_field",
    ),
    (
        "transition 要填的欄位不存在",
        lambda d: d["approvals"][0]["transitions"][1]["fields"][0].__setitem__("field", "owner"),
        "$.approvals[0].transitions[1].fields[0].field",
        "ref.unknown_field",
    ),
    # 引用不存在的狀態
    (
        "transition 目標狀態不存在",
        lambda d: d["approvals"][0]["transitions"][1].__setitem__("to", "done"),
        "$.approvals[0].transitions[1].to",
        "ref.unknown_state",
    ),
    (
        "簽核步驟狀態不存在",
        lambda d: _submit(d)["steps"][0].__setitem__("state", "waiting_boss"),
        "$.approvals[0].transitions[0].steps[0].state",
        "ref.unknown_state",
    ),
    (
        "條件比對不存在的狀態值",
        lambda d: d["dashboards"][0]["widgets"][2]["condition"]["and"][0].__setitem__(
            "value", "finished"
        ),
        "$.dashboards[0].widgets[2].condition.and[0].value",
        "ref.unknown_state",
    ),
    # 引用不存在的角色
    (
        "權限的角色不存在",
        lambda d: d["permissions"][0].__setitem__("role", "boss"),
        "$.permissions[0].role",
        "ref.unknown_role",
    ),
    (
        "transition 允許的角色不存在",
        lambda d: _submit(d)["roles"].append("boss"),
        "$.approvals[0].transitions[0].roles[1]",
        "ref.unknown_role",
    ),
    (
        "核准人角色不存在",
        lambda d: _submit(d)["steps"][1]["approvers"][0].__setitem__("role", "cio"),
        "$.approvals[0].transitions[0].steps[1].approvers[0].role",
        "ref.unknown_role",
    ),
    (
        "選單角色不存在",
        lambda d: d["menu"][1]["roles"].append("boss"),
        "$.menu[1].roles[2]",
        "ref.unknown_role",
    ),
    # 引用不存在的服務
    (
        "選單引用未宣告的程式碼服務",
        lambda d: d["menu"].append(
            {"name": "報表", "service_page": {"service": "report", "page": "main"}}
        ),
        "$.menu[2].service_page.service",
        "ref.unknown_service",
    ),
    # 引用不存在的實體
    (
        "權限的實體不存在",
        lambda d: d["permissions"][0].__setitem__("entity", "ticket"),
        "$.permissions[0].entity",
        "ref.unknown_entity",
    ),
    (
        "reference 欄位指向不存在的實體",
        lambda d: d["entities"][0]["fields"].append(
            {"code": "parent", "name": "上層", "type": "reference", "entity": "ticket"}
        ),
        "$.entities[0].fields[11].entity",
        "ref.unknown_entity",
    ),
    # 未知型別
    (
        "欄位型別不存在",
        lambda d: d["entities"][0]["fields"][0].__setitem__("type", "money"),
        "$.entities[0].fields[0].type",
        "schema.unknown_type",
    ),
    (
        "頁面型別不存在",
        lambda d: d["pages"][0].__setitem__("type", "kanban"),
        "$.pages[0].type",
        "schema.unknown_type",
    ),
    (
        "核准人解析規則不存在",
        lambda d: _submit(d)["steps"][0]["approvers"].append({"type": "boss"}),
        "$.approvals[0].transitions[0].steps[0].approvers[1].type",
        "schema.unknown_type",
    ),
    # 空 roles
    ("roles 是空陣列", lambda d: d.__setitem__("roles", []), "$.roles", "schema.min_items"),
    # 條件引用未宣告欄位
    (
        "簽核步驟條件引用未宣告欄位",
        lambda d: _submit(d)["steps"][1]["condition"].__setitem__("field", "cost"),
        "$.approvals[0].transitions[0].steps[1].condition.field",
        "ref.unknown_field",
    ),
    (
        "Dashboard 條件引用未宣告欄位",
        lambda d: d["dashboards"][0]["widgets"][2]["condition"]["and"][1].__setitem__(
            "field", "finished_at"
        ),
        "$.dashboards[0].widgets[2].condition.and[1].field",
        "ref.unknown_field",
    ),
    (
        "沒有簽核流程的實體不能用 state",
        lambda d: d.__setitem__("approvals", []),
        "$.pages[0].columns[3]",
        "ref.unknown_field",
    ),
    # 其他結構與語意規則
    (
        "平行步驟缺 all／any",
        lambda d: _submit(d)["steps"][0].pop("mode"),
        "$.approvals[0].transitions[0].steps[0].mode",
        "schema.required",
    ),
    (
        "有簽核步驟卻沒有 reject_to",
        lambda d: _submit(d).pop("reject_to"),
        "$.approvals[0].transitions[0].reject_to",
        "ref.missing_reject_to",
    ),
    (
        "沒有 default 角色且 permissions 為空",
        lambda d: d.update(permissions=[], roles=[{"code": "applicant", "name": "申請人"}]),
        "$.permissions",
        "ref.no_access",
    ),
    (
        "不允許的屬性",
        lambda d: d["app"].__setitem__("script", "alert(1)"),
        "$.app.script",
        "schema.additional_properties",
    ),
    (
        "表單頁不能填系統欄位",
        lambda d: d["pages"][1]["sections"][0]["fields"].append("created_by"),
        "$.pages[1].sections[0].fields[4]",
        "ref.system_field",
    ),
    (
        "角色代碼重複",
        lambda d: d["roles"].append({"code": "manager", "name": "主管二"}),
        "$.roles[3].code",
        "ref.duplicate_code",
    ),
    (
        "代碼格式錯誤",
        lambda d: d["entities"][0].__setitem__("code", "WorkRequest"),
        "$.entities[0].code",
        "schema.pattern",
    ),
    (
        "加總非數字欄位",
        lambda d: d["dashboards"][0]["widgets"].append(
            {
                "code": "sum_title",
                "type": "sum",
                "title": "加總",
                "entity": "work_request",
                "field": "title",
            }
        ),
        "$.dashboards[0].widgets[3].field",
        "ref.invalid_field_type",
    ),
    (
        "widget 分組欄位不存在（#84）",
        lambda d: d["dashboards"][0]["widgets"][0].__setitem__("group_by", "status"),
        "$.dashboards[0].widgets[0].group_by",
        "ref.unknown_field",
    ),
    (
        "widget 加總欄位不存在（#84）",
        lambda d: d["dashboards"][0]["widgets"].append(
            {
                "code": "sum_cost",
                "type": "sum",
                "title": "加總",
                "entity": "work_request",
                "field": "cost",
            }
        ),
        "$.dashboards[0].widgets[3].field",
        "ref.unknown_field",
    ),
    (
        "widget 引用不存在的實體（#84）",
        lambda d: d["dashboards"][0]["widgets"][2].__setitem__("entity", "ticket"),
        "$.dashboards[0].widgets[2].entity",
        "ref.unknown_entity",
    ),
    (
        "enum 預設值不在選項內",
        lambda d: d["entities"][0]["fields"][2]["default"].__setitem__("literal", "critical"),
        "$.entities[0].fields[2].default.literal",
        "ref.invalid_value",
    ),
    # #80 平行實作的設計決定（PR #96 review 時補上）
    (
        "沒有簽核步驟的 transition 至少一個角色",
        lambda d: d["approvals"][0]["transitions"][1].__setitem__("roles", []),
        "$.approvals[0].transitions[1].roles",
        "schema.min_items",
    ),
    (
        "department_manager 的 field 必須是 department 欄位",
        lambda d: _submit(d)["steps"][0]["approvers"][0].__setitem__("field", "assignee"),
        "$.approvals[0].transitions[0].steps[0].approvers[0].field",
        "ref.invalid_field_type",
    ),
    (
        "user 欄位不能寫死預設值",
        lambda d: d["entities"][0]["fields"][6].__setitem__("default", {"literal": "u-001"}),
        "$.entities[0].fields[6].default.literal",
        "ref.invalid_value",
    ),
    (
        "deleted_at 不能被引用",
        lambda d: d["pages"][0]["columns"].append("deleted_at"),
        "$.pages[0].columns[8]",
        "ref.unknown_field",
    ),
    (
        "實體代碼不能用 runtime 保留的表名",
        lambda d: d["entities"].append(
            {
                "code": "outbox",
                "name": "外寄",
                "fields": [{"code": "x", "name": "x", "type": "text"}],
            }
        ),
        "$.entities[1].code",
        "ref.reserved_entity",
    ),
    (
        "頁面代碼不能用 test（測試環境的網址）",
        lambda d: d["pages"][0].__setitem__("code", "test"),
        "$.pages[0].code",
        "ref.reserved_page",
    ),
    (
        "default 角色最多一個",
        lambda d: d["roles"][1].__setitem__("default", True),
        "$.roles[1].default",
        "ref.multiple_default_roles",
    ),
    (
        "選單最多兩層",
        lambda d: d["menu"][0]["children"].append(
            {"name": "第三層", "children": [{"name": "需求單", "page": "request_list"}]}
        ),
        "$.menu[0].children[2]",
        "schema.one_of",
    ),
    (
        "group_by 不接受 date 欄位",
        lambda d: d["dashboards"][0]["widgets"][0].__setitem__("group_by", "expected_date"),
        "$.dashboards[0].widgets[0].group_by",
        "ref.invalid_field_type",
    ),
    (
        "dsl_version 不支援",
        lambda d: d.__setitem__("dsl_version", "2.0"),
        "$.dsl_version",
        "version.unsupported",
    ),
    (
        "缺少 dsl_version",
        lambda d: d.pop("dsl_version"),
        "$.dsl_version",
        "version.missing",
    ),
]


@pytest.mark.parametrize(
    ("mutate", "path", "code"),
    [pytest.param(m, p, c, id=label) for label, m, p, c in VIOLATIONS],
)
def test_violation_is_reported_at_json_path(mutate: Mutation, path: str, code: str) -> None:
    assert (path, code) in _issues(mutate)


def test_issue_messages_are_human_readable() -> None:
    dsl = mvp_example()
    _submit(dsl)["steps"][1]["condition"] = "estimated_hours > 40"

    issue = validate(dsl).issues[0]

    assert "不接受字串" in issue.message
    assert str(issue).startswith("$.approvals[0].transitions[0].steps[1].condition: ")


def test_non_object_input_is_rejected() -> None:
    result = validate(["not", "an", "object"])

    assert [(i.path, i.code) for i in result.issues] == [("$", "schema.type")]


def test_structural_errors_skip_reference_checks() -> None:
    dsl = mvp_example()
    dsl["roles"] = []
    dsl["pages"][0]["columns"].append("budget")

    codes = {issue.code for issue in validate(dsl).issues}

    assert codes == {"schema.min_items"}


def test_department_manager_can_point_to_a_department_field() -> None:
    dsl = mvp_example()
    _submit(dsl)["steps"][0]["approvers"][0]["field"] = "created_department_id"

    assert validate(dsl).ok


def test_user_and_department_defaults_come_from_context() -> None:
    dsl = mvp_example()
    dsl["entities"][0]["fields"][6]["default"] = {"from": "current_user"}
    dsl["entities"][0]["fields"].append(
        {
            "code": "owner_department",
            "name": "負責部門",
            "type": "department",
            "default": {"from": "current_user_department"},
        }
    )

    assert validate(dsl).ok


# ---- services（ADR-0002、P4-b） ----


def _with_services(dsl: Dsl) -> Dsl:
    """加上一個 api 服務與一個 page 服務，並放上嵌入頁、選單與動作。"""
    dsl["services"] = [
        {
            "code": "report_api",
            "name": "報表 API",
            "kind": "api",
            "endpoints": [
                {"code": "export", "method": "GET", "path": "/export"},
                {"code": "approve", "method": "POST", "path": "/requests/{id}/approve"},
            ],
        },
        {
            "code": "report_page",
            "name": "報表頁",
            "kind": "page",
            "pages": [{"code": "main", "title": "報表", "path": "/"}],
        },
    ]
    dsl["pages"].append(
        {
            "code": "report_embed",
            "type": "service",
            "title": "進階報表",
            "service": "report_page",
            "path": "/",
        }
    )
    dsl["pages"][0]["actions"] = [
        {
            "code": "export",
            "name": "匯出",
            "service": "report_api",
            "method": "GET",
            "path": "/export",
        }
    ]
    dsl["pages"][2]["actions"] = [
        {
            "code": "approve",
            "name": "核可",
            "service": "report_api",
            "method": "POST",
            "path": "/requests/{id}/approve",
            "roles": ["manager"],
            "confirm": True,
        }
    ]
    dsl["menu"].append({"name": "報表", "service_page": {"service": "report_page", "page": "main"}})
    return dsl


def test_empty_services_pass() -> None:
    dsl = mvp_example()
    dsl["services"] = []

    assert validate(dsl).ok


def test_embedded_page_actions_and_menu_references_pass() -> None:
    dsl = _with_services(mvp_example())

    result = validate(dsl)

    assert result.ok, [str(i) for i in result.issues]
    assert result.dsl is not None
    assert result.dsl.to_json() == dsl


def test_service_without_kind_is_still_valid() -> None:
    dsl = _with_services(mvp_example())
    for service in dsl["services"]:
        del service["kind"]

    assert validate(dsl).ok


def test_service_page_must_exist_in_service() -> None:
    def mutate(d: Dsl) -> None:
        d["services"] = [{"code": "report_page", "name": "進階報表", "kind": "page"}]
        d["menu"].append(
            {"name": "報表", "service_page": {"service": "report_page", "page": "main"}}
        )

    assert ("$.menu[2].service_page.page", "ref.unknown_page") in _issues(mutate)


def _fix_actions_path(d: Dsl, path: str) -> None:
    d["pages"][0]["actions"][0]["path"] = path


@pytest.mark.parametrize(
    ("title", "mutate", "path", "code"),
    [
        (
            "嵌入頁引用未宣告的服務",
            lambda d: d["pages"][4].__setitem__("service", "ghost"),
            "$.pages[4].service",
            "ref.unknown_service",
        ),
        (
            "嵌入頁指到 api 服務",
            lambda d: d["pages"][4].__setitem__("service", "report_api"),
            "$.pages[4].service",
            "ref.invalid_service_kind",
        ),
        (
            "嵌入頁的路徑沒有宣告",
            lambda d: d["pages"][4].__setitem__("path", "/other"),
            "$.pages[4].path",
            "ref.unknown_service_path",
        ),
        (
            "嵌入頁引用不存在的角色",
            lambda d: d["pages"][4].__setitem__("roles", ["boss"]),
            "$.pages[4].roles[0]",
            "ref.unknown_role",
        ),
        (
            "action 引用未宣告的服務",
            lambda d: d["pages"][0]["actions"][0].__setitem__("service", "ghost"),
            "$.pages[0].actions[0].service",
            "ref.unknown_service",
        ),
        (
            "action 指到 page 服務",
            lambda d: d["pages"][0]["actions"][0].__setitem__("service", "report_page"),
            "$.pages[0].actions[0].service",
            "ref.invalid_service_kind",
        ),
        (
            "action 的端點沒有宣告",
            lambda d: d["pages"][0]["actions"][0].__setitem__("method", "DELETE"),
            "$.pages[0].actions[0].path",
            "ref.unknown_service_path",
        ),
        (
            "action 引用不存在的角色",
            lambda d: d["pages"][0]["actions"][0].__setitem__("roles", ["boss"]),
            "$.pages[0].actions[0].roles[0]",
            "ref.unknown_role",
        ),
        (
            "同一頁 action 代碼重複",
            lambda d: d["pages"][0]["actions"].append(dict(d["pages"][0]["actions"][0])),
            "$.pages[0].actions[1].code",
            "ref.duplicate_code",
        ),
        (
            "list 頁 action 路徑帶參數",
            lambda d: (
                d["services"][0]["endpoints"].append(
                    {"code": "one", "method": "GET", "path": "/items/{id}"}
                ),
                d["pages"][0]["actions"][0].update({"path": "/items/{id}"}),
            ),
            "$.pages[0].actions[0].path",
            "ref.invalid_service_path",
        ),
        (
            "detail 頁 action 帶 {id} 以外的參數",
            lambda d: (
                d["services"][0]["endpoints"].append(
                    {"code": "one", "method": "POST", "path": "/items/{item_id}"}
                ),
                d["pages"][2]["actions"][0].update({"path": "/items/{item_id}"}),
            ),
            "$.pages[2].actions[0].path",
            "ref.invalid_service_path",
        ),
        (
            "服務同時有 endpoints 與 pages",
            lambda d: (
                d["services"][0].pop("kind"),
                d["services"][0].__setitem__(
                    "pages", [{"code": "main", "title": "頁", "path": "/"}]
                ),
            ),
            "$.services[0]",
            "ref.invalid_service_kind",
        ),
        (
            "kind 是 api 卻有 pages",
            lambda d: d["services"][0].__setitem__(
                "pages", [{"code": "main", "title": "頁", "path": "/"}]
            ),
            "$.services[0].pages",
            "ref.invalid_service_kind",
        ),
        (
            "kind 是 page 卻有 endpoints",
            lambda d: d["services"][1].__setitem__(
                "endpoints", [{"code": "x", "method": "GET", "path": "/x"}]
            ),
            "$.services[1].endpoints",
            "ref.invalid_service_kind",
        ),
        (
            "服務頁面路徑帶參數",
            lambda d: d["services"][1]["pages"][0].__setitem__("path", "/items/{id}"),
            "$.services[1].pages[0].path",
            "ref.invalid_service_path",
        ),
    ],
    ids=lambda v: v if isinstance(v, str) and not v.startswith(("$", "ref.")) else None,
)
def test_service_reference_violations(title: str, mutate: Mutation, path: str, code: str) -> None:
    dsl = _with_services(mvp_example())
    mutate(dsl)

    result = validate(dsl)

    assert (path, code) in [(i.path, i.code) for i in result.issues]


@pytest.mark.parametrize(
    "bad_path",
    [
        "export",
        "/a/../b",
        "/..",
        "//a",
        "/a//b",
        "/a?x=1",
        "/a#frag",
        "/a b",
        "/a/",
        "/{Id}",
        "/{1a}",
        "/a\n",
        "/\n",
    ],
)
def test_malformed_service_path_is_a_schema_error(bad_path: str) -> None:
    dsl = _with_services(mvp_example())
    dsl["pages"][4]["path"] = bad_path
    dsl["services"][0]["endpoints"][0]["path"] = bad_path
    dsl["pages"][0]["actions"][0]["path"] = bad_path

    result = validate(dsl)

    codes = {(i.path, i.code) for i in result.issues}
    assert ("$.pages[4].path", "schema.pattern") in codes
    assert ("$.services[0].endpoints[0].path", "schema.pattern") in codes
    assert ("$.pages[0].actions[0].path", "schema.pattern") in codes
    assert all(i.code.startswith("schema.") for i in result.issues)


def test_unknown_service_kind_is_a_schema_error() -> None:
    dsl = _with_services(mvp_example())
    dsl["services"][0]["kind"] = "worker"

    assert [(i.path, i.code) for i in validate(dsl).issues] == [
        ("$.services[0].kind", "schema.enum")
    ]


# ---- load_dsl 與 Schema ----


def test_load_dsl_raises_with_all_issues() -> None:
    dsl = mvp_example()
    dsl["permissions"][0]["role"] = "boss"
    dsl["approvals"][0]["transitions"][1]["to"] = "done"

    with pytest.raises(DslValidationError) as caught:
        load_dsl(dsl)

    paths = [issue.path for issue in caught.value.issues]
    assert "$.permissions[0].role" in paths
    assert "$.approvals[0].transitions[1].to" in paths
    assert "$.permissions[0].role" in str(caught.value)


def test_json_schema_is_a_valid_draft_2020_12_schema() -> None:
    assert SUPPORTED_DSL_VERSIONS == ("1.0",)
    assert LATEST_DSL_VERSION == "1.0"
    schema = json_schema("1.0")

    Draft202012Validator.check_schema(schema)
    assert schema["properties"]["dsl_version"] == {"const": "1.0"}
    schema["title"] = "改掉"
    assert json_schema()["title"] == "Application DSL 1.0"
    with pytest.raises(KeyError):
        json_schema("0.9")


def test_validate_sections_checks_structure_only() -> None:
    """只驗幾個段落的結構：不要求其他段落存在，也不做跨段落引用檢查。"""
    from jb_one_dsl import validate_sections

    example = mvp_example()
    sections = {"app": example["app"], "roles": example["roles"], "menu": example["menu"]}
    assert validate_sections(sections) == ()  # menu 引用的頁面不在這裡，也不報錯
    bad = {**sections, "roles": [{"code": "Bad Code", "name": "x"}]}
    issues = validate_sections(bad)
    assert issues and issues[0].path.startswith("$.roles[0]")
    with pytest.raises(KeyError):
        validate_sections({"nope": []})


# ---- pattern 的 ReDoS 防護 ----


def _set_title_pattern(pattern: str) -> Mutation:
    def mutate(d: Dsl) -> None:
        d["entities"][0]["fields"][0]["pattern"] = pattern

    return mutate


@pytest.mark.parametrize(
    "pattern",
    [
        "(a+)+",
        "(a*)*",
        "(a|aa)+",
        "^(\\d{4})+$",
        "((ab)*c)*",
        "(?:x+y?)+z",
        "(?=(a+)+)b",
        "x" * 201,
        "(",
    ],
)
def test_dangerous_or_invalid_pattern_is_rejected(pattern: str) -> None:
    assert ("$.entities[0].fields[0].pattern", "ref.invalid_value") in _issues(
        _set_title_pattern(pattern)
    )


@pytest.mark.parametrize(
    "pattern",
    [
        "^WR-[0-9]{4}$",
        "^[A-Z]+$",
        "(a|b)+",
        "^(foo|bar)$",
        "(?:ab)+",
        "^[a-z0-9._%+-]+@[a-z0-9.-]+\\.[a-z]{2,}$",
        "x" * 200,
    ],
)
def test_safe_pattern_passes(pattern: str) -> None:
    dsl = mvp_example()
    _set_title_pattern(pattern)(dsl)
    result = validate(dsl)
    assert result.ok, result.issues


def test_dangerous_pattern_message_explains_how_to_fix() -> None:
    dsl = mvp_example()
    _set_title_pattern("(a+)+")(dsl)
    [issue] = [i for i in validate(dsl).issues if i.path.endswith(".pattern")]
    assert "巢狀量詞" in issue.message
