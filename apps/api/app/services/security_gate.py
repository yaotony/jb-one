"""資安掃描閘門的判定（P5-c #74）：門檻、例外、finding 寫入、版本的掃描狀態。

sandbox-worker（`jb_one_worker.builds`）在 `SandboxRunner.scan` 之後呼叫 `evaluate`：

- 嚴重度 `critical > high > medium > low`；`unknown` 一律不擋。
- 有任何**未被例外蓋掉**、嚴重度 ≥ 門檻（`security_settings.severity_threshold`，預設 high）的
  finding，該項檢查改成 `failed`；`details` 只列擋下的 finding
  （工具、規則、檔案:行、嚴重度、說明），
  修正迴圈（#53）收到的就是這些行，送模型前會再經 Gateway 遮罩。
- 例外以「應用＋工具＋規則 ID（＋套件，例外沒填套件時不比對）」比對，只看沒撤銷、沒到期的。
  命中例外的 finding 仍寫入 `security_findings`，標記 `exception_id`。
- 工具無法執行（`error`）照原樣保留：擋下建置，屬於平台問題（不交給 Agent 修）。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Application,
    AuditLog,
    CodeService,
    CodeServiceBuild,
    SecurityException,
    SecurityFinding,
    SecuritySetting,
)
from app.models.security import DEFAULT_SEVERITY_THRESHOLD
from app.services.audit import sanitize_details
from jb_one_sandbox import (
    SECURITY_CHECKS,
    SECURITY_DB_STALE,
    TRIVY_IMAGE,
    CheckResult,
    ScanFinding,
    finding_line,
)

SEVERITY_RANK: dict[str, int] = {"unknown": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
MAX_DETAIL_FINDINGS = 30
EXCEPTION_APPLIED = "security.exception.applied"


def blocks(severity: str, threshold: str) -> bool:
    """這個嚴重度在門檻下會不會擋（unknown 不擋）。"""
    return severity != "unknown" and SEVERITY_RANK.get(severity, 0) >= SEVERITY_RANK[threshold]


def exception_status(exception: SecurityException, now: datetime | None = None) -> str:
    if exception.revoked_at is not None:
        return "revoked"
    if exception.expires_at <= (now or datetime.now(UTC)):
        return "expired"
    return "active"


async def load_threshold(session: AsyncSession) -> str:
    value = await session.scalar(
        select(SecuritySetting.severity_threshold).where(SecuritySetting.id == 1)
    )
    return value or DEFAULT_SEVERITY_THRESHOLD


async def active_exceptions(
    session: AsyncSession, application_id: uuid.UUID, now: datetime | None = None
) -> list[SecurityException]:
    rows = await session.scalars(
        select(SecurityException)
        .where(
            SecurityException.application_id == application_id,
            SecurityException.revoked_at.is_(None),
            SecurityException.expires_at > (now or datetime.now(UTC)),
        )
        .order_by(SecurityException.created_at)
    )
    return list(rows.all())


def match_exception(
    finding: ScanFinding, exceptions: Iterable[SecurityException]
) -> SecurityException | None:
    for exception in exceptions:
        if exception.tool != finding.tool or exception.rule_id != finding.rule_id:
            continue
        if exception.package is not None and exception.package != finding.package:
            continue
        return exception
    return None


@dataclass(frozen=True)
class GateFinding:
    finding: ScanFinding
    exception_id: uuid.UUID | None
    blocking: bool


@dataclass
class GateOutcome:
    """閘門判定後的結果：`results` 是調整過狀態的掃描檢查（給 `_finish` 寫進 checks）。"""

    threshold: str
    results: list[CheckResult] = field(default_factory=list)
    findings: list[GateFinding] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return any(not result.passed for result in self.results)

    @property
    def errors(self) -> list[CheckResult]:
        return [result for result in self.results if result.status == "error"]

    @property
    def db_stale(self) -> CheckResult | None:
        return next((r for r in self.errors if r.error_code == SECURITY_DB_STALE), None)

    @property
    def blocking_count(self) -> int:
        return sum(1 for item in self.findings if item.blocking)

    @property
    def applied_exceptions(self) -> list[uuid.UUID]:
        seen: dict[uuid.UUID, None] = {}
        for item in self.findings:
            if item.exception_id is not None:
                seen[item.exception_id] = None
        return list(seen)


def _gate_one(
    result: CheckResult, threshold: str, exceptions: Sequence[SecurityException]
) -> tuple[CheckResult, list[GateFinding]]:
    items: list[GateFinding] = []
    for finding in result.findings:
        exception = match_exception(finding, exceptions)
        items.append(
            GateFinding(
                finding,
                exception.id if exception is not None else None,
                exception is None and blocks(finding.severity, threshold),
            )
        )
    if result.status != "passed":
        return result, items
    blocking = sorted(
        (item.finding for item in items if item.blocking),
        key=lambda f: (-SEVERITY_RANK.get(f.severity, 0), f.file or "", f.line or 0),
    )
    excepted = sum(1 for item in items if item.exception_id is not None)
    below = len(items) - len(blocking) - excepted
    extra = []
    if below:
        extra.append(f"{below} 項低於門檻")
    if excepted:
        extra.append(f"{excepted} 項已例外放行")
    suffix = f"；{'、'.join(extra)}" if extra else ""
    if blocking:
        details = [finding_line(f) for f in blocking[:MAX_DETAIL_FINDINGS]]
        if len(blocking) > MAX_DETAIL_FINDINGS:
            details.append(f"…另有 {len(blocking) - MAX_DETAIL_FINDINGS} 項未列出")
        gated = CheckResult(
            result.name,
            "failed",
            f"{len(blocking)} 項達到門檻（{threshold.upper()} 以上）{suffix}",
            tuple(details),
            result.duration_ms,
            result.findings,
        )
    else:
        summary = f"通過（{len(items)} 項發現{suffix}）" if items else "通過（沒有發現）"
        gated = CheckResult(result.name, "passed", summary, (), result.duration_ms, result.findings)
    return gated, items


def evaluate(
    results: Sequence[CheckResult], threshold: str, exceptions: Sequence[SecurityException]
) -> GateOutcome:
    """依門檻與例外判定每一項掃描（不是掃描項目的結果原樣保留）。"""
    outcome = GateOutcome(threshold)
    for result in results:
        if result.name not in SECURITY_CHECKS:
            outcome.results.append(result)
            continue
        gated, items = _gate_one(result, threshold, exceptions)
        outcome.results.append(gated)
        outcome.findings.extend(items)
    return outcome


async def evaluate_for_application(
    session: AsyncSession, application_id: uuid.UUID, results: Sequence[CheckResult]
) -> GateOutcome:
    threshold = await load_threshold(session)
    exceptions = await active_exceptions(session, application_id)
    return evaluate(results, threshold, exceptions)


def record_findings(session: AsyncSession, build_id: uuid.UUID, outcome: GateOutcome) -> int:
    """把全部 finding（含被例外蓋掉的）加進 session；呼叫端 commit。"""
    rows = [
        SecurityFinding(
            build_id=build_id,
            tool=item.finding.tool,
            rule_id=item.finding.rule_id,
            severity=item.finding.severity,
            file=item.finding.file,
            line=item.finding.line,
            package=item.finding.package,
            installed_version=item.finding.installed_version,
            fixed_version=item.finding.fixed_version,
            message=item.finding.message,
            fingerprint=item.finding.fingerprint,
            exception_id=item.exception_id,
        )
        for item in outcome.findings
    ]
    session.add_all(rows)
    return len(rows)


def exception_audit(
    build: CodeServiceBuild,
    service: CodeService,
    application: Application,
    outcome: GateOutcome,
) -> AuditLog | None:
    """這次建置有 finding 被例外放行時寫一筆稽核（系統操作，user_id 為 NULL）。"""
    applied = outcome.applied_exceptions
    if not applied:
        return None
    rules = sorted(
        {
            f"{item.finding.tool}:{item.finding.rule_id}"
            for item in outcome.findings
            if item.exception_id is not None
        }
    )
    details: dict[str, Any] = {
        "application_id": str(application.id),
        "application_code": application.code,
        "service": service.name,
        "build_id": str(build.id),
        "trigger": build.trigger,
        "exception_ids": [str(value) for value in applied],
        "rules": rules,
        "findings": sum(1 for item in outcome.findings if item.exception_id is not None),
    }
    return AuditLog(
        user_id=None,
        action=EXCEPTION_APPLIED,
        resource_type="code_service_build",
        resource_id=str(build.id),
        details=sanitize_details(details),
    )


async def release_scan_status(session: AsyncSession, build_ids: Sequence[str]) -> str:
    """合併建置（trigger=merge）的 trivy_image 結果 → 版本的 `scan_status`。

    沒有程式碼服務 → not_applicable；任一服務沒有掃描紀錄 → not_run；任一沒過 → failed。
    """
    if not build_ids:
        return "not_applicable"
    ids: list[uuid.UUID] = []
    for value in build_ids:
        try:
            ids.append(uuid.UUID(str(value)))
        except ValueError:
            return "not_run"
    rows = (
        await session.scalars(select(CodeServiceBuild).where(CodeServiceBuild.id.in_(ids)))
    ).all()
    if len(rows) != len(set(ids)):
        return "not_run"
    statuses: list[str] = []
    for build in rows:
        check = next((c for c in build.checks if c.get("name") == TRIVY_IMAGE), None)
        if check is None:
            return "not_run"
        statuses.append(str(check.get("status")))
    return "passed" if all(status == "passed" for status in statuses) else "failed"
