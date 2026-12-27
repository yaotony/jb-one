"""測試案例的資料結構（P5-b1 #75）。

一個案例＝一串步驟＋預期結果。步驟有兩種：

- `{"kind": "request", "as": <使用者 key>, "method", "path", "body"?, "expect": {"status": [...]},
  "save"?: {變數: JSON 路徑}, "checks"?: [...]}`：以夾具中的合成使用者呼叫應用 API
  （`path` 是 `/runtime/{test,prod}/apps/{code}` 之後的部分，可以用 `{$變數}`）。
- `{"kind": "build_check", "service", "check"}`：引用程式碼服務最近一次通過的建置裡
  pytest／vitest 的結果（不重跑）。

`checks` 每一項 `{"path": "data.values.title", "op": ..., "value": ...}`，`op` 是 `equals`、
`contains`、`not_contains`、`contains_id`、`has_detail`。值裡的 `$user:<key>`、`$dept:<key>`、
`$<變數>` 由執行器在執行當下換成實際的 id。

`fingerprint`＝類型＋目標＋情境的 SHA-256：同一份 DSL 一定產生相同的案例與 fingerprint。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Literal

CaseType = Literal["api", "permission", "workflow", "unit", "e2e"]
CASE_TYPES: tuple[str, ...] = ("api", "permission", "workflow", "unit", "e2e")
CASE_TYPE_LABELS: dict[str, str] = {
    "api": "API",
    "permission": "權限",
    "workflow": "流程",
    "unit": "單元",
    "e2e": "E2E",
}


@dataclass(frozen=True)
class TestCaseSpec:
    type: str
    target: str
    scenario: str
    title: str
    steps: tuple[dict[str, Any], ...]
    expected: dict[str, Any] = field(default_factory=dict)

    __test__ = False  # 不是 pytest 的測試類別

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(f"{self.type}\n{self.target}\n{self.scenario}".encode()).hexdigest()

    @property
    def skip_reason(self) -> str | None:
        reason = self.expected.get("skip_reason")
        return str(reason) if reason else None

    def to_json(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "target": self.target,
            "scenario": self.scenario,
            "title": self.title,
            "steps": [dict(step) for step in self.steps],
            "expected": dict(self.expected),
            "fingerprint": self.fingerprint,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> TestCaseSpec:
        return cls(
            type=str(data["type"]),
            target=str(data.get("target") or ""),
            scenario=str(data.get("scenario") or ""),
            title=str(data["title"]),
            steps=tuple(dict(step) for step in data.get("steps") or []),
            expected=dict(data.get("expected") or {}),
        )


def request_step(
    actor: str,
    method: str,
    path: str,
    *,
    status: int | tuple[int, ...],
    body: Any = None,
    save: dict[str, str] | None = None,
    checks: list[dict[str, Any]] | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    step: dict[str, Any] = {
        "kind": "request",
        "as": actor,
        "method": method,
        "path": path,
        "expect": {"status": list(status) if isinstance(status, tuple) else [status]},
    }
    if body is not None:
        step["body"] = body
    if save:
        step["save"] = save
    if checks:
        step["checks"] = checks
    if note:
        step["note"] = note
    return step


def check(path: str, op: str, value: Any) -> dict[str, Any]:
    return {"path": path, "op": op, "value": value}
