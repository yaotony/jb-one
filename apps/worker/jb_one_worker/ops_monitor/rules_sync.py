"""依 `alert_rules` 產生 Prometheus rules 檔並 reload（#48）。

1. 讀全部規則 → `render_prometheus_rules`（只含啟用中的 Prometheus 規則）。
2. 內容與檔案不同才寫入（先寫暫存檔再 rename，Prometheus 不會讀到寫一半的檔案）。
3. 內容的雜湊與「上次 reload 成功」的紀錄（同目錄 `<檔名>.reloaded`）不同時呼叫 reload；
   reload 失敗（Prometheus 沒開、監控 profile 沒啟用）只記日誌，下一次定期同步會再試。

檔案寫在與 Prometheus 共用的 volume（ops-worker 可寫、Prometheus 唯讀掛在
`/etc/prometheus/generated`）。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.services.alert_rules import load_rules, prometheus_rule, render_prometheus_rules
from app.services.ops_clients import MonitoringUnavailableError, PrometheusClient

logger = get_logger(__name__)

MARKER_SUFFIX = ".reloaded"


class RulesWriter(Protocol):
    async def read(self, path: str) -> str | None:
        """讀檔；不存在回 None。"""
        ...

    async def write(self, path: str, content: str) -> None:
        """原子寫入（暫存檔＋rename）。"""
        ...


def _read(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _write(path: str, content: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.chmod(tmp, 0o644)  # Prometheus 以別的 uid 讀取
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class FileRulesWriter:
    async def read(self, path: str) -> str | None:
        return await asyncio.to_thread(_read, path)

    async def write(self, path: str, content: str) -> None:
        await asyncio.to_thread(_write, path, content)


@dataclass(frozen=True)
class SyncResult:
    changed: bool
    reloaded: bool
    rules: int
    error: str | None = None
    write_failed: bool = False

    @property
    def status(self) -> str:
        """reloaded／unchanged／reload_failed／write_failed。"""
        if self.write_failed:
            return "write_failed"
        if self.error:
            return "reload_failed"
        return "reloaded" if self.reloaded else "unchanged"


def content_digest(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


async def sync_alert_rules(
    factory: async_sessionmaker[AsyncSession],
    *,
    writer: RulesWriter,
    prometheus: PrometheusClient,
    path: str,
) -> SyncResult:
    async with factory() as session:
        rules = await load_rules(session)
    content = render_prometheus_rules(rules)
    count = sum(1 for rule in rules if prometheus_rule(rule) is not None)
    digest = content_digest(content)
    try:
        changed = await writer.read(path) != content
        if changed:
            await writer.write(path, content)
            logger.info("alert_rules_file_written", path=path, rules=count)
        reloaded_digest = await writer.read(path + MARKER_SUFFIX)
    except OSError as exc:
        # 常見原因：volume prometheus-rules 不是 ops-worker（uid 10001）建立的
        # （處理方式見 docs/OPERATIONS.md「異常紀錄與告警」）
        logger.error("alert_rules_file_write_failed", path=path, error=type(exc).__name__)
        return SyncResult(
            False, False, count, f"規則檔無法寫入（{type(exc).__name__}）", write_failed=True
        )
    if not changed and reloaded_digest == digest:
        return SyncResult(False, False, count)
    try:
        await prometheus.reload()
    except MonitoringUnavailableError as exc:
        logger.warning("alert_rules_reload_failed", error=str(exc))
        return SyncResult(changed, False, count, str(exc))
    try:
        await writer.write(path + MARKER_SUFFIX, digest)
    except OSError:
        logger.warning("alert_rules_marker_write_failed", path=path + MARKER_SUFFIX)
    logger.info("alert_rules_reloaded", rules=count)
    return SyncResult(changed, True, count)
