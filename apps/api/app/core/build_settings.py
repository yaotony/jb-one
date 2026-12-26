"""程式碼服務建置的設定（P4-c #51）。

刻意不放進 `Settings`（core/config.py）：api 只需要知道建置日誌在哪裡讀，sandbox-worker 另外讀自己的
設定（`jb_one_worker.build_runtime.BuildWorkerSettings`，繼承這個類別）。
"""

from __future__ import annotations

from pydantic import Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import ConfigurationError


class BuildLogSettings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    build_log_root: str = Field(
        default="/data/build-logs",
        description="建置日誌目錄（compose volume `build-logs`；sandbox-worker 寫、api 唯讀）",
    )
    build_log_max_bytes: int = Field(
        default=5 * 1024 * 1024, ge=4096, description="單次建置日誌上限；超過的部分不寫入"
    )
    build_log_tail_bytes: int = Field(
        default=512 * 1024, ge=1024, description="GET /builds/{id}/log 最多回傳的位元組（取結尾）"
    )


def load_build_log_settings() -> BuildLogSettings:
    try:
        return BuildLogSettings()
    except ValidationError as exc:
        names = sorted({".".join(str(p) for p in e["loc"]).upper() for e in exc.errors()})
        raise ConfigurationError("建置日誌設定格式錯誤：" + ", ".join(names)) from None
