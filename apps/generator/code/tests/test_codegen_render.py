"""render_service／render_repo：檔案集合、決定性、Dockerfile 非 root、不合格合約的錯誤。"""

from __future__ import annotations

import re
from importlib import resources
from typing import Any

import pytest

from jb_one_codegen import CodegenError, render_repo, render_service

API_CONTRACT: dict[str, Any] = {
    "title": "報表 API",
    "purpose": "提供報表資料",
    "required_secrets": ["ERP_API_KEY"],
    "endpoints": [
        {"method": "GET", "path": "/items", "summary": "列出項目"},
        {"method": "GET", "path": "/items/{item_id}", "summary": "取得項目"},
        {"method": "POST", "path": "/items/{item_id}/approve", "summary": "核可"},
    ],
}
PAGE_CONTRACT: dict[str, Any] = {
    "title": "報表頁",
    "routes": [
        {"path": "/", "title": "報表首頁"},
        {"path": "/reports/monthly", "title": "月報"},
    ],
    "api_service": "report_api",
}

API_FILES = {
    "pyproject.toml",
    ".dockerignore",
    ".gitignore",
    "Dockerfile",
    "README.md",
    "alembic.ini",
    "migrations/env.py",
    "migrations/script.py.mako",
    "migrations/versions/.gitkeep",
    "service/__init__.py",
    "service/auth.py",
    "service/db.py",
    "service/main.py",
    "service/settings.py",
    "service/signature.py",
    "service/routes/__init__.py",
    "service/routes/contract.py",
    "service/routes/health.py",
    "service/routes/identity.py",
    "tests/test_health.py",
    "tests/test_openapi.py",
    "tests/test_signature.py",
}
PAGE_FILES = {
    "package.json",
    "tsconfig.json",
    "eslint.config.mjs",
    "next.config.ts",
    "next-env.d.ts",
    "vitest.config.ts",
    "proxy.ts",
    ".dockerignore",
    ".gitignore",
    "Dockerfile",
    "README.md",
    "lib/signature.ts",
    "lib/config.ts",
    "lib/identity.ts",
    "lib/api-client.ts",
    "app/layout.tsx",
    "app/page.tsx",
    "app/healthz/route.ts",
    "app/reports/monthly/page.tsx",
    "test/signature.test.ts",
    "test/proxy.test.ts",
    "test/api-client.test.ts",
    "test/health.test.ts",
}


def _api() -> dict[str, str]:
    return render_service("api", "report_api", API_CONTRACT)


def _page() -> dict[str, str]:
    return render_service("page", "report_page", PAGE_CONTRACT)


def _last_stage_user(dockerfile: str) -> str | None:
    last_from = dockerfile.rindex("\nFROM ")
    users = re.findall(r"^USER\s+(\S+)", dockerfile[last_from:], flags=re.MULTILINE)
    return users[-1] if users else None


def test_api_renders_the_expected_file_set_under_the_service_directory() -> None:
    files = _api()

    assert set(files) == {f"report_api/{path}" for path in API_FILES}


def test_page_renders_the_expected_file_set_under_the_service_directory() -> None:
    files = _page()

    assert set(files) == {f"report_page/{path}" for path in PAGE_FILES}


@pytest.mark.parametrize("files", [_api(), _page()], ids=["api", "page"])
def test_no_unresolved_placeholder_remains(files: dict[str, str]) -> None:
    for path, content in files.items():
        assert "{{" not in content, path


def test_rendering_twice_gives_identical_output() -> None:
    assert _api() == _api()
    assert _page() == _page()
    assert render_repo(
        [("api", "report_api", API_CONTRACT), ("page", "report_page", PAGE_CONTRACT)]
    ) == render_repo([("page", "report_page", PAGE_CONTRACT), ("api", "report_api", API_CONTRACT)])


@pytest.mark.parametrize("files", [_api(), _page()], ids=["api", "page"])
def test_dockerfile_final_stage_runs_as_a_non_root_user(files: dict[str, str]) -> None:
    dockerfile = next(content for path, content in files.items() if path.endswith("/Dockerfile"))

    user = _last_stage_user(dockerfile)

    assert user is not None
    assert user.split(":")[0] not in {"root", "0"}


