"""發布閘門與變更類型（P5-e2 #77；ADR-0008、ADR-0020）。

**閘門**（建立申請與最後核准時都檢查；不通過回 409，details 列出每一項未通過的原因）：

- `project_active`：Project 未封存。
- `not_in_production`：版本不是目前的正式版本。
- `test_version`：版本是目前的 `test_version_id`，而且應用最近一筆測試環境部署是這個版本、
  `succeeded`。
- `scan`：`scan_status` 為 `passed` 或 `not_applicable`（P5-c #74）。
- `qa`：`RELEASE_REQUIRE_QA_PASSED=true` 時 `qa_status` 為 `passed`；false 時一律通過。
- `service_migrations`：沒有自帶 migration 的程式碼服務（ADR-0020，與 P5-e1 相同的判斷；
  錯誤碼 `SERVICE_MIGRATION_UNSUPPORTED`）。
- `secrets`：正式環境的應用憑證齊全（只列名稱；錯誤碼 `SECRETS_NOT_CONFIGURED`）。

多於一項不通過時錯誤碼是 `RELEASE_GATE_FAILED`；只有一項時用那一項的錯誤碼。
同一個應用的進行中申請（`RELEASE_IN_PROGRESS`）與正式版本在核准後被改變（`RELEASE_BASE_CHANGED`，
worker 部署前檢查）不在這張表裡。

**變更類型**（建立申請時計算，`base_version_id`＝申請當時的正式版本）：

- 任何程式碼服務的 image digest 不同、或服務增減 → `code`；
- runtime 以 `environment=production` dry-run：有「擋下」（`rejected`）→ 申請直接被拒
  （409 `RELEASE_SCHEMA_BLOCKED`，details 是擋下的欄位）；有「保留」（DSL 拿掉實體、欄位、選項、
  狀態，ADR-0020 不 DROP）→ `destructive`；
- 兩者都有取 `destructive`，都沒有 `dsl_only`；
- 第一次發布（沒有正式版本）：有程式碼服務為 `code`，否則 `dsl_only`。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import Application, AppVersion, Deployment, Project
from app.schemas.common import ErrorCode
from app.services.app_secrets import missing_secrets
from app.services.project_scope import ARCHIVED
from jb_one_runtime.contracts import DEPLOYMENTS_PATH, DeployRequest, DeployResult

logger = get_logger(__name__)

DSL_ONLY = "dsl_only"
CODE = "code"
DESTRUCTIVE = "destructive"
PASSING_SCAN_STATUSES = ("passed", "not_applicable")
_SCAN_LABELS = {
    "not_run": "還沒有掃描",
    "passed": "通過",
    "failed": "沒有通過",
    "not_applicable": "沒有程式碼服務，不需要掃描",
}
_QA_LABELS = {"not_run": "還沒有執行", "running": "執行中", "passed": "通過", "failed": "沒有通過"}


# ---- 版本內容 ----


def services_with_own_migrations(services: Mapping[str, Any] | None) -> list[str]:
    """自帶 migration 的服務名稱（依名稱排序）。

    版本的 `services[*].migrations`（合併 PR 產生版本時依 repo 樹寫入）為 True 的服務；
    沒有這個欄位的 api 服務（P5-e1 之前建立的版本）無法確認，一律算進來。page 服務不能有資料表
    （服務合約的規則），所以沒有欄位時不算。正式部署（`jb_one_worker.production`）也用這個判斷。
    """
    names: list[str] = []
    for name, entry in sorted((services or {}).items()):
        if not isinstance(entry, Mapping):
            continue
        flag = entry.get("migrations")
        if flag is True or (flag is None and (entry.get("kind") or "api") == "api"):
            names.append(name)
    return names


def service_digest(entry: Any) -> str | None:
    if isinstance(entry, Mapping):
        value = entry.get("image_digest")
        return value if isinstance(value, str) else None
    return entry if isinstance(entry, str) else None


@dataclass(frozen=True)
class ServiceChange:
    name: str
    status: str  # added／removed／changed／unchanged
    from_image_digest: str | None
    to_image_digest: str | None


def service_changes(
    base: Mapping[str, Any] | None, target: Mapping[str, Any] | None
) -> list[ServiceChange]:
    """兩版程式碼服務的 image digest 比較（依名稱排序）；只看 digest，不讀 repo。"""
    before, after = base or {}, target or {}
    changes: list[ServiceChange] = []
    for name in sorted(set(before) | set(after)):
        old, new = service_digest(before.get(name)), service_digest(after.get(name))
        if name not in before:
            status = "added"
        elif name not in after:
            status = "removed"
        else:
            status = "unchanged" if old == new else "changed"
        changes.append(ServiceChange(name, status, old, new))
    return changes


def compute_change_class(
    base: AppVersion | None, target: AppVersion, dry_run: DeployResult | None
) -> str:
    """見模組說明；`dry_run` 被擋下（rejected）時由呼叫端先回 409，這裡不判斷。"""
    if base is None:
        return CODE if target.services else DSL_ONLY
    code = any(c.status != "unchanged" for c in service_changes(base.services, target.services))
    destructive = dry_run is not None and bool(dry_run.retained)
    if destructive:
        return DESTRUCTIVE
    return CODE if code else DSL_ONLY


def required_stages(change_class: str) -> list[str]:
    return ["owner"] if change_class == DSL_ONLY else ["owner", "it_admin"]


# ---- 閘門 ----


@dataclass
class GateItem:
    key: str
    label: str
    passed: bool
    message: str
    code: str | None = None
    fields: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "passed": self.passed,
            "message": self.message,
            "code": self.code,
            "fields": list(self.fields),
        }


@dataclass
class GateReport:
    items: list[GateItem]
    test_deployment: dict[str, Any] | None

    @property
    def passed(self) -> bool:
        return all(item.passed for item in self.items)

    @property
    def failures(self) -> list[GateItem]:
        return [item for item in self.items if not item.passed]

    def error(self) -> AppError:
        failures = self.failures
        codes = {item.code for item in failures}
        code: str = ErrorCode.RELEASE_GATE_FAILED
        if len(codes) == 1 and None not in codes:
            code = str(next(iter(codes)))
        return AppError(
            409,
            code,
            "發布閘門沒有通過：" + "；".join(f"{item.label}：{item.message}" for item in failures),
            details=[item.as_dict() for item in failures],
        )


async def _latest_test_deployment(
    session: AsyncSession, application_id: uuid.UUID
) -> Deployment | None:
    deployment: Deployment | None = await session.scalar(
        select(Deployment)
        .where(Deployment.application_id == application_id, Deployment.environment == "test")
        .order_by(Deployment.created_at.desc(), Deployment.id.desc())
        .limit(1)
    )
    return deployment


async def evaluate_gates(
    session: AsyncSession,
    settings: Settings,
    application: Application,
    project: Project,
    version: AppVersion,
) -> GateReport:
    """依序檢查所有閘門（不短路，畫面要列出全部結果）。"""
    items: list[GateItem] = []
    archived = project.status == ARCHIVED
    items.append(
        GateItem(
            "project_active",
            "專案狀態",
            not archived,
            "專案已封存，不能發布" if archived else "專案未封存",
        )
    )
    current = application.current_version_id == version.id
    items.append(
        GateItem(
            "not_in_production",
            "正式版本",
            not current,
            "這個版本已經是正式環境目前的版本" if current else "與目前的正式版本不同",
        )
    )

    latest = await _latest_test_deployment(session, application.id)
    test_snapshot = (
        None
        if latest is None
        else {
            "id": str(latest.id),
            "app_version_id": str(latest.app_version_id),
            "status": latest.status,
            "completed_at": latest.completed_at.isoformat() if latest.completed_at else None,
        }
    )
    if application.test_version_id != version.id:
        test_ok, test_message = False, "只能發布目前在測試環境的版本"
    elif latest is None or latest.app_version_id != version.id or latest.status != "succeeded":
        test_ok = False
        test_message = "測試環境最近一次部署不是這個版本的成功部署（可能有部署進行中或失敗）"
    else:
        test_ok, test_message = True, "目前在測試環境，最近一次部署成功"
    items.append(GateItem("test_version", "測試環境", test_ok, test_message))

    scan_ok = version.scan_status in PASSING_SCAN_STATUSES
    items.append(
        GateItem(
            "scan",
            "資安掃描",
            scan_ok,
            _SCAN_LABELS.get(version.scan_status, version.scan_status),
        )
    )

    if settings.release_require_qa_passed:
        qa_ok = version.qa_status == "passed"
        qa_message = _QA_LABELS.get(version.qa_status, version.qa_status)
    else:
        qa_ok = True
        qa_message = (
            f"未要求（RELEASE_REQUIRE_QA_PASSED=false）；目前"
            f"{_QA_LABELS.get(version.qa_status, version.qa_status)}"
        )
    items.append(GateItem("qa", "QA", qa_ok, qa_message))

    blocked = services_with_own_migrations(version.services)
    items.append(
        GateItem(
            "service_migrations",
            "服務 migration",
            not blocked,
            (
                f"服務 {'、'.join(blocked)} 自帶資料庫 migration（或版本建立時無法確認），"
                "服務 migration 機制完成前不能部署到正式環境"
            )
            if blocked
            else "沒有自帶 migration 的程式碼服務",
            code=ErrorCode.SERVICE_MIGRATION_UNSUPPORTED if blocked else None,
            fields=blocked,
        )
    )

    missing = await missing_secrets(session, application.id, version.services, "production")
    items.append(
        GateItem(
            "secrets",
            "正式環境憑證",
            not missing,
            (
                "缺少正式環境的應用憑證：" + "、".join(missing) + "（請 IT Admin 在憑證設定填寫）"
                if missing
                else "需要的正式環境憑證都已設定"
            ),
            code=ErrorCode.SECRETS_NOT_CONFIGURED if missing else None,
            fields=missing,
        )
    )
    return GateReport(items, test_snapshot)


# ---- runtime dry-run ----


def dry_run_summary(result: DeployResult) -> dict[str, Any]:
    return {
        "status": result.status,
        "is_rollback": result.is_rollback,
        "from_app_version_id": (
            str(result.from_app_version_id) if result.from_app_version_id else None
        ),
        "operations": len(result.operations),
        "blocked": [d.model_dump(mode="json") for d in result.destructive],
        "retained": [r.model_dump(mode="json") for r in result.retained],
    }


async def production_dry_run(
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None,
    application_id: uuid.UUID,
    version_id: uuid.UUID,
    *,
    request_id: str | None = None,
) -> DeployResult:
    """呼叫 runtime 內部介面，以 `environment=production`、`dry_run=True` 預覽（不套用）。

    沒設定內部密鑰 503 `RUNTIME_NOT_CONFIGURED`；連不上或回應不正確 503 `RUNTIME_UNAVAILABLE`。
    """
    secret = settings.runtime_internal_secret_value
    if secret is None:
        raise AppError(
            503,
            ErrorCode.RUNTIME_NOT_CONFIGURED,
            "尚未設定 RUNTIME_INTERNAL_SECRET，無法預覽正式環境的資料結構變更",
        )
    headers = {"Authorization": f"Bearer {secret}"}
    if request_id:
        headers["X-Request-ID"] = request_id
    body = DeployRequest(
        application_id=application_id,
        app_version_id=version_id,
        environment="production",
        dry_run=True,
    )
    try:
        async with httpx.AsyncClient(
            transport=transport,
            base_url=settings.runtime_internal_url,
            timeout=settings.runtime_request_timeout_seconds,
        ) as client:
            response = await client.post(
                DEPLOYMENTS_PATH, json=body.model_dump(mode="json"), headers=headers
            )
        if response.status_code == 200:
            return DeployResult.model_validate(response.json()["data"])
        logger.warning(
            "release_dry_run_failed",
            application_id=str(application_id),
            status_code=response.status_code,
        )
    except (httpx.HTTPError, ValueError, KeyError, TypeError, ValidationError) as exc:
        # 只記例外類別，不記 URL 或密鑰
        logger.warning(
            "release_dry_run_unreachable",
            application_id=str(application_id),
            error_type=type(exc).__name__,
        )
    raise AppError(
        503,
        ErrorCode.RUNTIME_UNAVAILABLE,
        "應用執行服務暫時無法使用，無法預覽正式環境的資料結構變更；請稍後重試",
    )


def schema_blocked_error(result: DeployResult) -> AppError:
    blocked = [d.model_dump(mode="json") for d in result.destructive]
    fields = "、".join(f"{d.entity}.{d.field}" if d.field else d.entity for d in result.destructive)
    return AppError(
        409,
        ErrorCode.RELEASE_SCHEMA_BLOCKED,
        f"正式環境會擋下這個版本的資料結構變更（{fields or '見明細'}），部署不會成功；"
        "請修改 DSL 後重新產生版本",
        details=blocked,
    )
