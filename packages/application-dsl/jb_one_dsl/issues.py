"""驗證結果與錯誤路徑。"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from jb_one_dsl.v1_0.models import ApplicationDsl

PathPart = str | int


def json_path(parts: Iterable[PathPart]) -> str:
    """把路徑片段轉成 JSONPath 寫法，例如 `$.entities[0].fields[2].type`。"""
    out = "$"
    for part in parts:
        out += f"[{part}]" if isinstance(part, int) else f".{part}"
    return out


@dataclass(frozen=True)
class ValidationIssue:
    """一個驗證錯誤。

    - `path`：出錯的值的 JSONPath（`$` 是整份 DSL）。
    - `code`：機器判讀用的錯誤類別，`version.*`、`schema.*`（結構）或 `ref.*`（跨段落引用）。
    - `message`：給人與 Agent 看的中文說明。
    """

    path: str
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


@dataclass(frozen=True)
class ValidationResult:
    """`validate()` 的結果；`ok` 為 True 時 `dsl` 是解析好的模型。"""

    issues: tuple[ValidationIssue, ...] = ()
    dsl_version: str | None = None
    dsl: ApplicationDsl | None = field(default=None, compare=False)

    @property
    def ok(self) -> bool:
        return not self.issues

    def paths(self) -> list[str]:
        return [issue.path for issue in self.issues]


class DslValidationError(ValueError):
    """`load_dsl()` 遇到不合格的 DSL 時丟出；`issues` 是全部錯誤。"""

    def __init__(self, issues: Iterable[ValidationIssue]) -> None:
        self.issues = tuple(issues)
        lines = "\n".join(f"- {issue}" for issue in self.issues)
        super().__init__(f"Application DSL 驗證失敗（{len(self.issues)} 個錯誤）：\n{lines}")
