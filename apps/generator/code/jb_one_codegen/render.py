"""把服務合約渲染成檔案集合（`{相對路徑: 內容}`），並組出整個應用 repo。

模板放在 `templates/api`、`templates/page`，檔名都加 `.tmpl`（平台的 ruff／mypy 才不會掃到）。
渲染只做固定佔位字串（`{{name}}`）取代，不用模板引擎；和合約有關的程式碼（路由 stub、
Settings 的 secret 欄位、頁面路由檔）由這裡用 Python 產生。同樣的輸入一定得到同樣的輸出。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from importlib import resources
from importlib.resources.abc import Traversable
from typing import Any

from jb_one_codegen.contract import (
    DEFAULT_PORTS,
    EndpointContract,
    ServiceContract,
    ServiceKind,
    check_kind,
    check_service_name,
    parse_contract,
    path_params,
)
from jb_one_codegen.errors import CodegenError
from jb_one_codegen.manifest import MANIFEST_FILENAME, manifest_entry, render_manifest

_PLACEHOLDER = re.compile(r"\{\{([a-z_]+)\}\}")
_TEMPLATE_SUFFIX = ".tmpl"
_SIGNATURE_TARGET = "service/signature.py"
_CONTRACT_TARGET = "service/routes/contract.py"


def _literal(value: str) -> str:
    """字串字面值（Python 與 TypeScript 都適用的雙引號 JSON 字串，單行）。"""
    return json.dumps(value, ensure_ascii=False)


def _templates(kind: str) -> Traversable:
    return resources.files("jb_one_codegen").joinpath("templates", kind)


def _read(root: Traversable, *parts: str) -> str:
    node = root
    for part in parts:
        node = node.joinpath(part)
    return node.read_text(encoding="utf-8")


def _walk(node: Traversable, prefix: str = "") -> list[tuple[str, Traversable]]:
    found: list[tuple[str, Traversable]] = []
    for child in sorted(node.iterdir(), key=lambda item: item.name):
        if child.name == "__pycache__":
            continue
        relative = f"{prefix}{child.name}"
        if child.is_dir():
            found.extend(_walk(child, f"{relative}/"))
        else:
            found.append((relative, child))
    return found


def _substitute(text: str, values: Mapping[str, str], where: str) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            raise CodegenError(f"模板 {where} 使用了未定義的佔位字串 {{{{{name}}}}}")
        return values[name]

    rendered = _PLACEHOLDER.sub(replace, text)
    if "{{" in rendered:
        raise CodegenError(f"模板 {where} 渲染後仍有未取代的 {{{{")
    return rendered


def _purpose_block(purpose: str) -> str:
    collapsed = " ".join(purpose.split())
    return f"{collapsed}\n\n" if collapsed else ""


def _render_tree(
    kind: str, name: str, values: Mapping[str, str], overrides: Mapping[str, str]
) -> dict[str, str]:
    files: dict[str, str] = {}
    for relative, node in _walk(_templates(kind)):
        if not relative.endswith(_TEMPLATE_SUFFIX):
            raise CodegenError(f"模板 {kind}/{relative} 的檔名必須以 {_TEMPLATE_SUFFIX} 結尾")
        target = relative.removesuffix(_TEMPLATE_SUFFIX)
        files[f"{name}/{target}"] = _substitute(
            node.read_text(encoding="utf-8"), values, f"{kind}/{relative}"
        )
    for target, content in overrides.items():
        files[f"{name}/{target}"] = content
    return files


# ---- api ----


def _function_name(method: str, path: str, taken: set[str]) -> str:
    segments = [
        re.sub(r"[^a-z0-9]+", "_", segment.strip("{}").lower()).strip("_")
        for segment in path.split("/")
        if segment
    ]
    base = f"{method.lower()}_{'_'.join(s for s in segments if s) or 'root'}"
    candidate, counter = base, 2
    while candidate in taken:
        candidate = f"{base}_{counter}"
        counter += 1
    taken.add(candidate)
    return candidate


def _contract_routes(endpoints: Sequence[EndpointContract]) -> str:
    lines = [
        '"""服務合約宣告的端點（由 jb-one-codegen 依合約產生）。',
        "",
        "目前每個端點都回 501；請依服務合約實作，保持路徑與 method 不變。",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "from fastapi import APIRouter",
        "from fastapi.responses import JSONResponse",
        "",
        "router = APIRouter()",
        "",
        "",
        "def _not_implemented() -> JSONResponse:",
        "    return JSONResponse(",
        "        status_code=501,",
        "        content={",
        '            "success": False,',
        '            "error": {"code": "NOT_IMPLEMENTED", "message": "尚未實作"},',
        "        },",
        "    )",
    ]
    taken: set[str] = {"_not_implemented", "router"}
    for endpoint in endpoints:
        func = _function_name(endpoint.method, endpoint.path, taken)
        params = path_params(endpoint.path)
        lines += [
            "",
            "",
            f"@router.{endpoint.method.lower()}(",
            f"    {_literal(endpoint.path)},",
            f"    summary={_literal(endpoint.summary)},",
            "    status_code=501,",
            ")",
        ]
        if params:
            lines.append(f"async def {func}(")
            lines += [f"    {param}: str," for param in params]
            lines.append(") -> JSONResponse:")
        else:
            lines.append(f"async def {func}() -> JSONResponse:")
        lines += ['    """TODO（Agent）：依服務合約實作"""', "    return _not_implemented()"]
    return "\n".join(lines) + "\n"


