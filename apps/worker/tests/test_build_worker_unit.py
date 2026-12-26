"""sandbox-worker 的設定與佇列（P4-c #51）。

憑證範圍、以 Agent token 連 Gitea、建置任務只進 sandbox 佇列。
"""

from __future__ import annotations

import pytest
from jb_one_git import GiteaClient
from jb_one_sandbox import SandboxUnavailableError

from app.core.config import ConfigurationError
from jb_one_worker.build_runtime import (
    BuildWorkerSettings,
    default_git_factory,
    load_build_worker_settings,
)
from jb_one_worker.build_tasks import RUN_CODE_SERVICE_BUILD
from jb_one_worker.celery_app import SANDBOX_QUEUE, TASK_QUEUE, celery_app

KEY = "unit-test-secrets-encryption-key-0123456789"


def settings(**overrides: object) -> BuildWorkerSettings:
    values: dict[str, object] = {
        "database_url": "postgresql+asyncpg://u@127.0.0.1:1/db",
        "redis_url": "redis://127.0.0.1:1/0",
        "secrets_encryption_key": KEY,
    }
    values.update(overrides)
    return BuildWorkerSettings.model_validate(values)


def test_settings_have_no_admin_or_platform_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """就算環境裡有 GITEA_ADMIN_TOKEN 等值，sandbox-worker 的設定也讀不到（沒有對應欄位）。"""
    monkeypatch.setenv("GITEA_ADMIN_TOKEN", "should-not-be-read-0123456789")
    monkeypatch.setenv("JWT_SECRET", "should-not-be-read-0123456789-abcdef")
    loaded = settings()
    fields = set(BuildWorkerSettings.model_fields)
    forbidden = {
        "gitea_admin_token",
        "jwt_secret",
        "service_signing_secret",
        "anthropic_api_key",
    }
    assert not fields & forbidden
    assert "should-not-be-read" not in repr(loaded.model_dump())


def test_settings_require_encryption_key_and_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DATABASE_URL", "REDIS_URL", "SECRETS_ENCRYPTION_KEY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ConfigurationError, match="SECRETS_ENCRYPTION_KEY"):
        load_build_worker_settings()
    with pytest.raises(ValueError):
        settings(secrets_encryption_key="short")


async def test_git_factory_uses_the_agent_token() -> None:
    make = default_git_factory(settings(gitea_url="http://gitea:3000"))
    client = make("agent-token-for-one-repo-0123456789")
    assert isinstance(client, GiteaClient)
    assert client._client.headers["Authorization"] == "token agent-token-for-one-repo-0123456789"
    await client.aclose()
    with pytest.raises(SandboxUnavailableError):
        default_git_factory(settings())("agent-token")


def test_build_task_routes_to_sandbox_queue_only() -> None:
    assert celery_app.conf.task_default_queue == TASK_QUEUE
    assert celery_app.conf.task_routes[RUN_CODE_SERVICE_BUILD] == {"queue": SANDBOX_QUEUE}
    assert SANDBOX_QUEUE != TASK_QUEUE
