"""執行備份時的設定：資料庫連線＋`BackupConfig`（環境變數）。"""

from __future__ import annotations

from pydantic import ValidationError

from app.core.backup_config import BackupConfig, config_error
from app.core.config import DatabaseSettings


class BackupSettings(DatabaseSettings, BackupConfig):
    """`DATABASE_URL`（要備份的平台庫）與 `BACKUP_*`。"""


def load_backup_settings() -> BackupSettings:
    try:
        return BackupSettings()
    except ValidationError as exc:
        raise config_error("備份設定缺少或格式錯誤：", exc) from None
