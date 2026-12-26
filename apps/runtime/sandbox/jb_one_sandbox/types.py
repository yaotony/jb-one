"""Sandbox runner 的輸入與輸出型別（Docker 實作與假實作共用）。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

ServiceKind = Literal["api", "page"]
CheckStatus = Literal["passed", "failed", "skipped"]

# 檢查項目（規格 10.3）：依服務種類跑對應的工具，另外兩項共同檢查在 worker 程序內執行（不需要容器）
SECRET_SCAN = "secret_scan"  # noqa: S105 - 檢查名稱，不是密碼
DOCKERFILE_USER = "dockerfile_user"
BUILD = "build"
PYTHON_TOOL_CHECKS: tuple[str, ...] = ("ruff", "mypy", "pytest")
NODE_TOOL_CHECKS: tuple[str, ...] = ("eslint", "tsc", "vitest")
COMMON_CHECKS: tuple[str, ...] = (SECRET_SCAN, DOCKERFILE_USER)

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
class CheckResult:
    """一項檢查的結果。`summary` 一句話給人看；`details` 是重點錯誤（已遮掉秘密，最多數十行）。"""

    name: str
    status: CheckStatus
    summary: str
    details: tuple[str, ...] = ()
    duration_ms: int = 0

    @property
    def passed(self) -> bool:
        return self.status != "failed"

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
