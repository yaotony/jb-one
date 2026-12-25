"""manifest：render_repo 產出的檔案通過驗證，各種錯誤回對應的代碼與路徑。"""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from jb_one_codegen import (
    MANIFEST_FILENAME,
    build_manifest,
    manifest_entry,
    manifest_json_schema,
    render_repo,
    validate_manifest,
)

GOOD: dict[str, Any] = {
    "manifest_version": "1.0",
    "services": [
        {
            "name": "report_api",
            "kind": "api",
            "port": 8000,
            "health_path": "/healthz",
            "required_secrets": ["ERP_API_KEY"],
        },
        {
            "name": "report_page",
            "kind": "page",
            "port": 3000,
            "health_path": "/healthz",
            "required_secrets": [],
            "api_service": "report_api",
        },
    ],
}


def _issues(mutate: Any) -> list[tuple[str, str]]:
    data = copy.deepcopy(GOOD)
    mutate(data)
    issues = validate_manifest(data)
    assert issues
    return [(i.path, i.code) for i in issues]


def test_rendered_manifest_passes_validation() -> None:
    files = render_repo(
        [
            ("page", "report_page", {"routes": [], "api_service": "report_api"}),
            ("api", "report_api", {"required_secrets": ["ERP_API_KEY"]}),
        ]
    )

    manifest = json.loads(files[MANIFEST_FILENAME])

    assert validate_manifest(manifest) == []
    assert manifest == GOOD
    assert [s["name"] for s in manifest["services"]] == ["report_api", "report_page"]


def test_the_schema_itself_is_valid_draft_2020_12() -> None:
    Draft202012Validator.check_schema(manifest_json_schema())


def test_json_schema_is_returned_as_a_copy() -> None:
    manifest_json_schema()["title"] = "changed"

    assert manifest_json_schema()["title"] != "changed"


def test_empty_service_list_is_valid() -> None:
    assert validate_manifest({"manifest_version": "1.0", "services": []}) == []


def test_build_manifest_sorts_by_name() -> None:
    manifest = build_manifest(
        [manifest_entry("api", "b_api", {}), manifest_entry("api", "a_api", {})]
    )

    assert [s["name"] for s in manifest["services"]] == ["a_api", "b_api"]


def test_non_object_is_a_schema_error() -> None:
    assert [(i.path, i.code) for i in validate_manifest([])] == [("$", "manifest.schema")]


@pytest.mark.parametrize(
    ("mutate", "path"),
    [
        (lambda d: d.pop("services"), "$"),
        (lambda d: d.__setitem__("manifest_version", "2.0"), "$.manifest_version"),
        (lambda d: d["services"][0].pop("port"), "$.services[0]"),
        (lambda d: d["services"][0].pop("health_path"), "$.services[0]"),
        (lambda d: d["services"][0].__setitem__("port", 80), "$.services[0].port"),
        (lambda d: d["services"][0].__setitem__("port", 70000), "$.services[0].port"),
        (lambda d: d["services"][0].__setitem__("name", "Bad-Name"), "$.services[0].name"),
        (lambda d: d["services"][0].__setitem__("name", "report_api\n"), "$.services[0].name"),
        (
            lambda d: d["services"][0].__setitem__("health_path", "/healthz\n"),
            "$.services[0].health_path",
        ),
        (lambda d: d["services"][0].__setitem__("kind", "worker"), "$.services[0].kind"),
        (lambda d: d["services"][0].__setitem__("extra", 1), "$.services[0]"),
        (
            lambda d: d["services"][0].__setitem__("required_secrets", ["bad"]),
            "$.services[0].required_secrets[0]",
        ),
        (
            lambda d: d["services"][0].__setitem__("required_secrets", ["FOO\n"]),
            "$.services[0].required_secrets[0]",
        ),
    ],
)
def test_schema_violations_are_reported_at_the_right_path(mutate: Any, path: str) -> None:
    issues = _issues(mutate)

    assert (path, "manifest.schema") in issues


def test_duplicate_name() -> None:
    def mutate(d: dict[str, Any]) -> None:
        d["services"][1]["name"] = "report_api"
        del d["services"][1]["api_service"]

    assert ("$.services[1].name", "manifest.duplicate_name") in _issues(mutate)


def test_api_service_must_exist() -> None:
    assert ("$.services[1].api_service", "manifest.unknown_api_service") in _issues(
        lambda d: d["services"][1].__setitem__("api_service", "ghost_api")
    )


def test_api_service_must_point_to_an_api() -> None:
    def mutate(d: dict[str, Any]) -> None:
        d["services"].append({**d["services"][1], "name": "other_page"})
        d["services"][1]["api_service"] = "other_page"

    assert ("$.services[1].api_service", "manifest.unknown_api_service") in _issues(mutate)


def test_api_service_is_not_allowed_on_an_api() -> None:
    assert ("$.services[0].api_service", "manifest.api_service_not_allowed") in _issues(
        lambda d: d["services"][0].__setitem__("api_service", "report_api")
    )


def test_reserved_secret_names() -> None:
    for secret in ("JB_ONE_SIGNING_KEY", "JB_ONE_X", "DATABASE_URL", "PORT"):
        assert ("$.services[0].required_secrets[0]", "manifest.reserved_secret") in _issues(
            lambda d, s=secret: d["services"][0].__setitem__("required_secrets", [s])
        )
