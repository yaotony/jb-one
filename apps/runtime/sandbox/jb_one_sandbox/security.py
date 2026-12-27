"""資安掃描的共用邏輯（P5-c #74）：工具輸出轉 finding、弱點資料庫的新鮮度、給人看的摘要行。

Docker 實作（`docker_runner.py`）與假實作（`testing.py`）共用；ops-worker 的 Trivy DB 更新
（`jb_one_worker.security_db`）用 `write_trivy_db_marker` 寫下載時間，sandbox-worker 用
`trivy_db_status` 判斷資料庫是否過期。

嚴重度統一成 `critical`／`high`／`medium`／`low`／`unknown`：

- Semgrep：`ERROR`→high、`WARNING`→medium、`INFO`→low（新版的 CRITICAL／HIGH／MEDIUM／LOW 照原樣）。
- Trivy：照原樣（`UNKNOWN`→unknown）。
- gitleaks：一律 high（只留規則說明，不存秘密本身）。
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from jb_one_sandbox.static_checks import redact_secrets
from jb_one_sandbox.types import GITLEAKS, SEMGREP, TRIVY_IMAGE, ScanFinding, Severity

WORKSPACE_PREFIX = "/workspace/"
MESSAGE_MAX = 1000
TRIVY_DB_MARKER = "jb-one-refresh.json"
TRIVY_DB_FILE = Path("db") / "trivy.db"
DB_STALE_MESSAGE = "弱點資料庫過期或不存在，請確認 ops-worker 的 security_db_refresh"

_SEMGREP_SEVERITY: dict[str, Severity] = {
    "ERROR": "high",
    "WARNING": "medium",
    "INFO": "low",
    "CRITICAL": "critical",
    "HIGH": "high",
    "MEDIUM": "medium",
    "LOW": "low",
}
_TRIVY_SEVERITY: dict[str, Severity] = {
    "CRITICAL": "critical",
    "HIGH": "high",
    "MEDIUM": "medium",
    "LOW": "low",
    "UNKNOWN": "unknown",
}


class ScanOutputError(ValueError):
    """工具輸出不是預期的 JSON（工具壞掉或版本不符）。"""


def _text(value: object, limit: int = MESSAGE_MAX) -> str:
    return redact_secrets(str(value or "").strip())[:limit]


def _path(value: object) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.startswith(WORKSPACE_PREFIX):
        text = text[len(WORKSPACE_PREFIX) :]
    return text.lstrip("/")[:500] or None


def _line(value: object) -> int | None:
    return value if isinstance(value, int) and value > 0 else None


def _load(text: str, tool: str) -> Any:
    try:
        return json.loads(text) if text.strip() else None
    except ValueError:
        raise ScanOutputError(f"{tool} 的輸出不是 JSON") from None


def parse_semgrep(text: str) -> list[ScanFinding]:
    """`semgrep scan --json` 的輸出。規則 ID 取 `check_id` 最後一段（本機規則檔會帶路徑前綴）。"""
    data = _load(text, SEMGREP)
    if data is None:
        return []
    if not isinstance(data, Mapping) or not isinstance(data.get("results"), list):
        raise ScanOutputError("semgrep 的輸出缺少 results")
    findings: list[ScanFinding] = []
    for item in data["results"]:
        if not isinstance(item, Mapping):
            continue
        raw_extra, raw_start = item.get("extra"), item.get("start")
        extra: Mapping[str, Any] = raw_extra if isinstance(raw_extra, Mapping) else {}
        start: Mapping[str, Any] = raw_start if isinstance(raw_start, Mapping) else {}
        check_id = str(item.get("check_id") or "unknown")
        findings.append(
            ScanFinding(
                tool=SEMGREP,
                rule_id=check_id.rsplit(".", 1)[-1][:200],
                severity=_SEMGREP_SEVERITY.get(str(extra.get("severity", "")).upper(), "unknown"),
                message=_text(extra.get("message")) or check_id,
                file=_path(item.get("path")),
                line=_line(start.get("line")),
            )
        )
    return findings


def parse_trivy(text: str) -> list[ScanFinding]:
    """`trivy image --format json` 的輸出（只看 Vulnerabilities）。"""
    data = _load(text, TRIVY_IMAGE)
    if data is None:
        return []
    if not isinstance(data, Mapping):
        raise ScanOutputError("trivy 的輸出不是物件")
    findings: list[ScanFinding] = []
    for result in data.get("Results") or []:
        if not isinstance(result, Mapping):
            continue
        target = result.get("Target")
        for vuln in result.get("Vulnerabilities") or []:
            if not isinstance(vuln, Mapping):
                continue
            vuln_id = str(vuln.get("VulnerabilityID") or "unknown")[:200]
            findings.append(
                ScanFinding(
                    tool=TRIVY_IMAGE,
                    rule_id=vuln_id,
                    severity=_TRIVY_SEVERITY.get(str(vuln.get("Severity", "")).upper(), "unknown"),
                    message=_text(vuln.get("Title")) or vuln_id,
                    file=_path(vuln.get("PkgPath") or target),
                    package=_text(vuln.get("PkgName"), 255) or None,
                    installed_version=_text(vuln.get("InstalledVersion"), 100) or None,
                    fixed_version=_text(vuln.get("FixedVersion"), 255) or None,
                )
            )
    return findings


def parse_gitleaks(text: str) -> list[ScanFinding]:
    """`gitleaks dir --report-format json` 的輸出；不保留 `Secret`／`Match`（只留規則說明）。"""
    data = _load(text, GITLEAKS)
    if data is None:
        return []
    if not isinstance(data, list):
        raise ScanOutputError("gitleaks 的輸出不是陣列")
    findings: list[ScanFinding] = []
    for item in data:
        if not isinstance(item, Mapping):
            continue
        rule = str(item.get("RuleID") or "unknown")[:200]
        description = _text(item.get("Description")) or rule
        findings.append(
            ScanFinding(
                tool=GITLEAKS,
                rule_id=rule,
                severity="high",
                message=f"可能的秘密：{description}",
                file=_path(item.get("File")),
                line=_line(item.get("StartLine")),
            )
        )
    return findings


PARSERS = {SEMGREP: parse_semgrep, TRIVY_IMAGE: parse_trivy, GITLEAKS: parse_gitleaks}


def finding_line(finding: ScanFinding) -> str:
    """給人看（與修正迴圈）的一行：嚴重度、工具、規則、檔案:行、說明。"""
    location = finding.file or "-"
    if finding.line:
        location += f":{finding.line}"
    message = finding.message
    if finding.package:
        version = finding.installed_version or "?"
        fix = f"，修正版本 {finding.fixed_version}" if finding.fixed_version else "，尚無修正版本"
        message = f"{message}（套件 {finding.package} {version}{fix}）"
    return f"[{finding.severity.upper()}] {finding.tool} {finding.rule_id} {location} — {message}"


def severity_counts(findings: Iterable[ScanFinding]) -> dict[str, int]:
    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0, "unknown": 0}
    for finding in findings:
        counts[finding.severity] = counts.get(finding.severity, 0) + 1
    return counts


# ---- 弱點資料庫（Trivy DB）----


@dataclass(frozen=True)
class TrivyDbStatus:
    fresh: bool
    downloaded_at: datetime | None
    message: str


def trivy_db_status(
    directory: str | Path, max_age_hours: int, *, now: datetime | None = None
) -> TrivyDbStatus:
    """讀 ops-worker 寫的下載時間（`jb-one-refresh.json`）判斷資料庫能不能用。

    資料庫檔不存在、沒有下載時間、或超過 `max_age_hours` 都算過期。
    """
    root = Path(directory)
    moment = now or datetime.now(UTC)
    try:
        marker = json.loads((root / TRIVY_DB_MARKER).read_text(encoding="utf-8"))
        downloaded = datetime.fromisoformat(str(marker["downloaded_at"]))
    except (OSError, ValueError, KeyError, TypeError):
        return TrivyDbStatus(False, None, f"{DB_STALE_MESSAGE}（沒有下載紀錄）")
    if downloaded.tzinfo is None:
        downloaded = downloaded.replace(tzinfo=UTC)
    if not (root / TRIVY_DB_FILE).is_file():
        return TrivyDbStatus(False, downloaded, f"{DB_STALE_MESSAGE}（資料庫檔不存在）")
    age = moment - downloaded
    if age > timedelta(hours=max_age_hours):
        hours = int(age.total_seconds() // 3600)
        return TrivyDbStatus(
            False,
            downloaded,
            f"{DB_STALE_MESSAGE}（上次下載 {hours} 小時前，上限 {max_age_hours} 小時）",
        )
    return TrivyDbStatus(True, downloaded, "弱點資料庫可用")


def write_trivy_db_marker(
    directory: str | Path, downloaded_at: datetime, extra: Mapping[str, Any] | None = None
) -> Path:
    """寫入下載時間（先寫暫存檔再 rename，sandbox-worker 不會讀到寫一半的檔案）。"""
    root = Path(directory)
    payload = {"downloaded_at": downloaded_at.astimezone(UTC).isoformat(), **(extra or {})}
    fd, temp = tempfile.mkstemp(dir=root, prefix=".refresh-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        os.chmod(temp, 0o644)  # mkstemp 建的是 0600；sandbox-worker 以唯讀掛載讀它
        target = root / TRIVY_DB_MARKER
        os.replace(temp, target)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    return target
