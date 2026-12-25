"""事件投遞程序（#69）：把 outbox 的事件送到 n8n，也負責平台排程（#62）。

compose 服務 `event-dispatcher`：

    python -m jb_one_worker.dispatcher

- 獨立程序（不是 Celery 任務）：Agent 任務會把 worker 的名額占滿好幾分鐘，事件投遞不能排在它們後面。
- 每一輪呼叫 `OutboxDispatcher.dispatch_once()`（認領、送出、退避、告警見
  `app/services/event_delivery.py`）；這一輪拿滿一批就馬上再跑，否則等
  `AUTOMATION_DELIVERY_INTERVAL_SECONDS`。
- 多個副本可以同時跑（`FOR UPDATE SKIP LOCKED` 認領＋`locked_until` 租約、鎖順序固定），
  第一版 compose 只跑一個。程序在送一批的途中掛掉，那批事件要等租約到期（預設約 9 分鐘）才重送。
- `N8N_WEBHOOK_URL` 沒設定時不投遞，只在啟動與每 10 分鐘記一次日誌（事件留在 outbox，之後補投）。
- **平台排程**（#62）：每 `AUTOMATION_SCHEDULE_INTERVAL_SECONDS`（預設 30 秒）在投遞前呼叫
  `run_due_schedules`，為到期的排程流程發 `schedule.tick`（樂觀鎖，多副本只發一次；錯過不補發，
  見 `app/services/automation_schedule.py`）。`N8N_WEBHOOK_URL` 沒設定時排程也照跑
  （tick 留在 outbox）。
- 每一輪更新心跳檔（`DISPATCHER_HEARTBEAT_PATH`），compose healthcheck 看它多久沒更新。
- **告警寄送**（#63）：設定了 `AUTOMATION_ALERT_CONNECTION_ID` 與 `INTEGRATIONS_ENCRYPTION_KEY` 時，
  連續失敗告警除了稽核，也寄 Email／Teams 給具 `automation.manage` 的使用者
  （`app/services/automation_alerts.py`）。
- SIGTERM／SIGINT：送完手上這一筆後結束。
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import time
from pathlib import Path

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import create_engine, create_session_factory
from app.core.logging import configure_logging, get_logger
from app.services.automation_alerts import AutomationAlerter
from app.services.automation_schedule import run_due_schedules
from app.services.event_delivery import USER_AGENT, Alerter, OutboxDispatcher
from app.services.integration_crypto import build_cipher
from app.services.integration_probe import ConnectionProber
from jb_one_worker.settings import DispatcherSettings, load_dispatcher_settings

logger = get_logger(__name__)

DISABLED_LOG_INTERVAL_SECONDS = 600.0


def _touch(path: str) -> None:
    try:
        Path(path).write_text(str(time.time()), encoding="utf-8")
    except OSError:
        logger.warning("event_dispatcher_heartbeat_failed", path=path, exc_info=True)


async def _run_schedules(
    factory: async_sessionmaker[AsyncSession], settings: DispatcherSettings
) -> None:
    try:
        fired = await run_due_schedules(factory, settings)
    except Exception:
        logger.exception("automation_schedule_round_crashed")
        return
    if fired:
        logger.info("automation_schedule_ticked", count=len(fired))


def build_alerter(
    factory: async_sessionmaker[AsyncSession], settings: DispatcherSettings
) -> Alerter | None:
    """告警連線與加密金鑰都設定了才寄 Email／Teams；否則只寫稽核（回 None）。"""
    if settings.automation_alert_connection_id is None:
        return None
    cipher = build_cipher(settings)
    if cipher is None:
        logger.warning(
            "automation_alert_disabled",
            reason="設定了 AUTOMATION_ALERT_CONNECTION_ID 但沒有 INTEGRATIONS_ENCRYPTION_KEY",
        )
        return None
    return AutomationAlerter(
        factory,
        settings,
        cipher,
        ConnectionProber(settings),
        link_base=settings.link_base(settings.frontend_url),
    )


async def run(settings: DispatcherSettings, stop: asyncio.Event) -> None:
    engine = create_engine(settings.database_url)
    factory = create_session_factory(engine)
    last_disabled_log = 0.0
    schedule_due = 0.0
    try:
        async with httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT}, follow_redirects=False
        ) as client:
            dispatcher = OutboxDispatcher(
                factory, settings, client, alerter=build_alerter(factory, settings)
            )
            logger.info(
                "event_dispatcher_started",
                delivery_enabled=settings.delivery_enabled,
                interval_seconds=settings.automation_delivery_interval_seconds,
            )
            while not stop.is_set():
                if time.monotonic() >= schedule_due:
                    await _run_schedules(factory, settings)
                    schedule_due = time.monotonic() + settings.automation_schedule_interval_seconds
                full_batch = False
                try:
                    report = await dispatcher.dispatch_once()
                    if report.skipped:
                        now = time.monotonic()
                        if now - last_disabled_log >= DISABLED_LOG_INTERVAL_SECONDS:
                            logger.info(
                                "event_dispatcher_disabled",
                                reason="N8N_WEBHOOK_URL 未設定，事件留在 outbox 不投遞",
                            )
                            last_disabled_log = now
                    elif report.claimed:
                        logger.info(
                            "event_dispatch_round",
                            claimed=report.claimed,
                            delivered=report.delivered,
                            retried=report.retried,
                            failed=report.failed,
                        )
                    full_batch = report.claimed >= settings.automation_delivery_batch_size
                except Exception:
                    logger.exception("event_dispatch_round_crashed")
                _touch(settings.dispatcher_heartbeat_path)
                if full_batch:
                    continue
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        stop.wait(), settings.automation_delivery_interval_seconds
                    )
    finally:
        await engine.dispose()
        logger.info("event_dispatcher_stopped")


async def _main() -> None:
    settings = load_dispatcher_settings()
    configure_logging(settings.log_level.upper())
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await run(settings, stop)


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
