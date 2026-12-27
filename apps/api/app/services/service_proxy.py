"""程式碼服務代理的邏輯（P4-b #49）：權限、位址推導、簽章 header、header 過濾。

- 權限：先走 `visible_application`（可見性，沿用 403／404 慣例），再要求是 Project 成員
  （有 `applications.read` 但不是成員的 IT Admin 也不行：服務可能改資料，不是唯讀檢視）。
  Project 已封存一律 404。
- 正式環境（P5-e2 #77）：應用已發布、Project 未封存，而且使用者在正式版本的 DSL 有應用角色
  （明確指派或 `default: true` 的角色，與 runtime 的 `resolve_app_roles` 同一套規則）；沒有角色
  403 `APP_ACCESS_DENIED`。不要求 Project 成員：正式環境的使用者是應用使用者。
- 位址：只讀「該環境目前版本（測試 `test_version_id`、正式 `current_version_id`）對應的最新
  succeeded 部署」的 `plan.services[<service>].base_url`，使用者不能指定要轉去哪裡（沒有 SSRF 面）。
- 簽章：用 `jb_one_codegen.signing`（協定 v1）與應用專屬衍生金鑰；平台主金鑰
  `SERVICE_SIGNING_SECRET` 不會離開這個程序。

`deployments.plan.services` 的格式是部署票要遵守的介面（見 docs/CODE_SERVICES.md）：

    {"services": {"report_api": {"kind": "api", "base_url": "http://report-api.internal:8000"}}}

這段代理是暫放在平台 api 的實作，Phase 3 runtime（#82）出現後會搬到 runtime。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote, urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import Application, AppVersion, Deployment, Project
from app.schemas.common import ErrorCode
from app.services.applications import ApplicationAccess, visible_application
from app.services.project_scope import ARCHIVED, membership_roles
from jb_one_codegen.contract import SERVICE_NAME_PATTERN
from jb_one_codegen.signing import HEADER_PREFIX, sign_headers
from jb_one_dsl import load_dsl
from jb_one_runtime.identity import resolve_app_roles

logger = get_logger(__name__)

_NOT_FOUND_APP = "找不到這個應用"
_NOT_FOUND_SERVICE = "找不到這個程式碼服務"

_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
# 請求：另外移除平台自己的憑證，以及由 httpx 依實際內容重新計算的 header
_REQUEST_DROP = _HOP_BY_HOP | {"host", "content-length", "authorization", "cookie", "x-request-id"}
# Next.js 內部用的 header（例如 x-middleware-subrequest）不該由外部帶進服務
_REQUEST_DROP_PREFIXES = (HEADER_PREFIX, "x-middleware-", "x-nextjs-")
# 回應：不讓服務對瀏覽器設 cookie，也不讓服務自己決定 CORS（CORS 由平台的 middleware 負責）
_RESPONSE_DROP_PREFIXES = ("access-control-",)
_RESPONSE_DROP = _HOP_BY_HOP | {"set-cookie"}


ProxyEnvironment = Literal["test", "production"]


@dataclass(frozen=True)
class ServiceTarget:
    base_url: str
    kind: str | None


# ---- 權限 ----


async def resolve_proxy_access(
    session: AsyncSession, current: CurrentUser, app_code: str
) -> ApplicationAccess:
    """可見、未封存、而且是專案成員；不符合時丟 AppError（403／404）。"""
    # 和 visible_application 同一條規則先擋：沒有任何應用相關權限碼的人，連應用代碼存不存在都不能探
    if not current.has("applications.read") and not current.has("projects.read"):
        raise AppError(403, ErrorCode.FORBIDDEN, "沒有執行此操作的權限")
    application_id = await session.scalar(
        select(Application.id).where(Application.code == app_code)
    )
    if application_id is None:
        raise AppError(404, ErrorCode.NOT_FOUND, _NOT_FOUND_APP)
    access = await visible_application(session, current, application_id=application_id)
    if access.project.status == ARCHIVED:
        raise AppError(404, ErrorCode.NOT_FOUND, _NOT_FOUND_APP)
    roles = await membership_roles(session, current.user.id, [access.project.id])
    if not roles:
        raise AppError(403, ErrorCode.FORBIDDEN, "只有專案成員可以使用這個應用的程式碼服務")
    return access


async def resolve_production_proxy_access(
    session: AsyncSession, current: CurrentUser, app_code: str
) -> Application:
    """正式環境：應用存在、已發布、Project 未封存，而且使用者有應用角色（403／404／503）。"""
    row = (
        await session.execute(
            select(Application, Project.status)
            .join(Project, Project.id == Application.project_id)
            .where(Application.code == app_code)
        )
    ).first()
    if row is None or row[1] == ARCHIVED:
        raise AppError(404, ErrorCode.NOT_FOUND, _NOT_FOUND_APP)
    application: Application = row[0]
    if application.current_version_id is None:
        raise _not_deployed("production")
    version = await session.get(AppVersion, application.current_version_id)
    if version is None:
        raise _not_deployed("production")
    conn = await session.connection()
    roles = await resolve_app_roles(
        conn, application_id=application.id, user_id=current.user.id, dsl=load_dsl(version.dsl)
    )
    if not roles:
        raise AppError(403, ErrorCode.APP_ACCESS_DENIED, "你沒有這個應用的使用權限")
    return application


# ---- 位址 ----


def _not_deployed(environment: ProxyEnvironment = "test") -> AppError:
    where = "正式環境" if environment == "production" else "測試環境"
    return AppError(503, ErrorCode.SERVICE_NOT_DEPLOYED, f"這個應用的程式碼服務還沒有部署到{where}")


def _valid_base_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value)
        _ = parts.port  # 非法 port 會丟 ValueError
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    if parts.query or parts.fragment:
        return None
    return value


async def resolve_service_target(
    session: AsyncSession,
    application: Application,
    service: str,
    environment: ProxyEnvironment = "test",
) -> ServiceTarget:
    if not SERVICE_NAME_PATTERN.fullmatch(service):
        raise AppError(404, ErrorCode.NOT_FOUND, _NOT_FOUND_SERVICE)
    version_id = (
        application.current_version_id
        if environment == "production"
        else application.test_version_id
    )
    if version_id is None:
        raise _not_deployed(environment)
    deployment = await session.scalar(
        select(Deployment)
        .where(
            Deployment.application_id == application.id,
            Deployment.environment == environment,
            Deployment.status == "succeeded",
            Deployment.app_version_id == version_id,
        )
        .order_by(Deployment.completed_at.desc().nulls_last(), Deployment.created_at.desc())
        .limit(1)
    )
    if deployment is None:
        raise _not_deployed(environment)
    plan: Any = deployment.plan
    services: Any = plan.get("services") if isinstance(plan, dict) else None
    entry = services.get(service) if isinstance(services, dict) else None
    if not isinstance(entry, dict):
        raise _not_deployed(environment)
    base_url = _valid_base_url(entry.get("base_url"))
    if base_url is None:
        logger.warning(
            "service_proxy_invalid_plan", application_id=str(application.id), service=service
        )
        raise _not_deployed(environment)
    kind = entry.get("kind")
    return ServiceTarget(base_url=base_url, kind=kind if isinstance(kind, str) else None)


def upstream_path(path: str) -> str:
    """把代理路徑轉成送給服務的路徑（已 percent-encode）；含 `.`、`..` 段落時拒絕。"""
    segments = path.split("/")
    if any(segment in {".", ".."} for segment in segments):
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到這個路徑")
    return "/" + quote(path, safe="/:@!$&'()*+,;=-._~")


# ---- header ----


def _connection_tokens(headers: Mapping[str, str]) -> set[str]:
    return {
        token.strip().lower() for token in headers.get("connection", "").split(",") if token.strip()
    }


def build_forward_headers(
    incoming: Mapping[str, str],
    *,
    signing_key: str,
    user_id: str,
    department_id: str,
    app_code: str,
    service: str,
    request_id: str,
) -> dict[str, str]:
    """轉送給服務的 header：保留一般 header，移除憑證與偽造的 X-JB-One-*，再加上平台簽章。"""
    extra_hop = _connection_tokens(incoming)
    forwarded = {
        name: value
        for name, value in incoming.items()
        if name.lower() not in _REQUEST_DROP
        and name.lower() not in extra_hop
        and not name.lower().startswith(_REQUEST_DROP_PREFIXES)
    }
    forwarded.update(
        sign_headers(
            signing_key,
            user_id=user_id,
            department_id=department_id,
            app_code=app_code,
            service=service,
        )
    )
    forwarded["X-Request-ID"] = request_id
    return forwarded


def filter_response_headers(
    headers: Mapping[str, str] | list[tuple[str, str]],
) -> list[tuple[str, str]]:
    """服務回應要轉給呼叫者的 header：移除 hop-by-hop、set-cookie 與 CORS 相關 header。"""
    pairs = list(headers.items()) if isinstance(headers, Mapping) else list(headers)
    extra_hop = {
        token.strip().lower()
        for name, value in pairs
        if name.lower() == "connection"
        for token in value.split(",")
        if token.strip()
    }
    return [
        (name, value)
        for name, value in pairs
        if name.lower() not in _RESPONSE_DROP
        and name.lower() not in extra_hop
        and not name.lower().startswith(_RESPONSE_DROP_PREFIXES)
    ]


def application_user_ids(current: CurrentUser) -> tuple[str, str]:
    """簽章裡的 user id 與部門 id。"""
    user = current.user
    return str(user.id), str(user.department_id)