def test_dockerfiles_expose_the_declared_port() -> None:
    api = render_service("api", "report_api", {**API_CONTRACT, "port": 8123})
    page = render_service("page", "report_page", {**PAGE_CONTRACT, "port": 3123})

    assert "EXPOSE 8123" in api["report_api/Dockerfile"]
    assert '"--port", "8123"' in api["report_api/Dockerfile"]
    assert "EXPOSE 3123" in page["report_page/Dockerfile"]
    assert "PORT=3123" in page["report_page/Dockerfile"]


def test_default_ports_are_8000_for_api_and_3000_for_page() -> None:
    assert "EXPOSE 8000" in _api()["report_api/Dockerfile"]
    assert "EXPOSE 3000" in _page()["report_page/Dockerfile"]


def test_signature_module_is_a_verbatim_copy_of_the_platform_module() -> None:
    platform_source = resources.files("jb_one_codegen").joinpath("signing.py").read_text("utf-8")

    assert _api()["report_api/service/signature.py"] == platform_source


def test_api_contract_becomes_route_stubs_and_secret_settings() -> None:
    files = _api()
    routes = files["report_api/service/routes/contract.py"]

    assert '    "/items/{item_id}/approve",' in routes
    assert "async def get_items_item_id(\n    item_id: str,\n) -> JSONResponse:" in routes
    assert "async def get_items() -> JSONResponse:" in routes
    assert "TODO（Agent）：依服務合約實作" in routes
    assert "erp_api_key: SecretStr | None = None" in files["report_api/service/settings.py"]
    assert "ALEMBIC" not in files["report_api/migrations/env.py"]
    assert "alembic_version_{SERVICE_NAME}" in files["report_api/migrations/env.py"]


def test_page_contract_becomes_routes_and_api_binding() -> None:
    files = _page()

    assert (
        'API_SERVICE_NAME: string | null = "report_api";' in files["report_page/lib/api-client.ts"]
    )
    assert '"月報"' in files["report_page/app/reports/monthly/page.tsx"]
    assert '"報表首頁"' in files["report_page/app/page.tsx"]


def test_page_without_api_service_binds_null() -> None:
    files = render_service("page", "plain_page", {"routes": []})

    assert "API_SERVICE_NAME: string | null = null;" in files["plain_page/lib/api-client.ts"]


def test_titles_with_quotes_and_newlines_stay_inside_string_literals() -> None:
    nasty = 'a"b\nc\\d</script>'
    page = render_service(
        "page", "nasty_page", {"title": nasty, "routes": [{"path": "/x", "title": nasty}]}
    )
    api = render_service(
        "api", "nasty_api", {"endpoints": [{"method": "GET", "path": "/x", "summary": nasty}]}
    )

    assert "\n" not in page["nasty_page/app/page.tsx"].split("const title = ")[1].split(";")[0]
    assert '\\"' in page["nasty_page/app/x/page.tsx"]
    assert 'summary="a\\"b\\nc\\\\d</script>",' in api["nasty_api/service/routes/contract.py"]


def test_render_repo_includes_a_valid_manifest() -> None:
    files = render_repo(
        [("api", "report_api", API_CONTRACT), ("page", "report_page", PAGE_CONTRACT)]
    )

    assert "jb-one.manifest.json" in files
    assert files["jb-one.manifest.json"].endswith("}\n")
    assert {path.split("/")[0] for path in files} == {
        "jb-one.manifest.json",
        "report_api",
        "report_page",
    }


