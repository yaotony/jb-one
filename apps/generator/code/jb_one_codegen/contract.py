"""程式碼服務合約：Agent 規劃出的「這個服務要提供什麼」，渲染模板與 manifest 的唯一輸入。

所有違規一律丟 `CodegenError`（中文訊息）。合約只描述形狀（端點、頁面路由、需要的 secret），
不包含任何程式碼；實作由 Agent 在渲染出的模板上完成。
"""

from __future__ import annotations

import keyword
import re
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from jb_one_codegen.errors import CodegenError

ServiceKind = Literal["api", "page"]
HttpMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]

SERVICE_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
# 與 Application DSL 的 ServicePath 相同
SERVICE_PATH_PATTERN = re.compile(
    r"^/$|^(/([A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*|\{[a-z][a-z0-9_]*\}))+$"
)
SERVICE_PATH_MAX_LENGTH = 200
SECRET_NAME_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
_PATH_PARAM = re.compile(r"\{([a-z][a-z0-9_]*)\}")

DEFAULT_PORTS: dict[str, int] = {"api": 8000, "page": 3000}
HEALTH_PATH = "/healthz"

# 部署時由平台注入的環境變數，合約不能宣告成 required_secrets
RESERVED_SECRET_NAMES = frozenset(
    {
        "JB_ONE_APP_CODE",
        "JB_ONE_SERVICE_NAME",
        "JB_ONE_SIGNING_KEY",
        "JB_ONE_SIGNATURE_MAX_AGE_SECONDS",
        "DATABASE_URL",
        "APP_DB_SCHEMA",
        "API_SERVICE_URL",
        "PORT",
    }
)
RESERVED_SECRET_PREFIX = "JB_ONE_"  # noqa: S105 - 不是密碼，是保留的名稱前綴

# 模板自己用掉的路徑
RESERVED_ENDPOINT_PATHS = frozenset({"/healthz", "/openapi.json", "/whoami"})
RESERVED_ROUTE_PATHS = frozenset({"/healthz"})


def is_reserved_secret(name: str) -> bool:
    return name in RESERVED_SECRET_NAMES or name.startswith(RESERVED_SECRET_PREFIX)


def path_params(path: str) -> list[str]:
    return _PATH_PARAM.findall(path)


def _normalize_path(path: str) -> str:
    """參數名不同但形狀相同的路徑視為同一條（`/a/{x}` 與 `/a/{y}`）。"""
    return _PATH_PARAM.sub("{}", path)


def _check_path(path: str, what: str) -> None:
    if len(path) > SERVICE_PATH_MAX_LENGTH or not SERVICE_PATH_PATTERN.fullmatch(path):
        raise CodegenError(
            f"{what}的路徑 {path!r} 格式不正確："
            "必須以 / 開頭，段落只能有英數、底線、連字號與點，參數寫成 {name}（小寫英文開頭），"
            f"不可有 ..、//、query，最長 {SERVICE_PATH_MAX_LENGTH} 字"
        )


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EndpointContract(_Contract):
    method: HttpMethod
    path: str
    summary: str = Field(min_length=1, max_length=60)


class PageRouteContract(_Contract):
    path: str
    title: str = Field(min_length=1, max_length=100)


class ServiceContract(_Contract):
    title: str = Field(default="", max_length=100)
    purpose: str = Field(default="", max_length=1000)
    port: int | None = Field(default=None, ge=1024, le=65535)
    required_secrets: list[str] = Field(default_factory=list)
    endpoints: list[EndpointContract] = Field(default_factory=list)
    routes: list[PageRouteContract] = Field(default_factory=list)
    api_service: str | None = None


def check_service_name(name: str) -> None:
    if not isinstance(name, str) or not SERVICE_NAME_PATTERN.fullmatch(name):
        raise CodegenError(
            f"服務名稱 {name!r} 不合格：小寫英文開頭，只能有小寫英文、數字與底線，長度 2 到 32"
        )


def check_kind(kind: str) -> ServiceKind:
    if kind == "api":
        return "api"
    if kind == "page":
        return "page"
    raise CodegenError(f"服務種類 {kind!r} 不合格：只能是 api 或 page")


