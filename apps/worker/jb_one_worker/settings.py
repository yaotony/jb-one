"""worker 的設定（環境變數）。只放 worker 需要的；AI Gateway 的設定由 `jb_one_llm` 自己讀。"""

from __future__ import annotations

from pydantic import Field, ValidationError, field_validator

from app.core.config import AiContextSettings, ConfigurationError, DatabaseSettings


class WorkerSettings(DatabaseSettings, AiContextSettings):
    redis_url: str = Field(description="Redis：Celery broker、result backend 與 SSE pub/sub")
    attachment_root: str = "/data/attachments"
    log_level: str = "INFO"
    ai_max_concurrent_tasks: int = Field(
        default=10, ge=1, description="同時執行的 AI 任務上限，超過的排隊（#29）"
    )
    task_redis_key_prefix: str = Field(
        default="jb-one:tasks", description="併發名額集合等任務狀態的 Redis key 前綴"
    )

    @field_validator("redis_url")
    @classmethod
    def _require_redis_scheme(cls, value: str) -> str:
        if not value.startswith(("redis://", "rediss://")):
            raise ValueError("必須以 redis:// 或 rediss:// 開頭")
        return value


def load_worker_settings() -> WorkerSettings:
    try:
        return WorkerSettings()
    except ValidationError as exc:
        names = sorted({".".join(str(p) for p in e["loc"]).upper() for e in exc.errors()})
        raise ConfigurationError("worker 設定缺少或格式錯誤：" + ", ".join(names)) from None
