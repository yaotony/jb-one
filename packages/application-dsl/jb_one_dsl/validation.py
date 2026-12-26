"""`validate()` 與 `load_dsl()`：依 `dsl_version` 分派到對應版本的 Schema、模型與引用檢查。

Phase 3 只有 1.0；之後新增版本時在 `_VERSIONS` 加一筆，舊版本照舊可以驗證與載入
（runtime 必須能載入舊版 DSL，ADR-0001、ADR-0015）。
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Any

from jsonschema import Draft202012Validator
from pydantic import ValidationError as PydanticValidationError

from jb_one_dsl.issues import DslValidationError, ValidationIssue, ValidationResult, json_path
from jb_one_dsl.schema_errors import schema_issues
from jb_one_dsl.v1_0 import models as v1_0
from jb_one_dsl.v1_0.references import check_references as check_v1_0

ApplicationDsl = v1_0.ApplicationDsl


@dataclass(frozen=True)
class _VersionSpec:
    schema_file: str
    model: type[ApplicationDsl]
    check_references: Callable[[ApplicationDsl], list[ValidationIssue]]


_VERSIONS: dict[str, _VersionSpec] = {
    "1.0": _VersionSpec("dsl-1.0.schema.json", v1_0.ApplicationDsl, check_v1_0),
}

SUPPORTED_DSL_VERSIONS: tuple[str, ...] = tuple(_VERSIONS)
LATEST_DSL_VERSION = "1.0"


@cache
def _schema(version: str) -> dict[str, Any]:
    text = (
        resources.files("jb_one_dsl")
        .joinpath("schemas", _VERSIONS[version].schema_file)
        .read_text(encoding="utf-8")
    )
    data: dict[str, Any] = json.loads(text)
    return data


@cache
def _validator(version: str) -> Draft202012Validator:
    return Draft202012Validator(_schema(version))


def json_schema(version: str = LATEST_DSL_VERSION) -> dict[str, Any]:
    """回傳指定版本的 JSON Schema（複本，可自由修改）。"""
    if version not in _VERSIONS:
        raise KeyError(f"不支援的 dsl_version {version!r}，支援：{'、'.join(_VERSIONS)}")
    return copy.deepcopy(_schema(version))


def validate(dsl: object) -> ValidationResult:
    """驗證一份 Application DSL（已 `json.loads` 的物件）。

    依序做：版本分派 → JSON Schema 結構驗證 → 跨段落引用檢查。結構有錯時不做引用檢查。
    不會丟例外；所有錯誤都在 `ValidationResult.issues`，每個都帶 JSON 路徑。
    """
    if not isinstance(dsl, Mapping):
        return ValidationResult(
            issues=(ValidationIssue("$", "schema.type", "Application DSL 必須是 JSON 物件"),)
        )
    version = dsl.get("dsl_version")
    if version is None:
        return ValidationResult(
            issues=(
                ValidationIssue(
                    "$.dsl_version",
                    "version.missing",
                    f"缺少 dsl_version（目前支援：{'、'.join(_VERSIONS)}）",
                ),
            )
        )
    if not isinstance(version, str) or version not in _VERSIONS:
        return ValidationResult(
            issues=(
                ValidationIssue(
                    "$.dsl_version",
                    "version.unsupported",
                    f"不支援的 dsl_version {version!r}（目前支援：{'、'.join(_VERSIONS)}）",
                ),
            )
        )
    spec = _VERSIONS[version]

    structural = schema_issues(_validator(version), _schema(version), dsl)
    if structural:
        return ValidationResult(issues=tuple(structural), dsl_version=version)
    try:
        model = spec.model.model_validate(dsl)
    except PydanticValidationError as exc:  # Schema 與模型不一致時才會發生
        return ValidationResult(issues=_pydantic_issues(exc), dsl_version=version)
    references = spec.check_references(model)
    if references:
        return ValidationResult(issues=tuple(references), dsl_version=version)
    return ValidationResult(dsl_version=version, dsl=model)


def validate_sections(
    sections: Mapping[str, object], version: str = LATEST_DSL_VERSION
) -> tuple[ValidationIssue, ...]:
    """只驗證幾個頂層段落的結構（例如生成流程中還沒組成整份 DSL 時的 `app`、`roles`、`menu`）。

    用完整 Schema 裡這些段落的定義（含 `$defs`）做 JSON Schema 驗證；**不做跨段落引用檢查**
    （引用的段落可能還沒產生）。錯誤路徑與 `validate()` 相同（例如 `$.roles[0].code`）。
    不認得的段落名稱丟 `KeyError`。
    """
    if version not in _VERSIONS:
        raise KeyError(f"不支援的 dsl_version {version!r}，支援：{'、'.join(_VERSIONS)}")
    schema = _schema(version)
    unknown = [key for key in sections if key not in schema["properties"]]
    if unknown:
        raise KeyError(f"Application DSL 沒有這些段落：{'、'.join(unknown)}")
    sub = _section_schema(version, tuple(sorted(sections)))
    return tuple(schema_issues(Draft202012Validator(sub), sub, dict(sections)))


@cache
def _section_schema(version: str, keys: tuple[str, ...]) -> dict[str, Any]:
    schema = _schema(version)
    return {
        "$schema": schema.get("$schema"),
        "type": "object",
        "properties": {key: schema["properties"][key] for key in keys},
        "required": list(keys),
        "$defs": schema["$defs"],
    }


def load_dsl(dsl: object) -> ApplicationDsl:
    """驗證並回傳模型；不合格時丟 `DslValidationError`（含全部錯誤）。"""
    result = validate(dsl)
    if result.dsl is None:
        raise DslValidationError(result.issues)
    return result.dsl


def _pydantic_issues(exc: PydanticValidationError) -> tuple[ValidationIssue, ...]:
    return tuple(
        ValidationIssue(json_path(err["loc"]), "schema.model", str(err["msg"]))
        for err in exc.errors()
    )


__all__ = [
    "LATEST_DSL_VERSION",
    "SUPPORTED_DSL_VERSIONS",
    "ApplicationDsl",
    "json_schema",
    "load_dsl",
    "validate",
    "validate_sections",
]
