"""執行一個測試案例（P5-b1 #75）：依序跑步驟、比對狀態碼與檢查，存下記錄 id 給後面的步驟。

呼叫 runtime 的方式由 `CaseRunner` 決定（worker 實作成呼叫 runtime 的 QA 內部介面 `execute`；
測試可以換成假的）。這裡沒有 I/O 以外的副作用，也不呼叫模型。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from jb_one_agents.agents.qa.model import TestCaseSpec

ResultStatus = Literal["passed", "failed", "error", "skipped"]
_VAR_IN_PATH = re.compile(r"\{\$([a-z][a-z0-9_]*)\}")
_EXCERPT_LIMIT = 2000


class CaseRunner(Protocol):
    async def request(self, user_key: str, method: str, path: str, body: Any) -> tuple[int, Any]:
        """以合成使用者呼叫應用 API；回傳（HTTP 狀態碼, 回應本文）。連線問題直接丟例外。"""
        ...

    async def build_check(self, service: str, check: str) -> tuple[ResultStatus, str]:
        """程式碼服務最近一次通過的建置裡這項檢查的結果（不重跑）。"""
        ...

    def user_id(self, key: str) -> str: ...

    def department_id(self, key: str) -> str: ...


@dataclass
class CaseOutcome:
    status: ResultStatus
    message: str | None = None
    log: list[str] = field(default_factory=list)
    excerpt: str | None = None
    duration_ms: int = 0


class _StepError(Exception):
    """步驟的狀態碼或檢查不符（案例 failed）。"""


class _MissingVariableError(Exception):
    pass


def _resolve(value: Any, runner: CaseRunner, variables: dict[str, str]) -> Any:
    if isinstance(value, str):
        if value.startswith("$user:"):
            return runner.user_id(value.removeprefix("$user:"))
        if value.startswith("$dept:"):
            return runner.department_id(value.removeprefix("$dept:"))
        if value.startswith("$") and len(value) > 1:
            name = value[1:]
            if name not in variables:
                raise _MissingVariableError(name)
            return variables[name]
        return value
    if isinstance(value, list):
        return [_resolve(item, runner, variables) for item in value]
    if isinstance(value, dict):
        return {key: _resolve(item, runner, variables) for key, item in value.items()}
    return value


def _resolve_path(path: str, variables: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in variables:
            raise _MissingVariableError(name)
        return variables[name]

    return _VAR_IN_PATH.sub(replace, path)


def _lookup(body: Any, path: str) -> Any:
    current = body
    for part in path.split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return None
    return current


def _same(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return actual is expected
    if isinstance(actual, int | float) and isinstance(expected, int | float):
        return float(actual) == float(expected)
    return bool(actual == expected)


def _check(body: Any, item: dict[str, Any], expected: Any) -> str | None:
    """檢查不通過時回傳說明。"""
    path, op = str(item["path"]), str(item["op"])
    actual = _lookup(body, path)
    if op == "equals":
        return None if _same(actual, expected) else f"{path} 預期 {expected!r}，實際 {actual!r}"
    if op in ("contains", "not_contains"):
        items = actual if isinstance(actual, list) else []
        found = any(_same(entry, expected) for entry in items)
        if op == "contains":
            return None if found else f"{path} 應包含 {expected!r}"
        return None if not found else f"{path} 不應包含 {expected!r}"
    if op == "contains_id":
        items = actual if isinstance(actual, list) else []
        found = any(isinstance(entry, dict) and entry.get("id") == expected for entry in items)
        return None if found else f"{path} 沒有 id {expected}"
    if op == "has_detail":
        items = actual if isinstance(actual, list) else []
        wanted = dict(expected) if isinstance(expected, dict) else {}
        found = any(
            isinstance(entry, dict) and all(entry.get(k) == v for k, v in wanted.items())
            for entry in items
        )
        return None if found else f"{path} 沒有 {json.dumps(wanted, ensure_ascii=False)}"
    return f"不認得的檢查 {op}"


def _error_text(body: Any) -> str:
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        return f"{error.get('code')}：{error.get('message')}"
    return ""


def _excerpt(step: dict[str, Any], path: str, body: Any, status: int, response: Any) -> str:
    text = json.dumps(
        {
            "request": {
                "as": step.get("as"),
                "method": step.get("method"),
                "path": path,
                "body": body,
            },
            "response": {"status": status, "body": response},
        },
        ensure_ascii=False,
        indent=2,
        default=str,
    )
    return text[:_EXCERPT_LIMIT]


async def run_case(spec: TestCaseSpec, runner: CaseRunner) -> CaseOutcome:
    """依序執行步驟；連線錯誤等平台問題是 `error`，預期不符是 `failed`。"""
    started = time.perf_counter()
    outcome = CaseOutcome(status="passed")

    def done(status: ResultStatus, message: str | None = None) -> CaseOutcome:
        outcome.status = status
        outcome.message = message
        outcome.duration_ms = round((time.perf_counter() - started) * 1000)
        return outcome

    if spec.skip_reason:
        return done("skipped", spec.skip_reason)
    variables: dict[str, str] = {}
    for index, step in enumerate(spec.steps, start=1):
        kind = step.get("kind", "request")
        if kind == "build_check":
            status, message = await runner.build_check(str(step["service"]), str(step["check"]))
            outcome.log.append(f"[{index}] 建置檢查 {step['service']} {step['check']}：{status}")
            if status != "passed":
                return done(status, message)
            outcome.message = message
            continue
        method = str(step["method"])
        try:
            path = _resolve_path(str(step["path"]), variables)
            body = _resolve(step.get("body"), runner, variables)
        except _MissingVariableError as exc:
            return done("failed", f"第 {index} 步需要的資料（{exc}）沒有在前面的步驟建立成功")
        actor = str(step["as"])
        step_started = time.perf_counter()
        status_code, response = await runner.request(actor, method, path, body)
        elapsed = round((time.perf_counter() - step_started) * 1000)
        note = f"（{step['note']}）" if step.get("note") else ""
        outcome.log.append(f"[{index}] {actor} {method} {path} → {status_code}，{elapsed} ms{note}")
        expected_statuses = [int(s) for s in step.get("expect", {}).get("status", [200])]
        if status_code not in expected_statuses:
            outcome.excerpt = _excerpt(step, path, body, status_code, response)
            detail = _error_text(response)
            expected_text = "／".join(str(s) for s in expected_statuses)
            return done(
                "failed",
                f"第 {index} 步 {method} {path}（{actor}）{note}：預期 HTTP {expected_text}，"
                f"實際 {status_code}" + (f"（{detail}）" if detail else ""),
            )
        for item in step.get("checks") or []:
            try:
                expected = _resolve(item.get("value"), runner, variables)
            except _MissingVariableError as exc:
                return done("failed", f"第 {index} 步的檢查需要的資料（{exc}）沒有建立成功")
            problem = _check(response, item, expected)
            if problem is not None:
                outcome.excerpt = _excerpt(step, path, body, status_code, response)
                return done("failed", f"第 {index} 步 {method} {path}（{actor}）{note}：{problem}")
        for name, source in (step.get("save") or {}).items():
            value = _lookup(response, str(source))
            if value is None:
                outcome.excerpt = _excerpt(step, path, body, status_code, response)
                return done("failed", f"第 {index} 步的回應沒有 {source}")
            variables[str(name)] = str(value)
    return done("passed", outcome.message)
