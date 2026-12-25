"""Python 模型與 JSON Schema 的對齊：Schema 改了而模型沒跟上（或反過來）時這裡會失敗。

TypeScript 那一側的對齊測試在 packages/shared-types/test/application-dsl.test.ts。
"""

from __future__ import annotations

import typing
from typing import Any

import pytest
from pydantic import BaseModel

from jb_one_dsl import json_schema, load_dsl, mvp_example
from jb_one_dsl.v1_0 import models

SCHEMA = json_schema("1.0")
DEFS: dict[str, Any] = SCHEMA["$defs"]
OBJECT_DEFS = sorted(name for name, d in DEFS.items() if "properties" in d)


def _model(name: str) -> type[BaseModel]:
    model = getattr(models, name, None)
    assert isinstance(model, type) and issubclass(model, BaseModel), (
        f"Schema 的 $defs.{name} 在 jb_one_dsl.v1_0.models 沒有同名的 Pydantic 模型"
    )
    return model


def _schema_for(name: str) -> dict[str, Any]:
    if name == "ApplicationDsl":
        return SCHEMA
    schema: dict[str, Any] = DEFS[name]
    return schema


def _aliases(model: type[BaseModel]) -> dict[str, str]:
    return {(info.alias or attr): attr for attr, info in model.model_fields.items()}


def _schema_literals(prop: dict[str, Any]) -> set[object]:
    if "$ref" in prop:
        prop = DEFS[prop["$ref"].removeprefix("#/$defs/")]
    if "items" in prop:
        return _schema_literals(prop["items"])
    if "const" in prop:
        return {prop["const"]}
    return set(prop.get("enum", []))


def _annotation_literals(annotation: object) -> set[object]:
    if typing.get_origin(annotation) is typing.Literal:
        return set(typing.get_args(annotation))
    found: set[object] = set()
    for arg in typing.get_args(annotation):
        if isinstance(arg, type) and issubclass(arg, BaseModel):
            continue
        found |= _annotation_literals(arg)
    return found


MODEL_NAMES = [*OBJECT_DEFS, "ApplicationDsl"]


@pytest.mark.parametrize("name", MODEL_NAMES)
def test_model_fields_match_schema_properties(name: str) -> None:
    schema = _schema_for(name)
    model = _model(name)

    assert set(_aliases(model)) == set(schema["properties"])


@pytest.mark.parametrize("name", MODEL_NAMES)
def test_model_required_fields_match_schema(name: str) -> None:
    schema = _schema_for(name)
    model = _model(name)
    aliases = _aliases(model)

    required = {alias for alias, attr in aliases.items() if model.model_fields[attr].is_required()}
    assert required == set(schema.get("required", []))


@pytest.mark.parametrize("name", MODEL_NAMES)
def test_model_literals_match_schema_enums(name: str) -> None:
    schema = _schema_for(name)
    model = _model(name)

    for alias, attr in _aliases(model).items():
        expected = _schema_literals(schema["properties"][alias])
        if not expected:
            continue
        actual = _annotation_literals(model.model_fields[attr].annotation)
        assert actual == expected, f"{name}.{alias}"


def test_every_model_has_a_schema_definition() -> None:
    declared = {
        name
        for name, value in vars(models).items()
        if isinstance(value, type)
        and issubclass(value, BaseModel)
        and value.__module__ == models.__name__
        and not name.startswith("_")
    }

    assert declared == set(MODEL_NAMES)


def test_python_parses_the_shared_fixture() -> None:
    dsl = load_dsl(mvp_example())

    assert isinstance(dsl, models.ApplicationDsl)
    assert isinstance(dsl.entities[0].fields[0], models.StringField)
    assert isinstance(dsl.pages[3], models.DashboardPage)
    step = dsl.approvals[0].transitions[0].steps[1]
    assert isinstance(step.condition, models.FieldCondition)
    assert step.condition.value == 40
