"""Docker Sandbox 的設定（環境變數）。只有 sandbox-worker 讀這些值。"""

from __future__ import annotations

from pydantic import Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_PYTHON_IMAGE = "jb-one/sandbox-python:3.13.18-1"
DEFAULT_NODE_IMAGE = "jb-one/sandbox-node:24.24-1"
DEFAULT_POSTGRES_IMAGE = "pgvector/pgvector:0.8.7-pg18-trixie"
# 資安掃描（P5-c #74）：Semgrep 1.146.0、Trivy 0.77.0、gitleaks 8.30.1（版本見 Dockerfile）
DEFAULT_SECURITY_IMAGE = "jb-one/sandbox-security:2026.12-1"


class SandboxConfigurationError(RuntimeError):
    """設定格式錯誤；訊息只列變數名稱，不含變數值。"""


class SandboxSettings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    # ---- base image（平台預製、鎖版本、含常用套件；見 infrastructure/docker）----
    sandbox_python_image: str = Field(
        default=DEFAULT_PYTHON_IMAGE, description="api 服務建置與檢查的 base image（固定 tag）"
    )
    sandbox_node_image: str = Field(
        default=DEFAULT_NODE_IMAGE, description="page 服務建置與檢查用的 base image（固定 tag）"
    )
    sandbox_postgres_image: str = Field(
        default=DEFAULT_POSTGRES_IMAGE, description="測試用臨時 PostgreSQL 的 image（固定 tag）"
    )
    sandbox_security_image: str = Field(
        default=DEFAULT_SECURITY_IMAGE,
        description="資安掃描（Semgrep、Trivy、gitleaks）的 image（固定 tag）",
    )
    sandbox_image_prefix: str = Field(
        default="jb-one-sandbox",
        pattern=r"^[a-z0-9][a-z0-9._/-]{0,100}$",
        description="Sandbox 建出的 image 名稱前綴（只存在本機 Docker，檢查完就刪）",
    )

    # ---- 資源上限（每個容器）----
    sandbox_cpus: float = Field(default=1.0, gt=0, le=16, description="CPU 核數上限")
    sandbox_memory_mb: int = Field(default=1024, ge=128, le=32768, description="記憶體上限（MB）")
    sandbox_pids_limit: int = Field(default=256, ge=32, le=8192, description="process 數上限")
    sandbox_build_timeout_seconds: int = Field(
        default=900, ge=30, le=7200, description="建置 image 的時限"
    )
    sandbox_check_timeout_seconds: int = Field(
        default=600, ge=30, le=7200, description="一組檢查（一個容器）的時限"
    )
    # 建置時的網路：預設 none（套件全部來自 base image 的離線快取）；
    # 只有在 base image 缺套件、owner 明確接受風險時才改成 bridge
    sandbox_build_network: str = Field(default="none", pattern=r"^(none|bridge)$")

    # ---- 來源碼上限（從 Gitea 取服務目錄時）----
    sandbox_max_source_files: int = Field(default=2000, ge=1, le=50_000)
    sandbox_max_source_bytes: int = Field(default=20 * 1024 * 1024, ge=1024)

    # ---- 預覽 ----
    sandbox_preview_network: str = Field(
        default="jb-one-sandbox-preview", description="預覽容器所在的 Docker 網路（internal）"
    )
    sandbox_preview_ttl_seconds: int = Field(default=3600, ge=60, le=24 * 3600)

    # ---- 資安掃描（P5-c #74）----
    sandbox_scan_timeout_seconds: int = Field(
        default=600, ge=30, le=7200, description="一個掃描容器的時限"
    )
    # 主機 Docker 上的 named volume（compose 的 `trivy-db`，固定名稱 jb-one-trivy-db）：
    # 啟動 trivy_image 掃描容器時以唯讀掛進去
    sandbox_trivy_db_volume: str = Field(
        default="jb-one-trivy-db", pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,100}$"
    )
    # sandbox-worker 自己唯讀掛載同一個 volume 的位置（讀下載時間判斷是否過期）
    sandbox_trivy_db_dir: str = Field(default="/data/trivy-db")
    security_db_max_age_hours: int = Field(
        default=72, ge=1, le=24 * 30, description="弱點資料庫超過幾小時沒更新就擋下建置"
    )

    sandbox_workdir: str = Field(
        default="/tmp/jb-one-sandbox",  # noqa: S108 - sandbox-worker 容器內的 tmpfs
        description="暫存來源碼的目錄（每次建置一個子目錄，結束刪除）",
    )

    @field_validator(
        "sandbox_python_image",
        "sandbox_node_image",
        "sandbox_postgres_image",
        "sandbox_security_image",
    )
    @classmethod
    def _pinned(cls, value: str) -> str:
        name, _, tag = value.rpartition(":")
        if not name or not tag or "/" in tag or tag == "latest":
            raise ValueError("必須是固定版本 tag（不可省略 tag，也不可用 latest）")
        return value

    @property
    def memory_bytes(self) -> int:
        return self.sandbox_memory_mb * 1024 * 1024

    @property
    def nano_cpus(self) -> int:
        return int(self.sandbox_cpus * 1_000_000_000)


def load_sandbox_settings() -> SandboxSettings:
    try:
        return SandboxSettings()
    except ValidationError as exc:
        names = sorted({".".join(str(p) for p in item["loc"]).upper() for item in exc.errors()})
        raise SandboxConfigurationError("Sandbox 設定格式錯誤：" + ", ".join(names)) from None
