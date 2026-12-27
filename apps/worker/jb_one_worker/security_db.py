"""弱點資料庫（Trivy DB）的更新（P5-c #74）：只在 ops-worker 執行（它有對外網路、可寫 `trivy-db`）。

- beat 每 `SECURITY_DB_CHECK_INTERVAL_MINUTES`（預設 60）分鐘排一次 `jb_one.security.db_refresh`
  （Celery 任務在 `security_db_tasks.py`）：距離上次下載超過 `SECURITY_DB_REFRESH_HOURS`
  （預設 24，等於每日更新）或資料庫不存在才真的下載，所以新安裝第一個小時內就會有資料庫，
  下載失敗也會在下一個小時重試。
- 下載：`trivy image --download-db-only --cache-dir <SECURITY_DB_DIR>`（list 參數、不經 shell、
  有時限）；可用 `SECURITY_DB_REPOSITORY` 指定內部鏡像。成功後寫下載時間（`jb-one-refresh.json`），
  sandbox-worker 以唯讀方式掛同一個 volume，超過 `SECURITY_DB_MAX_AGE_HOURS`（預設 72）就擋下建置。
- 失敗：寫日誌，並建立一筆 medium 異常（規則 `security_db_refresh_failed`，沿用 Phase 7 的
  incidents；同一個小時內重複失敗只算一次）。
- 手動：`make security-db-refresh`（`python -m jb_one_worker.security_db refresh`，一律下載）。

測試用 `override_security_db(settings=..., downloader=...)` 換掉設定與下載程式（不碰網路）。
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from jb_one_sandbox import trivy_db_status, write_trivy_db_marker
from pydantic import Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import ConfigurationError, DatabaseSettings
from app.core.database import create_engine, create_session_factory
from app.core.logging import get_logger
from app.services.alert_rule_catalog import SECURITY_DB_REFRESH_FAILED
from app.services.incidents import IncidentSignal, publish_events_to
from app.services.internal_incidents import report_safely
from jb_one_worker._async import run_sync
from jb_one_worker.backups.schedule import OPS_QUEUE

logger = get_logger(__name__)

SECURITY_DB_REFRESH = "jb_one.security.db_refresh"
BEAT_ENTRY = "security-db-refresh"
TRIVY_VERSION = "0.77.0"  # 與 apps/api/Dockerfile、sandbox-security.Dockerfile 一致

RefreshStatus = Literal["refreshed", "fresh", "failed", "disabled"]


class SecurityDbSettings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    security_db_refresh_enabled: bool = Field(
        default=True, description="ops-worker 是否自動更新弱點資料庫"
    )
    security_db_dir: str = Field(
        default="/data/trivy-db",
        description="Trivy DB 目錄（volume trivy-db，只有 ops-worker 可寫）",
    )
    security_db_refresh_hours: int = Field(
        default=24, ge=1, le=24 * 7, description="距離上次下載超過幾小時就重新下載"
    )
    security_db_check_interval_minutes: int = Field(
        default=60, ge=5, le=24 * 60, description="beat 檢查是否需要更新的間隔（分鐘）"
    )
    security_db_repository: str | None = Field(
        default=None, description="Trivy DB 的 OCI repository（內部鏡像）；未設定用 Trivy 預設"
    )
    security_db_timeout_seconds: int = Field(default=900, ge=60, le=7200)
    trivy_binary: str = Field(default="trivy", description="trivy 執行檔（api image 內建）")


def load_security_db_settings() -> SecurityDbSettings:
    try:
        return SecurityDbSettings()
    except ValidationError as exc:
        names = sorted({".".join(str(p) for p in e["loc"]).upper() for e in exc.errors()})
        raise ConfigurationError("弱點資料庫設定格式錯誤：" + ", ".join(names)) from None


@dataclass(frozen=True)
class DownloadResult:
    ok: bool
    message: str


Downloader = Callable[[SecurityDbSettings], DownloadResult]


def trivy_command(settings: SecurityDbSettings, binary: str | None = None) -> list[str]:
    command = [
        binary or settings.trivy_binary,
        "image",
        "--download-db-only",
        "--cache-dir",
        settings.security_db_dir,
        "--no-progress",
        "--quiet",
    ]
    if settings.security_db_repository:
        command += ["--db-repository", settings.security_db_repository]
    return command


def run_trivy_download(settings: SecurityDbSettings) -> DownloadResult:
    """執行 trivy 下載資料庫（list 參數、不經 shell、有時限）。"""
    binary = shutil.which(settings.trivy_binary)
    if binary is None:
        return DownloadResult(False, f"找不到 {settings.trivy_binary} 執行檔")
    try:
        completed = subprocess.run(  # noqa: S603 - 固定參數、不經 shell
            trivy_command(settings, binary),
            capture_output=True,
            text=True,
            timeout=settings.security_db_timeout_seconds,
            check=False,
            env={**os.environ, "HOME": "/tmp"},  # noqa: S108 - ops-worker 容器內的 tmpfs
        )
    except subprocess.TimeoutExpired:
        return DownloadResult(False, f"下載超過 {settings.security_db_timeout_seconds} 秒")
    except OSError as exc:
        return DownloadResult(False, f"無法執行 trivy（{type(exc).__name__}）")
    if completed.returncode != 0:
        tail = (completed.stderr or completed.stdout or "").strip().splitlines()[-5:]
        message = " / ".join(tail)[:500]
        return DownloadResult(False, f"trivy 結束代碼 {completed.returncode}：{message}")
    return DownloadResult(True, "下載完成")


@dataclass
class _Overrides:
    settings: SecurityDbSettings | None = None
    downloader: Downloader | None = None


_overrides = _Overrides()


@contextmanager
def override_security_db(
    *, settings: SecurityDbSettings | None = None, downloader: Downloader | None = None
) -> Iterator[None]:
    previous = _Overrides(_overrides.settings, _overrides.downloader)
    _overrides.settings, _overrides.downloader = settings, downloader
    try:
        yield
    finally:
        _overrides.settings, _overrides.downloader = previous.settings, previous.downloader


@dataclass(frozen=True)
class RefreshOutcome:
    status: RefreshStatus
    message: str
    downloaded_at: datetime | None = None


def needs_refresh(settings: SecurityDbSettings, now: datetime | None = None) -> bool:
    status = trivy_db_status(settings.security_db_dir, settings.security_db_refresh_hours, now=now)
    return not status.fresh


async def _report_failure(settings: SecurityDbSettings, message: str) -> None:
    """建立（或合併）一筆 medium 異常；失敗只記日誌。"""
    try:
        engine = create_engine(DatabaseSettings().database_url)
    except Exception:
        logger.exception("security_db_incident_report_failed")
        return
    try:
        async with create_session_factory(engine)() as session:
            outcome = await report_safely(
                session,
                IncidentSignal(
                    rule_code=SECURITY_DB_REFRESH_FAILED,
                    target="trivy-db",
                    title="弱點資料庫（Trivy DB）更新失敗",
                    summary=message,
                    severity="medium",
                    service="ops-worker",
                    occurrence_key=datetime.now(UTC).strftime("%Y-%m-%dT%H"),
                    details={"error": message, "directory": settings.security_db_dir},
                ),
            )
            await session.commit()
        if outcome is not None:
            try:
                await publish_events_to(os.environ.get("REDIS_URL"), outcome.events)
            except Exception:
                logger.warning("security_db_incident_publish_failed", exc_info=True)
    except Exception:
        logger.exception("security_db_incident_report_failed")
    finally:
        await engine.dispose()


async def refresh(*, force: bool = False) -> RefreshOutcome:
    """需要時下載資料庫並寫下載時間；失敗寫日誌與一筆 medium 異常。"""
    settings = _overrides.settings or load_security_db_settings()
    if not settings.security_db_refresh_enabled and not force:
        return RefreshOutcome("disabled", "SECURITY_DB_REFRESH_ENABLED=false")
    if not force and not needs_refresh(settings):
        return RefreshOutcome("fresh", "弱點資料庫仍在更新週期內")
    downloader = _overrides.downloader or run_trivy_download
    started = time.monotonic()
    result = await asyncio.to_thread(downloader, settings)
    if result.ok:
        moment = datetime.now(UTC)
        try:
            await asyncio.to_thread(
                write_trivy_db_marker,
                settings.security_db_dir,
                moment,
                {"trivy_version": TRIVY_VERSION, "repository": settings.security_db_repository},
            )
        except OSError as exc:
            result = DownloadResult(False, f"寫入下載時間失敗（{type(exc).__name__}）")
        else:
            logger.info(
                "security_db_refreshed",
                directory=settings.security_db_dir,
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            return RefreshOutcome("refreshed", result.message, moment)
    logger.error("security_db_refresh_failed", reason=result.message)
    await _report_failure(settings, result.message)
    return RefreshOutcome("failed", result.message)


def security_db_celery_settings(settings: SecurityDbSettings) -> dict[str, Any]:
    """beat 排程與路由（`create_celery_app` 讀入，與備份、異常偵測的排程合併）。"""
    schedule: dict[str, Any] = {}
    if settings.security_db_refresh_enabled:
        minutes = settings.security_db_check_interval_minutes
        schedule[BEAT_ENTRY] = {
            "task": SECURITY_DB_REFRESH,
            "schedule": timedelta(minutes=minutes),
            "options": {"queue": OPS_QUEUE, "expires": minutes * 60},
        }
    return {
        "task_routes": {"jb_one.security.*": {"queue": OPS_QUEUE}},
        "beat_schedule": schedule,
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["refresh"]:
        print("用法：python -m jb_one_worker.security_db refresh")
        return 2
    outcome = run_sync(refresh(force=True))
    print(f"{outcome.status}：{outcome.message}")
    return 0 if outcome.status == "refreshed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