def parse_contract(kind: str, contract: ServiceContract | Mapping[str, Any]) -> ServiceContract:
    """把 dict 轉成合約並檢查所有規則；kind 決定哪些欄位可以出現。"""
    checked_kind = check_kind(kind)
    if isinstance(contract, ServiceContract):
        parsed = contract
    else:
        try:
            parsed = ServiceContract.model_validate(dict(contract))
        except ValidationError as exc:
            problems = "；".join(
                f"{'.'.join(str(p) for p in err['loc']) or '合約'}：{err['msg']}"
                for err in exc.errors()
            )
            raise CodegenError(f"服務合約不合格：{problems}") from exc
    _check_contract(checked_kind, parsed)
    return parsed


def _check_contract(kind: ServiceKind, contract: ServiceContract) -> None:
    if kind == "api":
        if contract.routes:
            raise CodegenError("api 服務不能有 routes（頁面路由只有 page 服務可以宣告）")
        if contract.api_service is not None:
            raise CodegenError("api 服務不能有 api_service（只有 page 服務可以指定要呼叫的 api）")
    else:
        if contract.endpoints:
            raise CodegenError("page 服務不能有 endpoints（API 端點只有 api 服務可以宣告）")
    if contract.api_service is not None:
        check_service_name(contract.api_service)
    _check_secrets(contract.required_secrets)
    _check_endpoints(contract.endpoints)
    _check_routes(contract.routes)


def _check_secrets(secrets: list[str]) -> None:
    seen: set[str] = set()
    for name in secrets:
        if not SECRET_NAME_PATTERN.fullmatch(name):
            raise CodegenError(
                f"required_secrets 的名稱 {name!r} 不合格：大寫英文開頭，只能有大寫英文、數字與底線"
            )
        if is_reserved_secret(name):
            raise CodegenError(
                f"required_secrets 不能使用保留名稱 {name!r}"
                "（JB_ONE_ 開頭的名稱，以及 DATABASE_URL、APP_DB_SCHEMA、API_SERVICE_URL、PORT，"
                "部署時由平台注入）"
            )
        lowered = name.lower()
        if keyword.iskeyword(lowered) or lowered.startswith("model_"):
            raise CodegenError(f"required_secrets 的名稱 {name!r} 會和 Python 保留字或模型欄位衝突")
        if name in seen:
            raise CodegenError(f"required_secrets 的名稱 {name!r} 重複")
        seen.add(name)


def _check_endpoints(endpoints: list[EndpointContract]) -> None:
    seen: set[tuple[str, str]] = set()
    for endpoint in endpoints:
        _check_path(endpoint.path, "端點")
        if endpoint.path in RESERVED_ENDPOINT_PATHS:
            raise CodegenError(f"端點路徑 {endpoint.path!r} 是模板保留的路徑")
        params = path_params(endpoint.path)
        if len(set(params)) != len(params):
            raise CodegenError(f"端點路徑 {endpoint.path!r} 的參數名稱重複")
        for param in params:
            if keyword.iskeyword(param) or param == "identity":
                raise CodegenError(f"端點路徑 {endpoint.path!r} 的參數名稱 {param!r} 不能使用")
        key = (endpoint.method, _normalize_path(endpoint.path))
        if key in seen:
            raise CodegenError(f"端點 {endpoint.method} {endpoint.path} 重複")
        seen.add(key)


def _check_routes(routes: list[PageRouteContract]) -> None:
    seen: set[str] = set()
    for route in routes:
        _check_path(route.path, "頁面路由")
        if "{" in route.path:
            raise CodegenError(f"頁面路由 {route.path!r} 不能帶參數")
        if any(segment.startswith("_") for segment in route.path.split("/")):
            raise CodegenError(
                f"頁面路由 {route.path!r} 的段落不能以底線開頭（Next.js 視為私有目錄）"
            )
        if route.path in RESERVED_ROUTE_PATHS:
            raise CodegenError(f"頁面路由 {route.path!r} 是模板保留的路徑")
        if route.path in seen:
            raise CodegenError(f"頁面路由 {route.path!r} 重複")
        seen.add(route.path)
