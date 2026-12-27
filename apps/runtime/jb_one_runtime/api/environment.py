"""對外 API 的環境（P5-e1 #139）：同一組路由掛在三個前綴底下。

| 前綴 | 環境 | 版本指標與 schema |
|---|---|---|
| `/runtime/prod/apps/{code}/...` | production | `current_version_id`、`app_<code>` |
| `/runtime/test/apps/{code}/...` | test | `test_version_id`、`app_<code>_test` |
| `/runtime/apps/{code}/...` | test | 同上；Phase 5 期間的別名，之後移除（deprecated） |

環境由路由前綴決定（`environment_dependency` 寫進 `request.state.environment`），不是由 query
決定。舊的 `?env=` 參數仍然接受，但必須和前綴一致（`test`／`production`），否則 422。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import Request

from jb_one_runtime.contracts import ENVIRONMENTS, Environment
from jb_one_runtime.errors import ErrorCode, RuntimeAppError

PRODUCTION_PREFIX = "/runtime/prod/apps"
TEST_PREFIX = "/runtime/test/apps"
LEGACY_PREFIX = "/runtime/apps"

APP_PREFIXES: tuple[tuple[str, Environment, bool], ...] = (
    (PRODUCTION_PREFIX, "production", False),
    (TEST_PREFIX, "test", False),
    (LEGACY_PREFIX, "test", True),  # deprecated
)


def environment_dependency(environment: Environment) -> Callable[[Request], Awaitable[None]]:
    async def _set_environment(request: Request) -> None:
        env = request.query_params.get("env")
        if env is not None and (env not in ENVIRONMENTS or env != environment):
            raise RuntimeAppError(
                422,
                ErrorCode.VALIDATION_ERROR,
                "資料驗證失敗",
                [
                    {
                        "field": "env",
                        "code": "invalid_value",
                        "message": f"這個路徑是 {environment} 環境，env 只能是 {environment}",
                    }
                ],
            )
        request.state.environment = environment

    return _set_environment


def request_environment(request: Request) -> Environment:
    """目前請求的環境；沒有經過環境前綴（例如單元測試直接呼叫）時視為 test。"""
    value = getattr(request.state, "environment", "test")
    return "production" if value == "production" else "test"
