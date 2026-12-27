"""check_service_references()：DSL 引用的服務必須存在於 manifest（P4-b）。"""

from __future__ import annotations

from typing import Any

from jb_one_dsl import check_service_references, mvp_example

Dsl = dict[str, Any]


def _dsl() -> Dsl:
    dsl = mvp_example()
    dsl["services"] = [
        {
            "code": "report_api",
            "name": "報表 API",
            "endpoints": [{"code": "export", "method": "GET", "path": "/export"}],
        },
        {
            "code": "report_page",
            "name": "報表頁",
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
    dsl["menu"].append({"name": "報表", "service_page": {"service": "report_page", "page": "main"}})
    return dsl


def _manifest() -> Dsl:
    return {
        "manifest_version": "1.0",
        "services": [
            {"name": "report_api", "kind": "api"},
            {"name": "report_page", "kind": "page"},
        ],
    }


def _issues(dsl: Dsl, manifest: Dsl) -> list[tuple[str, str]]:
    result = check_service_references(dsl, manifest)
    assert not result.ok
    assert result.dsl is None
    return [(i.path, i.code) for i in result.issues]


def test_references_that_exist_in_manifest_pass() -> None:
    result = check_service_references(_dsl(), _manifest())

    assert result.ok, [str(i) for i in result.issues]
    assert result.dsl is not None


def test_dsl_without_services_passes_with_any_manifest() -> None:
    assert check_service_references(mvp_example(), _manifest()).ok
    assert check_service_references(mvp_example(), {"services": []}).ok


def test_service_missing_from_manifest_is_reported_with_available_names() -> None:
    manifest = _manifest()
    manifest["services"].pop()

    result = check_service_references(_dsl(), manifest)

    assert [(i.path, i.code) for i in result.issues] == [
        ("$.services[1].code", "ref.service_not_in_manifest")
    ]
    assert "report_api" in result.issues[0].message


def test_malformed_service_reference_fails_before_manifest_is_consulted() -> None:
    dsl = _dsl()
    dsl["pages"][7]["path"] = "no-leading-slash"

    assert _issues(dsl, _manifest()) == [("$.pages[7].path", "schema.pattern")]


def test_unknown_service_in_dsl_fails_even_when_manifest_is_fine() -> None:
    dsl = _dsl()
    dsl["pages"][7]["service"] = "ghost"

    assert ("$.pages[7].service", "ref.unknown_service") in _issues(dsl, _manifest())


def test_declared_kind_must_match_manifest() -> None:
    dsl = _dsl()
    dsl["services"][0]["kind"] = "api"
    manifest = _manifest()
    manifest["services"][0]["kind"] = "page"

    assert ("$.services[0].kind", "ref.service_kind_mismatch") in _issues(dsl, manifest)


def test_inferred_kind_must_match_manifest() -> None:
    manifest = _manifest()
    manifest["services"][0]["kind"] = "page"
    manifest["services"][1]["kind"] = "api"

    issues = _issues(_dsl(), manifest)

    assert ("$.services[0].endpoints", "ref.service_kind_mismatch") in issues
    assert ("$.services[1].pages", "ref.service_kind_mismatch") in issues


def test_references_are_rechecked_against_manifest_kind() -> None:
    dsl = _dsl()
    for service in dsl["services"]:  # 沒寫 kind、也沒有 endpoints／pages 可推
        service["endpoints"] = []
        service["pages"] = [{"code": "main", "title": "報表", "path": "/"}]
    dsl["services"][0]["pages"] = []
    dsl["services"][0]["endpoints"] = [{"code": "export", "method": "GET", "path": "/export"}]
    manifest = _manifest()
    manifest["services"][0]["kind"] = "page"
    manifest["services"][1]["kind"] = "api"

    issues = _issues(dsl, manifest)

    assert ("$.pages[7].service", "ref.service_kind_mismatch") in issues
    assert ("$.pages[0].actions[0].service", "ref.service_kind_mismatch") in issues
    assert ("$.menu[3].service_page.service", "ref.service_kind_mismatch") in issues


def test_invalid_manifest_is_reported() -> None:
    for manifest in (
        {},
        {"services": "x"},
        {"services": [{"name": "a"}]},
        {"services": [{"name": 1, "kind": "api"}]},
        {"services": ["a"]},
    ):
        assert _issues(_dsl(), manifest) == [("$", "manifest.invalid")]
