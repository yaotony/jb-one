"""服務 manifest（`jb-one.manifest.json`）：建置、驗證與語意檢查。"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Any

from jsonschema import Draft202012Validator

from jb_one_codegen.contract import (
    DEFAULT_PORTS,
    HEALTH_PATH,
    ServiceContract,
    check_service_name,
    is_reserved_secret,
    parse_contract,
)

MANIFEST_FILENAME = "jb-one.manifest.json"
MANIFEST_VERSION = "1.0"


@dataclass(frozen=True)
class ManifestIssue:
    """一個 manifest 驗證錯誤：`path` 是出錯的值的 JSONPath，`code` 是機器判讀用的類別。"""

    path: str
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


@cache
def _schema() -> dict[str, Any]:
    text = (
        resources.files("jb_one_codegen")
        .joinpath("schemas", "manifest-1.0.schema.json")
        .read_text(encoding="utf-8")
    )
    data: dict[str, Any] = json.loads(text)
    return data


@cache
def _validator() -> Draft202012Validator:
    return Draft202012Validator(_schema())


def manifest_json_schema() -> dict[str, Any]:
    """回傳 manifest 1.0 的 JSON Schema（複本，可自由修改）。"""
    return copy.deepcopy(_schema())


def manifest_entry(
    kind: str, name: str, contract: ServiceContract | Mapping[str, Any]
) -> dict[str, Any]:
    """一個服務在 manifest 裡的項目（會先驗證名稱、種類與合約）。"""
    check_service_name(name)
    parsed = parse_contract(kind, contract)
    entry: dict[str, Any] = {
        "name": name,
        "kind": kind,
        "port": parsed.port if parsed.port is not None else DEFAULT_PORTS[kind],
        "health_path": HEALTH_PATH,
        "required_secrets": list(parsed.required_secrets),
    }
    if parsed.api_service is not None:
        entry["api_service"] = parsed.api_service
    return entry


def build_manifest(entries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """組出整份 manifest；服務依 name 排序，輸出才穩定。"""
    services = sorted((dict(entry) for entry in entries), key=lambda e: str(e.get("name", "")))
    return {"manifest_version": MANIFEST_VERSION, "services": services}


def render_manifest(entries: Sequence[Mapping[str, Any]]) -> str:
    return json.dumps(build_manifest(entries), indent=2, ensure_ascii=False) + "\n"


def _json_path(parts: Sequence[str | int]) -> str:
    out = "$"
    for part in parts:
        out += f"[{part}]" if isinstance(part, int) else f".{part}"
    return out


def validate_manifest(data: object) -> list[ManifestIssue]:
    """先驗 Schema，再做語意檢查；沒有錯誤時回傳空 list。"""
    issues = [
        ManifestIssue(_json_path(list(error.absolute_path)), "manifest.schema", error.message)
        for error in sorted(_validator().iter_errors(data), key=lambda e: list(map(str, e.path)))
    ]
    if issues or not isinstance(data, Mapping):
        return issues
    services: list[Mapping[str, Any]] = list(data["services"])
    kinds: dict[str, str] = {}
    for i, service in enumerate(services):
        name = service["name"]
        if name in kinds:
            issues.append(
                ManifestIssue(
                    f"$.services[{i}].name", "manifest.duplicate_name", f"服務名稱 {name!r} 重複"
                )
            )
        kinds.setdefault(name, service["kind"])
    for i, service in enumerate(services):
        base = f"$.services[{i}]"
        api_service = service.get("api_service")
        if api_service is not None:
            if service["kind"] == "api":
                issues.append(
                    ManifestIssue(
                        f"{base}.api_service",
                        "manifest.api_service_not_allowed",
                        "api 服務不能有 api_service",
                    )
                )
            elif kinds.get(api_service) != "api":
                issues.append(
                    ManifestIssue(
                        f"{base}.api_service",
                        "manifest.unknown_api_service",
                        f"api_service {api_service!r} 不存在，或不是 api 服務",
                    )
                )
        for j, secret in enumerate(service["required_secrets"]):
            if is_reserved_secret(secret):
                issues.append(
                    ManifestIssue(
                        f"{base}.required_secrets[{j}]",
                        "manifest.reserved_secret",
                        f"{secret!r} 是保留的環境變數名稱，部署時由平台注入",
                    )
                )
    return issues