@pytest.mark.parametrize(
    ("kind", "name", "contract"),
    [
        ("worker", "report_api", {}),
        ("api", "Report", {}),
        ("api", "a", {}),
        ("api", "1abc", {}),
        ("api", "x" * 33, {}),
        ("api", "report_api", {"routes": [{"path": "/", "title": "x"}]}),
        ("api", "report_api", {"api_service": "other_api"}),
        ("page", "report_page", {"endpoints": [{"method": "GET", "path": "/x", "summary": "x"}]}),
        (
            "api",
            "report_api",
            {"endpoints": [{"method": "GET", "path": "/healthz", "summary": "x"}]},
        ),
        (
            "api",
            "report_api",
            {"endpoints": [{"method": "GET", "path": "/whoami", "summary": "x"}]},
        ),
        (
            "api",
            "report_api",
            {"endpoints": [{"method": "GET", "path": "/openapi.json", "summary": "x"}]},
        ),
        ("page", "report_page", {"routes": [{"path": "/healthz", "title": "x"}]}),
        ("page", "report_page", {"routes": [{"path": "/_private", "title": "x"}]}),
        ("page", "report_page", {"routes": [{"path": "/a/{id}", "title": "x"}]}),
        (
            "page",
            "report_page",
            {"routes": [{"path": "/a", "title": "x"}, {"path": "/a", "title": "y"}]},
        ),
        (
            "api",
            "report_api",
            {"endpoints": [{"method": "GET", "path": "/a/../b", "summary": "x"}]},
        ),
        ("api", "report_api", {"endpoints": [{"method": "GET", "path": "a", "summary": "x"}]}),
        ("api", "report_api", {"endpoints": [{"method": "GET", "path": "/a//b", "summary": "x"}]}),
        ("api", "report_api", {"endpoints": [{"method": "GET", "path": "/a?x=1", "summary": "x"}]}),
        ("api", "report_api", {"endpoints": [{"method": "GET", "path": "/a\n", "summary": "x"}]}),
        (
            "api",
            "report_api",
            {"endpoints": [{"method": "GET", "path": "/healthz\n", "summary": "x"}]},
        ),
        ("api", "report_api\n", {}),
        ("api", "report_api", {"required_secrets": ["FOO\n"]}),
        (
            "api",
            "report_api",
            {"endpoints": [{"method": "GET", "path": "/" + "a" * 200, "summary": "x"}]},
        ),
        (
            "api",
            "report_api",
            {
                "endpoints": [
                    {"method": "GET", "path": "/a", "summary": "x"},
                    {"method": "GET", "path": "/a", "summary": "y"},
                ]
            },
        ),
        (
            "api",
            "report_api",
            {
                "endpoints": [
                    {"method": "GET", "path": "/a/{x}", "summary": "x"},
                    {"method": "GET", "path": "/a/{y}", "summary": "y"},
                ]
            },
        ),
        (
            "api",
            "report_api",
            {"endpoints": [{"method": "GET", "path": "/a/{class}", "summary": "x"}]},
        ),
        (
            "api",
            "report_api",
            {"endpoints": [{"method": "GET", "path": "/a/{identity}", "summary": "x"}]},
        ),
        (
            "api",
            "report_api",
            {"endpoints": [{"method": "GET", "path": "/a/{x}/{x}", "summary": "x"}]},
        ),
        ("api", "report_api", {"endpoints": [{"method": "TRACE", "path": "/a", "summary": "x"}]}),
        ("api", "report_api", {"endpoints": [{"method": "GET", "path": "/a", "summary": ""}]}),
        ("api", "report_api", {"required_secrets": ["JB_ONE_SIGNING_KEY"]}),
        ("api", "report_api", {"required_secrets": ["JB_ONE_ANYTHING"]}),
        ("api", "report_api", {"required_secrets": ["DATABASE_URL"]}),
        ("api", "report_api", {"required_secrets": ["PORT"]}),
        ("api", "report_api", {"required_secrets": ["lower_case"]}),
        ("api", "report_api", {"required_secrets": ["ERP_KEY", "ERP_KEY"]}),
        ("api", "report_api", {"required_secrets": ["IF"]}),
        ("api", "report_api", {"required_secrets": ["MODEL_CONFIG"]}),
        ("api", "report_api", {"port": 80}),
        ("api", "report_api", {"port": 70000}),
        ("api", "report_api", {"unknown": 1}),
    ],
)
def test_invalid_input_raises_codegen_error(kind: str, name: str, contract: dict[str, Any]) -> None:
    with pytest.raises(CodegenError):
        render_service(kind, name, contract)


def test_render_repo_rejects_dangling_or_non_api_api_service() -> None:
    with pytest.raises(CodegenError, match="api_service"):
        render_repo([("page", "report_page", PAGE_CONTRACT)])
    with pytest.raises(CodegenError, match="api_service"):
        render_repo(
            [
                ("page", "report_page", PAGE_CONTRACT),
                ("page", "report_api", {"routes": []}),
            ]
        )


def test_render_repo_rejects_duplicate_names() -> None:
    with pytest.raises(CodegenError, match="重複"):
        render_repo([("api", "report_api", {}), ("api", "report_api", {})])
