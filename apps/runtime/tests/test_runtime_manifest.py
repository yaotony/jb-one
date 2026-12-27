"""manifest 產生（#82）：選單與頁面過濾、權限彙總、簽核轉換、系統欄位。純函式，不需要資料庫。"""

from __future__ import annotations

import copy
import uuid
from typing import Any

from jb_one_dsl import load_dsl, mvp_example
from jb_one_runtime.identity import DepartmentRef, RoleRef
from jb_one_runtime.manifest import build_manifest

USER_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
DEPARTMENT = DepartmentRef(uuid.UUID("33333333-3333-3333-3333-333333333333"), "資訊部")
VERSION_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")

APPLICANT = RoleRef("applicant", "申請人")
IT_STAFF = RoleRef("it_staff", "資訊部人員")
MANAGER = RoleRef("manager", "主管")


def manifest_for(dsl_json: dict[str, Any], *roles: RoleRef) -> dict[str, Any]:
    return build_manifest(
        code="it_request",
        name="IT 工作需求管理系統",
        environment="test",
        version_id=VERSION_ID,
        version=3,
        dsl_version="1.0",
        dsl=load_dsl(dsl_json),
        user_id=USER_ID,
        user_name="wang",
        department=DEPARTMENT,
        roles=list(roles),
    )


def entity_of(manifest: dict[str, Any], code: str = "work_request") -> dict[str, Any]:
    entity: dict[str, Any] = next(e for e in manifest["entities"] if e["code"] == code)
    return entity


def page_codes(manifest: dict[str, Any]) -> list[str]:
    return [page["code"] for page in manifest["pages"]]


def test_header_and_user() -> None:
    manifest = manifest_for(mvp_example(), APPLICANT)

    assert manifest["app"] == {
        "code": "it_request",
        "name": "IT 工作需求管理系統",
        "description": mvp_example()["app"]["description"],
    }
    assert manifest["environment"] == "test"
    assert manifest["version"] == {"id": str(VERSION_ID), "version": 3, "dsl_version": "1.0"}
    assert manifest["user"] == {
        "id": str(USER_ID),
        "name": "wang",
        "department": {"id": str(DEPARTMENT.id), "name": "資訊部"},
        "roles": [{"code": "applicant", "name": "申請人"}],
    }


def test_user_without_department_has_null_department() -> None:
    manifest = build_manifest(
        code="it_request",
        name="IT 工作需求管理系統",
        environment="test",
        version_id=VERSION_ID,
        version=3,
        dsl_version="1.0",
        dsl=load_dsl(mvp_example()),
        user_id=USER_ID,
        user_name="wang",
        department=None,
        roles=[APPLICANT],
    )

    assert manifest["user"]["name"] == "wang" and manifest["user"]["department"] is None


def test_menu_and_pages_are_filtered_by_roles() -> None:
    applicant = manifest_for(mvp_example(), APPLICANT)
    assert page_codes(applicant) == ["request_list", "request_form", "request_detail"]
    assert applicant["menu"] == [
        {
            "type": "group",
            "name": "需求管理",
            "children": [
                {"type": "page", "name": "需求單", "page": "request_list"},
                {"type": "page", "name": "提出需求", "page": "request_form"},
            ],
        }
    ]
    assert applicant["dashboards"] == []
    assert applicant["reports"] == []  # 報表只給 manager、it_staff

    manager = manifest_for(mvp_example(), MANAGER)
    assert page_codes(manager) == [
        "request_list",
        "request_detail",
        "overview_dashboard",
        "department_report",
        "trend_report",
        "closed_report",
    ]
    assert manager["menu"] == [
        {
            "type": "group",
            "name": "需求管理",
            "children": [{"type": "page", "name": "需求單", "page": "request_list"}],
        },
        {"type": "page", "name": "需求總覽", "page": "overview_dashboard"},
        {
            "type": "group",
            "name": "報表",
            "children": [
                {"type": "page", "name": "各部門需求統計", "page": "department_report"},
                {"type": "page", "name": "每月需求趨勢", "page": "trend_report"},
                {"type": "page", "name": "結案明細", "page": "closed_report"},
            ],
        },
    ]
    assert [d["code"] for d in manager["dashboards"]] == ["overview"]
    assert [r["code"] for r in manager["reports"]] == [
        "requests_by_department",
        "monthly_trend",
        "closed_requests",
    ]


def test_pages_are_dsl_objects_as_written() -> None:
    manifest = manifest_for(mvp_example(), APPLICANT)

    expected = next(p for p in mvp_example()["pages"] if p["code"] == "request_form")
    assert next(p for p in manifest["pages"] if p["code"] == "request_form") == expected


def test_group_without_visible_children_is_hidden() -> None:
    dsl = mvp_example()
    for child in dsl["menu"][0]["children"]:
        child["roles"] = ["it_staff"]

    manifest = manifest_for(dsl, APPLICANT)

    assert manifest["menu"] == []  # 群組沒有看得到的子項，整組隱藏
    assert manifest_for(dsl, IT_STAFF)["menu"][0]["children"] != []


def test_group_with_its_own_roles_is_hidden_for_other_roles() -> None:
    dsl = mvp_example()
    dsl["menu"][0]["roles"] = ["it_staff"]

    assert [i["name"] for i in manifest_for(dsl, APPLICANT)["menu"]] == []
    assert [i["name"] for i in manifest_for(dsl, IT_STAFF)["menu"]] == [
        "需求管理",
        "需求總覽",
        "報表",
    ]


