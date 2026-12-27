"""資料庫備份的設定（環境變數，#46）。

api（判斷是否已有備份在跑）、worker（排程與執行）、還原演練共用；預設值與 compose、
`.env.example` 一致。這裡不含資料庫連線，worker 執行備份時另外組 `BackupSettings`
（`jb_one_worker.backups.settings`）。
"""

from __future__ import annotations

import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import ConfigurationError

_SCHEDULE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class BackupConfig(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    backup_enabled: bool = Field(
        default=True, description="是否啟用每日排程備份（手動觸發不受影響）"
    )
    backup_dir: str = Field(default="/data/backups", description="備份檔目錄（備份 volume）")
    backup_schedule: str = Field(
        default="02:30", description="每日備份時間 HH:MM（BACKUP_TIMEZONE 的當地時間）"
    )
    backup_timezone: str = Field(default="Asia/Taipei", description="排程時間的時區（IANA）")
    backup_retention_days: int = Field(
        default=14, ge=1, le=3650, description="備份檔保留天數；超過的在下一次成功備份後刪除"
    )
    backup_timeout_seconds: int = Field(
        default=3600,
        ge=60,
        le=86400,
        description="單次 pg_dump 的時間上限；排隊或執行超過這個時間的紀錄視為中斷",
    )

    # ---- Gitea（P7-h #60）：每日排程在平台資料庫備份之後打包 gitea-data／gitea-config ----
    gitea_backup_enabled: bool = Field(
        default=True, description="每日排程是否也備份 Gitea（ops-worker 唯讀掛載它的 volume）"
    )
    gitea_data_dir: str = Field(
        default="/data/gitea", description="Gitea 資料目錄（volume gitea-data，唯讀掛載）"
    )
    gitea_config_dir: str = Field(
        default="/data/gitea-config",
        description="Gitea 設定目錄（volume gitea-config，唯讀掛載；app.ini 含內部金鑰）",
    )

    # ---- 內部 registry（#159）：每日排程在平台資料庫備份之後打包 registry-data ----
    registry_backup_enabled: bool = Field(
        default=True, description="每日排程是否也備份內部 registry（程式碼服務的 image）"
    )
    registry_data_dir: str = Field(
        default="/data/registry", description="registry 儲存目錄（volume registry-data，唯讀掛載）"
    )
    registry_backup_keep: int = Field(
        default=7, ge=1, le=365, description="保留最近幾份 registry 備份"
    )

    @field_validator("backup_schedule")
    @classmethod
    def _check_schedule(cls, value: str) -> str:
        value = value.strip()
        if not _SCHEDULE.match(value):
            raise ValueError("格式必須是 HH:MM（24 小時制）")
        return value

    @field_validator("backup_timezone")
    @classmethod
    def _check_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("不是有效的 IANA 時區名稱") from None
        return value

    @property
    def schedule_hour(self) -> int:
        return int(self.backup_schedule.split(":")[0])

    @property
    def schedule_minute(self) -> int:
        return int(self.backup_schedule.split(":")[1])


def config_error(prefix: str, exc: ValidationError) -> ConfigurationError:
    """只列出有問題的環境變數名稱，不含值（與 `app.core.config` 相同做法）。"""
    names = sorted({".".join(str(p) for p in e["loc"]).upper() for e in exc.errors()})
    return ConfigurationError(prefix + ", ".join(names))


def load_backup_config() -> BackupConfig:
    try:
        return BackupConfig()
    except ValidationError as exc:
        raise config_error("備份設定格式錯誤：", exc) from None
