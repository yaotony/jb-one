"""Application DSL：JSON Schema、Pydantic 模型、驗證與範例（ADR-0001、ADR-0002）。

api、Metadata Runtime、agent-engine 都只透過這個套件解讀 DSL：

    from jb_one_dsl import validate, load_dsl, mvp_example

    result = validate(dsl_json)
    if not result.ok:
        for issue in result.issues:
            print(issue.path, issue.code, issue.message)
"""

from jb_one_dsl.examples import MVP_EXAMPLE, example_names, load_example, mvp_example
from jb_one_dsl.issues import DslValidationError, ValidationIssue, ValidationResult, json_path
from jb_one_dsl.service_references import check_service_references
from jb_one_dsl.v1_0.references import SYSTEM_FIELD_TYPES, WITHIN_VALUES
from jb_one_dsl.validation import (
    LATEST_DSL_VERSION,
    SUPPORTED_DSL_VERSIONS,
    ApplicationDsl,
    json_schema,
    load_dsl,
    validate,
    validate_sections,
)

__all__ = [
    "LATEST_DSL_VERSION",
    "MVP_EXAMPLE",
    "SUPPORTED_DSL_VERSIONS",
    "SYSTEM_FIELD_TYPES",
    "WITHIN_VALUES",
    "ApplicationDsl",
    "DslValidationError",
    "ValidationIssue",
    "ValidationResult",
    "check_service_references",
    "example_names",
    "json_path",
    "json_schema",
    "load_dsl",
    "load_example",
    "mvp_example",
    "validate",
    "validate_sections",
]