def _contract_endpoints_literal(endpoints: Sequence[EndpointContract]) -> str:
    if not endpoints:
        return "[]"
    rows = "".join(f"    ({_literal(e.method)}, {_literal(e.path)}),\n" for e in endpoints)
    return f"[\n{rows}]"


def _signing_source() -> str:
    return resources.files("jb_one_codegen").joinpath("signing.py").read_text(encoding="utf-8")


def _render_api(name: str, contract: ServiceContract) -> dict[str, str]:
    port = contract.port if contract.port is not None else DEFAULT_PORTS["api"]
    secret_fields = "".join(
        f"    {secret.lower()}: SecretStr | None = None\n" for secret in contract.required_secrets
    )
    values = {
        "service_name": name,
        "port": str(port),
        "secret_fields": secret_fields,
        "purpose_block": _purpose_block(contract.purpose),
        "contract_endpoints_py": _contract_endpoints_literal(contract.endpoints),
    }
    overrides = {
        _SIGNATURE_TARGET: _signing_source(),
        _CONTRACT_TARGET: _contract_routes(contract.endpoints),
    }
    return _render_tree("api", name, values, overrides)


# ---- page ----


def _render_page(name: str, contract: ServiceContract) -> dict[str, str]:
    port = contract.port if contract.port is not None else DEFAULT_PORTS["page"]
    title = contract.title or name
    home = next((r for r in contract.routes if r.path == "/"), None)
    values = {
        "service_name": name,
        "port": str(port),
        "title_json": _literal(title),
        "home_title_json": _literal(home.title if home is not None else title),
        "api_service_json": _literal(contract.api_service) if contract.api_service else "null",
        "purpose_block": _purpose_block(contract.purpose),
    }
    partial = _read(
        resources.files("jb_one_codegen").joinpath("templates", "_partials"), "route-page.tsx.tmpl"
    )
    overrides: dict[str, str] = {}
    for route in contract.routes:
        if route.path == "/":
            continue
        target = f"app{route.path}/page.tsx"
        overrides[target] = _substitute(
            partial, {"route_title_json": _literal(route.title)}, "_partials/route-page.tsx.tmpl"
        )
    return _render_tree("page", name, values, overrides)


# ---- 公開 API ----


def render_service(
    kind: str, name: str, contract: ServiceContract | Mapping[str, Any]
) -> dict[str, str]:
    """渲染一個服務，回傳 `{repo 根目錄相對的 POSIX 路徑: 內容}`（全部以 `{name}/` 開頭）。"""
    check_service_name(name)
    checked_kind: ServiceKind = check_kind(kind)
    parsed = parse_contract(checked_kind, contract)
    if checked_kind == "api":
        return _render_api(name, parsed)
    return _render_page(name, parsed)


def render_repo(
    services: Sequence[tuple[str, str, ServiceContract | Mapping[str, Any]]],
) -> dict[str, str]:
    """渲染整個應用 repo：每個服務的檔案，加上根目錄的 manifest。

    services 的每一項是 `(kind, name, contract)`；page 服務的 `api_service` 必須指到同一批
    服務裡的 api 服務。
    """
    kinds: dict[str, str] = {}
    for kind, name, _ in services:
        check_service_name(name)
        check_kind(kind)
        if name in kinds:
            raise CodegenError(f"服務名稱 {name!r} 重複")
        kinds[name] = kind
    files: dict[str, str] = {}
    entries: list[dict[str, Any]] = []
    for kind, name, contract in services:
        parsed = parse_contract(kind, contract)
        if parsed.api_service is not None and kinds.get(parsed.api_service) != "api":
            raise CodegenError(
                f"服務 {name!r} 的 api_service {parsed.api_service!r} 不存在，或不是 api 服務"
            )
        files.update(render_service(kind, name, parsed))
        entries.append(manifest_entry(kind, name, parsed))
    files[MANIFEST_FILENAME] = render_manifest(entries)
    return files
