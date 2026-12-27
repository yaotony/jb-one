"""把 JSON Schema 驗證錯誤轉成帶路徑的中文 `ValidationIssue`。

`oneOf` 失敗時 jsonschema 只會說「不符合任何一種」，這裡依 `type` 常數或必填鍵挑出
實際想寫的那一種，再把那一種的錯誤往下展開，讓路徑指到真正出錯的值。
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from jb_one_dsl.issues import PathPart, ValidationIssue, json_path

_JSON_TYPES = {
    "object": "物件",
    "array": "陣列",
    "string": "字串",
    "integer": "整數",
    "number": "數字",
    "boolean": "布林值",
    "null": "null",
}
_CODE_PATTERN = "^[a-z][a-z0-9_]*$"


def schema_issues(
    validator: Draft202012Validator, schema: Mapping[str, Any], instance: object
) -> list[ValidationIssue]:
    defs: Mapping[str, Any] = schema.get("$defs", {})
    issues: list[ValidationIssue] = []
    for error in validator.iter_errors(instance):
        issues.extend(_convert(error, defs))
    unique = {(i.path, i.code, i.message): i for i in issues}
    return sorted(unique.values(), key=lambda i: i.path)


def _path(error: ValidationError) -> list[PathPart]:
    return list(error.absolute_path)


def _resolve(subschema: Mapping[str, Any], defs: Mapping[str, Any]) -> Mapping[str, Any]:
    ref = subschema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        resolved: Mapping[str, Any] = defs[ref.removeprefix("#/$defs/")]
        return resolved
    return subschema


def _ref_name(subschema: Mapping[str, Any]) -> str | None:
    ref = subschema.get("$ref")
    return ref.removeprefix("#/$defs/") if isinstance(ref, str) else None


def _convert(error: ValidationError, defs: Mapping[str, Any]) -> Iterator[ValidationIssue]:
    if error.validator in ("oneOf", "anyOf"):
        yield from _convert_one_of(error, defs)
        return
    if error.validator == "additionalProperties" and isinstance(error.instance, Mapping):
        schema = error.schema
        allowed = set(schema.get("properties", {})) if isinstance(schema, Mapping) else set()
        for key in sorted(k for k in error.instance if k not in allowed):
            yield ValidationIssue(
                json_path([*_path(error), key]),
                "schema.additional_properties",
                f"不允許的屬性 {key!r}（可用：{'、'.join(sorted(allowed))}）",
            )
        return
    yield _to_issue(error)


def _convert_one_of(error: ValidationError, defs: Mapping[str, Any]) -> Iterator[ValidationIssue]:
    raw: Any = error.validator_value
    variants: Sequence[Mapping[str, Any]] = raw
    resolved = [_resolve(v, defs) for v in variants]
    names = {_ref_name(v) for v in variants}
    instance = error.instance
    path = _path(error)

    if "FieldCondition" in names and not isinstance(instance, Mapping):
        yield ValidationIssue(
            json_path(path),
            "schema.expression_not_allowed",
            "條件必須是結構化物件 {field, op, value} 或 and／or／not 組合，"
            f"不接受字串或其他運算式（收到 {instance!r}）",
        )
        return
    if not isinstance(instance, Mapping):
        if any(r.get("type") == "object" for r in resolved):
            expected = "物件" if all(r.get("type") == "object" for r in resolved) else "指定的格式"
            yield ValidationIssue(json_path(path), "schema.type", f"型別錯誤：應為{expected}")
            return
        yield ValidationIssue(json_path(path), "schema.one_of", "值不符合允許的任何一種格式")
        return

    index = _pick_variant(instance, resolved)
    if index is None:
        consts = [r.get("properties", {}).get("type", {}).get("const") for r in resolved]
        if all(isinstance(c, str) for c in consts):
            if "type" not in instance:
                yield ValidationIssue(
                    json_path([*path, "type"]), "schema.required", "缺少必填欄位 type"
                )
                return
            yield ValidationIssue(
                json_path([*path, "type"]),
                "schema.unknown_type",
                f"不支援的型別 {instance.get('type')!r}，可用：{'、'.join(str(c) for c in consts)}",
            )
            return
        options = "；".join(
            "必須有 " + "、".join(r.get("required", [])) for r in resolved if r.get("required")
        )
        yield ValidationIssue(
            json_path(path), "schema.one_of", f"不符合任何一種允許的格式（{options}）"
        )
        return

    sub_errors = [e for e in error.context or [] if e.relative_schema_path[0] == index]
    if not sub_errors:
        yield ValidationIssue(json_path(path), "schema.one_of", "同時符合多種格式，無法判斷")
        return
    for sub in sub_errors:
        yield from _convert(sub, defs)


def _pick_variant(instance: Mapping[str, Any], resolved: Sequence[Mapping[str, Any]]) -> int | None:
    consts = [r.get("properties", {}).get("type", {}).get("const") for r in resolved]
    if all(isinstance(c, str) for c in consts):
        kind = instance.get("type")
        return consts.index(kind) if kind in consts else None
    for i, variant in enumerate(resolved):
        required = variant.get("required", [])
        if required and all(key in instance for key in required):
            return i
    return None


def _to_issue(error: ValidationError) -> ValidationIssue:
    path = _path(error)
    validator = str(error.validator)
    value: Any = error.validator_value
    instance = error.instance

    if validator == "required" and isinstance(instance, Mapping):
        missing = next((k for k in value if k not in instance), "?")
        return ValidationIssue(
            json_path([*path, missing]), "schema.required", f"缺少必填欄位 {missing}"
        )
    if validator == "type":
        expected = value if isinstance(value, list) else [value]
        names = "或".join(_JSON_TYPES.get(str(t), str(t)) for t in expected)
        return ValidationIssue(json_path(path), "schema.type", f"型別錯誤：應為{names}")
    if validator == "enum":
        return ValidationIssue(
            json_path(path),
            "schema.enum",
            f"值 {instance!r} 不在允許的選項：{'、'.join(str(v) for v in value)}",
        )
    if validator == "const":
        return ValidationIssue(json_path(path), "schema.const", f"值必須是 {value!r}")
    if validator == "minItems":
        return ValidationIssue(json_path(path), "schema.min_items", f"至少要有 {value} 個項目")
    if validator == "maxItems":
        return ValidationIssue(json_path(path), "schema.max_items", f"最多 {value} 個項目")
    if validator == "uniqueItems":
        return ValidationIssue(json_path(path), "schema.unique_items", "項目不可重複")
    if validator == "pattern":
        if value == _CODE_PATTERN:
            message = f"代碼 {instance!r} 只能用小寫英文、數字與底線，且以英文字母開頭"
        else:
            message = f"值 {instance!r} 格式不符（{value}）"
        return ValidationIssue(json_path(path), "schema.pattern", message)
    if validator == "minLength":
        message = "不可為空" if value == 1 else f"長度至少 {value} 個字元"
        return ValidationIssue(json_path(path), "schema.min_length", message)
    if validator == "maxLength":
        return ValidationIssue(json_path(path), "schema.max_length", f"長度最多 {value} 個字元")
    if validator in ("minimum", "maximum"):
        word = "最小" if validator == "minimum" else "最大"
        return ValidationIssue(json_path(path), f"schema.{validator}", f"{word}值是 {value}")
    return ValidationIssue(json_path(path), f"schema.{validator}", error.message)
