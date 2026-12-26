"""sandbox-worker 的服務 container 部署（P4-f #54）：沿用、清理、失敗時只移除新建的 container。

不需要 Docker／資料庫／Redis：container runtime 用 `FakeContainerRuntime`。
"""

from __future__ import annotations

import json
from typing import Any

from jb_one_sandbox import ContainerSpec, service_container_name, service_fingerprint
from jb_one_sandbox.containers import LABEL_APP, LABEL_CODE_SERVICE, LABEL_SERVICE
from jb_one_sandbox.testing import FakeContainerRuntime
from pydantic import SecretStr

from app.core.crypto import SecretCipher
from jb_one_worker.service_deploys import (
    ServiceDeployer,
    ServiceDeployItem,
    ServiceDeployJob,
    ServiceDeployResources,
    ServiceDeploySettings,
)

KEY = "unit-test-secrets-encryption-key-0123456789"
CODE = "demo_app"


def _resources(runtime: FakeContainerRuntime) -> ServiceDeployResources:
    settings = ServiceDeploySettings(
        redis_url="redis://127.0.0.1:1/0",
        secrets_encryption_key=SecretStr(KEY),
        code_service_network="svc-net",
    )
    return ServiceDeployResources(
        settings=settings,
        redis=None,  # type: ignore[arg-type]  # deploy 本身不碰 Redis
        cipher=SecretCipher(KEY),
        runtime=runtime,
    )


def _item(name: str, env: dict[str, str], *, ciphertext: str | None = None) -> ServiceDeployItem:
    digest = "sha256:" + name.encode().hex().ljust(64, "0")[:64]
    return ServiceDeployItem(
        name=name,
        kind="api",
        container_name=service_container_name(CODE, name, service_fingerprint(digest, env)),
        image=f"registry.test/app/{name}@{digest}",
        image_digest=digest,
        port=8000,
        health_path="/healthz",
        env_ciphertext=ciphertext or SecretCipher(KEY).encrypt(json.dumps(env)),
    )


def _job(*items: ServiceDeployItem) -> ServiceDeployJob:
    return ServiceDeployJob(
        job_id="job", deployment_id="dep", app_code=CODE, app_version_id="v", services=list(items)
    )


async def _seed(runtime: FakeContainerRuntime, name: str, service: str) -> None:
    await runtime.start(
        ContainerSpec(
            name=name,
            image="old",
            port=8000,
            network="svc-net",
            environment={},
            labels={LABEL_CODE_SERVICE: "1", LABEL_APP: CODE, LABEL_SERVICE: service},
        )
    )
    runtime.started.clear()
    runtime.calls.clear()


async def test_healthy_services_replace_old_containers_after_health_check() -> None:
    runtime = FakeContainerRuntime()
    await _seed(runtime, "jb-one-svc-000000000000000000", "report_api")
    result = await ServiceDeployer(_resources(runtime)).deploy(
        _job(_item("report_api", {"PORT": "8000"}))
    )
    assert result["status"] == "succeeded"
    [spec] = runtime.started
    # 新 container 先啟動、健康檢查通過，最後才移除舊的
    assert runtime.calls == [
        "start:report_api",
        f"health:http://{spec.name}:8000/healthz",
        "remove:jb-one-svc-000000000000000000",
    ]
    assert result["stopped"] == ["jb-one-svc-000000000000000000"]
    assert result["services"]["report_api"]["status"] == "healthy"
    assert spec.network == "svc-net" and spec.user == "10001:10001" and spec.read_only


async def test_running_container_with_same_fingerprint_is_reused() -> None:
    runtime = FakeContainerRuntime()
    item = _item("report_api", {"PORT": "8000"})
    await _seed(runtime, item.container_name, "report_api")
    result = await ServiceDeployer(_resources(runtime)).deploy(_job(item))
    assert result["status"] == "succeeded"
    assert runtime.started == [] and result["stopped"] == []
    assert result["services"]["report_api"]["status"] == "reused"


async def test_failure_removes_only_new_containers_and_keeps_old_version() -> None:
    runtime = FakeContainerRuntime(start_errors={"report_page": "pull 失敗"})
    await _seed(runtime, "jb-one-svc-111111111111111111", "report_api")
    api = _item("report_api", {"A": "1"})
    page = _item("report_page", {"B": "2"})
    extra = _item("report_extra", {"C": "3"})
    result = await ServiceDeployer(_resources(runtime)).deploy(_job(api, page, extra))
    assert result["status"] == "failed" and result["error_code"] == "SERVICE_START_FAILED"
    statuses: dict[str, Any] = {k: v["status"] for k, v in result["services"].items()}
    assert statuses == {
        "report_api": "healthy",
        "report_page": "start_failed",
        "report_extra": "not_started",
    }
    # 新建的 api container 被移除；舊版 container 留著繼續服務
    assert api.container_name in runtime.removed
    assert set(runtime.containers) == {"jb-one-svc-111111111111111111"}


async def test_unhealthy_and_unreadable_environment_fail_with_codes() -> None:
    runtime = FakeContainerRuntime(unhealthy={"report_api": "HTTP 503"})
    result = await ServiceDeployer(_resources(runtime)).deploy(
        _job(_item("report_api", {"A": "1"}))
    )
    assert result["error_code"] == "SERVICE_HEALTH_CHECK_FAILED"
    assert "HTTP 503" in result["message"] and not runtime.containers

    broken = _item("report_api", {"A": "2"}, ciphertext="not-a-valid-token")
    result = await ServiceDeployer(_resources(FakeContainerRuntime())).deploy(_job(broken))
    assert result["error_code"] == "SERVICE_SECRETS_UNREADABLE"
