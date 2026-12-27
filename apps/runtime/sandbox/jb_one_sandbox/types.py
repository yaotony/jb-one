"""Sandbox runner 的輸入與輸出型別（Docker 實作與假實作共用）。"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

ServiceKind = Literal["api", "page"]
# error：工具本身無法執行（例如弱點資料庫過期），屬於平台問題；與 failed 一樣擋下建置
CheckStatus = Literal["passed", "failed", "skipped", "error"]
Severity = Literal["critical", "high", "medium", "low", "unknown"]

# 檢查項目（規格 10.3）：依服務種類跑對應的工具，另外兩項共同檢查在 worker 程序內執行（不需要容器）
SECRET_SCAN = "secret_scan"  # noqa: S105 - 檢查名稱，不是密碼
DOCKERFILE_USER = "dockerfile_user"
BUILD = "build"
PYTHON_TOOL_CHECKS: tuple[str, ...] = ("ruff", "mypy", "pytest")
NODE_TOOL_CHECKS: tuple[str, ...] = ("eslint", "tsc", "vitest")
COMMON_CHECKS: tuple[str, ...] = (SECRET_SCAN, DOCKERFILE_USER)

# 資安掃描（P5-c #74）：在既有檢查之後由 `SandboxRunner.scan` 執行（sandbox-security image，無網路）
SEMGREP = "semgrep"
TRIVY_IMAGE = "trivy_image"
GITLEAKS = "gitleaks"
SECURITY_CHECKS: tuple[str, ...] = (SEMGREP, TRIVY_IMAGE, GITLEAKS)
SEVERITIES: tuple[str, ...] = ("critical", "high", "medium", "low", "unknown")
# 弱點資料庫過期或不存在（`trivy_image` 結果為 error，擋下建置）
SECURITY_DB_STALE = "SECURITY_DB_STALE"

# 給人看的檢查名稱（畫面與 Gitea 狀態說明共用）
CHECK_LABELS: dict[str, str] = {
    BUILD: "建置 image",
    "push": "推送到內部 registry",
    SECRET_SCAN: "秘密掃描",
    DOCKERFILE_USER: "Dockerfile 非 root",
    "ruff": "Ruff（格式與 lint）",
    "mypy": "mypy（型別檢查）",
    "pytest": "pytest（測試）",
    "eslint": "ESLint",
    "tsc": "tsc --noEmit（型別檢查）",
    "vitest": "vitest（測試）",
    SEMGREP: "Semgrep（原始碼規則）",
    TRIVY_IMAGE: "Trivy（image 弱點）",
    GITLEAKS: "gitleaks（秘密掃描）",
}

LogSink = Callable[[str], None]


def tool_checks_for(kind: ServiceKind) -> tuple[str, ...]:
    return PYTHON_TOOL_CHECKS if kind == "api" else NODE_TOOL_CHECKS


def expected_checks(kind: ServiceKind) -> tuple[str, ...]:
    """一次建置會產生的檢查項目（依序）。"""
    return (*COMMON_CHECKS, *tool_checks_for(kind))


@dataclass(frozen=True)
class ServiceSpec:
    """要建置的程式碼服務。

    `directory` 是服務在應用 repo 裡的子目錄（預設同服務名稱）；`attempt` 是第幾次修正
    （假實作依它回腳本化結果）；`build_id` 只用來標記容器，方便事後清理。
    """

    name: str
    kind: ServiceKind
    directory: str = ""
    attempt: int = 1
    build_id: str = ""

    @property
    def path(self) -> str:
        return (self.directory or self.name).strip("/")


@dataclass(frozen=True)
class ScanFinding:
    """資安掃描的一筆發現（三種工具轉成同一個格式）。

    `message` 不含秘密本身（gitleaks 只留規則說明）；`fingerprint` 用來比對同一個問題。
    """

    tool: str
    rule_id: str
    severity: Severity
    message: str
    file: str | None = None
    line: int | None = None
    package: str | None = None
    installed_version: str | None = None
    fixed_version: str | None = None

    @property
    def fingerprint(self) -> str:
        parts = (
            self.tool,
            self.rule_id,
            self.file or "",
            str(self.line or ""),
            self.package or "",
            self.installed_version or "",
        )
        return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CheckResult:
    """一項檢查的結果。`summary` 一句話給人看；`details` 是重點錯誤（已遮掉秘密，最多數十行）。

    資安掃描（`scan`）另外帶 `findings`（不寫進 `checks` JSON，worker 存到 `security_findings`）；
    `error_code` 是 status=error 時的原因代碼（例如 `SECURITY_DB_STALE`）。
    """

    name: str
    status: CheckStatus
    summary: str
    details: tuple[str, ...] = ()
    duration_ms: int = 0
    findings: tuple[ScanFinding, ...] = ()
    error_code: str | None = None

    @property
    def passed(self) -> bool:
        return self.status in ("passed", "skipped")

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": CHECK_LABELS.get(self.name, self.name),
            "status": self.status,
            "summary": self.summary,
            "details": list(self.details),
            "duration_ms": self.duration_ms,
        }


@dataclass
class BuiltImage:
    """`build` 的結果。`files` 是服務目錄的原始碼（相對於服務目錄），`run_checks` 會用到。"""

    reference: str
    digest: str
    service: ServiceSpec
    commit: str
    files: Mapping[str, str] = field(default_factory=dict)
    workdir: str | None = None


@dataclass(frozen=True)
class Preview:
    """預覽容器：`url` 在平台內部網路可連，`expires_at` 後由 `stop_preview` 或清理程序移除。"""

    url: str
    handle: str
    expires_at: datetime