def test_menu_item_pointing_to_hidden_page_is_hidden() -> None:
    dsl = mvp_example()
    # 選單項目本身不限角色，但指到的表單頁只給 applicant
    dsl["menu"].append({"name": "快速提單", "page": "request_form"})

    assert "快速提單" not in [i["name"] for i in manifest_for(dsl, MANAGER)["menu"]]
    assert "快速提單" in [i["name"] for i in manifest_for(dsl, APPLICANT)["menu"]]


def test_service_page_menu_item_only_checks_its_own_roles() -> None:
    dsl = mvp_example()
    dsl["services"] = [
        {
            "code": "report",
            "name": "報表服務",
            "kind": "page",
            "pages": [{"code": "monthly", "title": "月報", "path": "/monthly"}],
        }
    ]
    dsl["menu"].append(
        {
            "name": "月報",
            "service_page": {"service": "report", "page": "monthly"},
            "roles": ["manager"],
        }
    )

    shown = manifest_for(dsl, MANAGER)["menu"][-1]
    assert shown == {"type": "service_page", "name": "月報", "service": "report", "page": "monthly"}
    assert "月報" not in [i["name"] for i in manifest_for(dsl, APPLICANT)["menu"]]


def test_actions_are_union_of_roles_and_scope_is_the_widest() -> None:
    applicant = entity_of(manifest_for(mvp_example(), APPLICANT))
    assert (applicant["actions"], applicant["scope"]) == (["create", "read", "update"], "own")

    both = entity_of(manifest_for(mvp_example(), APPLICANT, MANAGER))
    assert (both["actions"], both["scope"]) == (["create", "read", "update"], "department")

    everyone = entity_of(manifest_for(mvp_example(), MANAGER, IT_STAFF, APPLICANT))
    assert (everyone["actions"], everyone["scope"]) == (["create", "read", "update"], "all")


def test_scope_order_department_tree_beats_department() -> None:
    dsl = mvp_example()
    manager = next(p for p in dsl["permissions"] if p["role"] == "manager")
    manager.update(actions=["read", "delete"], scope="department_tree")

    entity = entity_of(manifest_for(dsl, MANAGER, APPLICANT))

    assert entity["actions"] == ["create", "read", "update", "delete"]
    assert entity["scope"] == "department_tree"


def test_role_without_permissions_gets_no_actions_and_no_scope() -> None:
    dsl = mvp_example()
    dsl["roles"].append({"code": "guest", "name": "訪客"})

    manifest = manifest_for(dsl, RoleRef("guest", "訪客"))

    entity = entity_of(manifest)
    assert entity["actions"] == [] and entity["scope"] is None
    assert entity["transitions"] == []
    assert [e["code"] for e in manifest["entities"]] == ["work_request"]  # 實體一律列出


def test_transitions_are_limited_to_the_users_roles() -> None:
    dsl = mvp_example()
    all_transitions = {t["code"]: t for t in dsl["approvals"][0]["transitions"]}

    applicant = {t["code"] for t in entity_of(manifest_for(dsl, APPLICANT))["transitions"]}
    it_staff = {t["code"] for t in entity_of(manifest_for(dsl, IT_STAFF))["transitions"]}

    assert applicant == {c for c, t in all_transitions.items() if "applicant" in t["roles"]}
    assert it_staff == {c for c, t in all_transitions.items() if "it_staff" in t["roles"]}
    assert "submit" in applicant and "submit" not in it_staff
    submit = next(
        t for t in entity_of(manifest_for(dsl, APPLICANT))["transitions"] if t["code"] == "submit"
    )
    assert submit == {
        "code": "submit",
        "name": "送出",
        "from": ["draft", "returned"],
        "to": "pending_assignment",
    }


def test_states_fields_and_entity_metadata_are_dsl_as_written() -> None:
    dsl = mvp_example()
    entity = entity_of(manifest_for(dsl, APPLICANT))

    assert entity["states"] == dsl["approvals"][0]["states"]
    assert entity["initial_state"] == dsl["approvals"][0]["initial_state"] == "draft"
    assert entity["fields"] == dsl["entities"][0]["fields"]
    assert (entity["name"], entity["title_field"], entity["soft_delete"]) == (
        "需求單",
        "title",
        True,
    )


def test_entity_without_approval_has_empty_states_and_transitions() -> None:
    dsl = copy.deepcopy(mvp_example())
    dsl["entities"].append(
        {
            "code": "note",
            "name": "備註",
            "fields": [{"code": "body", "name": "內容", "type": "text"}],
        }
    )
    dsl["permissions"].append(
        {"role": "applicant", "entity": "note", "actions": ["read"], "scope": "all"}
    )

    note = entity_of(manifest_for(dsl, APPLICANT), "note")

    assert note["states"] == [] and note["transitions"] == []
    assert note["initial_state"] is None
    assert note["actions"] == ["read"] and note["scope"] == "all"


def test_system_fields_do_not_include_deleted_at() -> None:
    entity = entity_of(manifest_for(mvp_example(), APPLICANT))

    assert entity["system_fields"] == [
        {"code": "id", "type": "id"},
        {"code": "state", "type": "state"},
        {"code": "created_by", "type": "user"},
        {"code": "created_department_id", "type": "department"},
        {"code": "created_at", "type": "datetime"},
        {"code": "updated_at", "type": "datetime"},
    ]


def test_default_role_has_the_same_effect_as_an_assigned_role() -> None:
    # applicant 是範例 DSL 宣告的預設角色（roles 為空陣列的頁面所有角色都看得到）
    dsl = mvp_example()
    assert next(r for r in dsl["roles"] if r["code"] == "applicant")["default"] is True

    manifest = manifest_for(dsl, APPLICANT)

    assert "request_list" in page_codes(manifest)  # 沒有 roles 限制的頁面
    assert entity_of(manifest)["actions"] != []
