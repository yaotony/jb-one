"""sandbox-worker 的服務 container 部署與清理（P4-f #54）。

不需要 Docker／資料庫：container runtime 用 `FakeContainerRuntime`，Redis 用記憶體版。
- 啟動成功不移除舊版；舊版在部署成功、測試環境切換後由清理工作移除。
- 失敗或例外時只移除這次新建的 container。
- 世代（同應用更新的部署）與期限：舊的工作放棄，不動任何 container。
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from jb_one_sandbox import ContainerSpec, HealthResult, service_container_name, service_fingerprint
from jb_one_sandbox.containers import (
    LABEL_APP,
    LABEL_CODE_SERVICE,
    LABEL_ENVIRONMENT,
    LABEL_SERVICE,
)
from jb_one_sandbox.testing import FakeContainerRuntime
from pydantic import SecretStr, ValidationError

from app.core.crypto import SecretCipher
from jb_one_worker.service_deploys import (
    ServiceCleanupJob,
    ServiceDeployer,
    ServiceDeployItem,
    ServiceDeployJob,
    ServiceDeployResources,
    ServiceDeploySettings,
    ServiceProbeJob,
    ServiceProbeTarget,
    ServiceRestartJob,
    generation_key,
)

KEY = "unit-test-secrets-encryption-key-0123456789"
CODE = "demo_app"
REGISTRY = "registry.test:5000"
PREFIX = "jb-one:service-deploys"


class MemoryRedis:
    """測試用的極簡 Redis（get／set nx ex／delete）。"""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> bool:
        if nx and key in self.data:
            return False
        self.data[key] = value
        return True

    async def delete(self, key: str) -> int:
        return int(self.data.pop(key, None) is not None)


def _resources(runtime: FakeContainerRuntime, redis: Any = None) -> ServiceDeployResources:
    settings = ServiceDeploySettings(
        redis_url="redis://127.0.0.1:1/0",
        secrets_encryption_key=SecretStr(KEY),
        code_service_network="svc-net",
        code_service_registry=REGISTRY,
    )
    return ServiceDeployResources(
        settings=settings, redis=redis, cipher=SecretCipher(KEY), runtime=runtime
    )


def _item(
    name: str, env: dict[str, str], *, ciphertext: str | None = None, registry: str = REGISTRY
) -> ServiceDeployItem:
    digest = "sha256:" + name.encode().hex().ljust(64, "0")[:64]
    return ServiceDeployItem(
        name=name,
        kind="api",
        container_name=service_container_name(CODE, name, service_fingerprint(digest, env)),
        image=f"{registry}/apps/{name}@{digest}",
        image_digest=digest,
        port=8000,
        health_path="/healthz",
        env_ciphertext=ciphertext or SecretCipher(KEY).encrypt(json.dumps(env)),
    )


def _job(
    *items: ServiceDeployItem, deployment: str = "dep", deadline: float | None = None
) -> ServiceDeployJob:
    return ServiceDeployJob(
        job_id="job",
        deployment_id=deployment,
        app_code=CODE,
        app_version_id="v",
        deadline=deadline if deadline is not None else time.time() + 60,
        services=list(items),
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


OLD = "jb-one-svc-000000000000000000"


async def test_deploy_keeps_old_version_and_cleanup_removes_it_afterwards() -> None:
    runtime = FakeContainerRuntime()
    await _seed(runtime, OLD, "report_api")
    deployer = ServiceDeployer(_resources(runtime))
    result = await deployer.deploy(_job(_item("report_api", {"PORT": "8000"})))
    assert result["status"] == "succeeded"
    [spec] = runtime.started
    assert runtime.calls == ["start:report_api", f"health:http://{spec.name}:8000/healthz"]
    assert OLD in runtime.containers  # 部署本身不停舊版
    assert result["services"]["report_api"]["status"] == "healthy"
    assert spec.network == "svc-net" and spec.user == "10001:10001" and spec.read_only

    removed = await deployer.cleanup(
        ServiceCleanupJob(deployment_id="dep", app_code=CODE, keep=[spec.name])
    )
    assert removed == [OLD] and set(runtime.containers) == {spec.name}


async def test_running_container_with_same_fingerprint_is_reused() -> None:
    runtime = FakeContainerRuntime()
    item = _item("report_api", {"PORT": "8000"})
    await _seed(runtime, item.container_name, "report_api")
    result = await ServiceDeployer(_resources(runtime)).deploy(_job(item))
    assert result["status"] == "succeeded" and runtime.started == []
    assert result["services"]["report_api"]["status"] == "reused"


async def test_failure_removes_only_new_containers_and_keeps_old_version() -> None:
    runtime = FakeContainerRuntime(start_errors={"report_page": "pull 失敗"})
    await _seed(runtime, OLD, "report_api")
    api, page, extra = (
        _item("report_api", {"A": "1"}),
        _item("report_page", {"B": "2"}),
        _item("report_extra", {"C": "3"}),
    )
    result = await ServiceDeployer(_resources(runtime)).deploy(_job(api, page, extra))
    assert result["status"] == "failed" and result["error_code"] == "SERVICE_START_FAILED"
    statuses = {k: v["status"] for k, v in result["services"].items()}
    assert statuses == {
        "report_api": "healthy",
        "report_page": "start_failed",
        "report_extra": "not_started",
    }
    assert api.container_name in runtime.removed and set(runtime.containers) == {OLD}


async def test_unexpected_error_still_removes_new_containers() -> None:
    class Exploding(FakeContainerRuntime):
        async def check_health(self, url: str, timeout_seconds: float) -> HealthResult:
            raise RuntimeError("docker 斷線")

    runtime = Exploding()
    await _seed(runtime, OLD, "report_api")
    item = _item("report_api", {"A": "1"})
    with pytest.raises(RuntimeError):
        await ServiceDeployer(_resources(runtime)).deploy(_job(item))
    assert set(runtime.containers) == {OLD} and item.container_name in runtime.removed


async def test_unhealthy_unreadable_env_and_foreign_image_fail_with_codes() -> None:
    runtime = FakeContainerRuntime(unhealthy={"report_api": "HTTP 503"})
    result = await ServiceDeployer(_resources(runtime)).deploy(
        _job(_item("report_api", {"A": "1"}))
    )
    assert result["error_code"] == "SERVICE_HEALTH_CHECK_FAILED"
    assert "HTTP 503" in result["message"] and not runtime.containers

    broken = _item("report_api", {"A": "2"}, ciphertext="not-a-valid-token")
    result = await ServiceDeployer(_resources(FakeContainerRuntime())).deploy(_job(broken))
    assert result["error_code"] == "SERVICE_SECRETS_UNREADABLE"

    foreign = _item("report_api", {"A": "3"}, registry="docker.io")
    clean = FakeContainerRuntime()
    result = await ServiceDeployer(_resources(clean)).deploy(_job(foreign))
    assert result["error_code"] == "SERVICE_IMAGE_REJECTED" and clean.started == []

    # image 一定要以 digest 鎖定，而且與 image_digest 一致
    with pytest.raises(ValidationError):
        ServiceDeployItem(**{**foreign.model_dump(), "image": f"{REGISTRY}/apps/x:latest"})


async def test_stale_jobs_do_nothing_when_superseded_or_expired() -> None:
    runtime = FakeContainerRuntime()
    await _seed(runtime, OLD, "report_api")
    redis = MemoryRedis()
    deployer = ServiceDeployer(_resources(runtime, redis))

    # 逾時：部署步驟已經不等了
    expired = await deployer.deploy(_job(_item("report_api", {"A": "1"}), deadline=time.time() - 1))
    assert expired["error_code"] == "SERVICE_DEPLOY_EXPIRED" and runtime.started == []

    # 世代：同應用已經派出更新的部署（例如自動退回）→ 舊工作不啟動、舊清理不移除
    await redis.set(generation_key(PREFIX, CODE), "newer")
    stale = await deployer.deploy(_job(_item("report_api", {"A": "1"}), deployment="old"))
    assert stale["error_code"] == "SERVICE_DEPLOY_SUPERSEDED" and runtime.started == []
    assert (
        await deployer.cleanup(ServiceCleanupJob(deployment_id="old", app_code=CODE, keep=[])) == []
    )
    assert OLD in runtime.containers

    # 最新的那一筆照常；鎖在結束後釋放
    fresh = await deployer.deploy(_job(_item("report_api", {"A": "1"}), deployment="newer"))
    assert fresh["status"] == "succeeded"
    assert not [k for k in redis.data if ":lock:" in k]


# ---- 正式環境（P5-e1 #139）----


async def _seed_env(runtime: FakeContainerRuntime, name: str, environment: str | None) -> None:
    labels = {LABEL_CODE_SERVICE: "1", LABEL_APP: CODE, LABEL_SERVICE: "report_api"}
    if environment is not None:
        labels[LABEL_ENVIRONMENT] = environment
    await runtime.start(
        ContainerSpec(
            name=name, image="old", port=8000, network="svc-net", environment={}, labels=labels
        )
    )
    runtime.started.clear()
    runtime.calls.clear()


def test_container_names_differ_by_environment_and_test_names_are_unchanged() -> None:
    fingerprint = service_fingerprint("sha256:" + "a" * 64, {"PORT": "8000"})
    test_name = service_container_name(CODE, "report_api", fingerprint)
    assert test_name == service_container_name(CODE, "report_api", fingerprint, "test")
    prod_name = service_container_name(CODE, "report_api", fingerprint, "production")
    assert prod_name.startswith("jb-one-svc-prod-") and test_name.startswith("jb-one-svc-")
    assert prod_name != test_name and not test_name.startswith("jb-one-svc-prod-")
    # 兩種名稱都通過工作模型的格式檢查
    ServiceDeployItem.model_validate({**_item("x", {}).model_dump(), "container_name": prod_name})


async def test_production_job_labels_environment_and_cleanup_only_touches_same_environment() -> (
    None
):
    runtime = FakeContainerRuntime()
    await _seed_env(runtime, "jb-one-svc-111111111111111111", "test")
    await _seed_env(runtime, "jb-one-svc-222222222222222222", None)  # P5-e1 之前的測試環境
    await _seed_env(runtime, "jb-one-svc-prod-333333333333333333", "production")
    deployer = ServiceDeployer(_resources(runtime))
    job = _job(_item("report_api", {"PORT": "8000"})).model_copy(
        update={"environment": "production"}
    )
    result = await deployer.deploy(job)
    assert result["status"] == "succeeded"
    [spec] = runtime.started
    assert spec.labels[LABEL_ENVIRONMENT] == "production"

    removed = await deployer.cleanup(
        ServiceCleanupJob(
            deployment_id="dep", app_code=CODE, keep=[spec.name], environment="production"
        )
    )
    # 只移除舊的正式容器；測試環境（含沒有標籤的舊容器）不動
    assert removed == ["jb-one-svc-prod-333333333333333333"]
    assert {
        "jb-one-svc-111111111111111111",
        "jb-one-svc-222222222222222222",
        spec.name,
    } == set(runtime.containers)
    removed = await deployer.cleanup(ServiceCleanupJob(deployment_id="dep", app_code=CODE, keep=[]))
    assert removed == ["jb-one-svc-111111111111111111", "jb-one-svc-222222222222222222"]
    assert set(runtime.containers) == {spec.name}


async def test_generation_keys_are_separate_per_environment() -> None:
    assert generation_key(PREFIX, CODE) == f"{PREFIX}:latest:{CODE}"
    assert generation_key(PREFIX, CODE, "production") == f"{PREFIX}:latest:{CODE}:production"
    redis = MemoryRedis()
    # 測試環境有更新的部署，不影響正式環境的工作
    redis.data[generation_key(PREFIX, CODE)] = "newer-test"
    redis.data[generation_key(PREFIX, CODE, "production")] = "dep"
    runtime = FakeContainerRuntime()
    job = _job(_item("report_api", {"PORT": "8000"})).model_copy(
        update={"environment": "production"}
    )
    result = await ServiceDeployer(_resources(runtime, redis)).deploy(job)
    assert result["status"] == "succeeded"


async def test_production_health_check_retries() -> None:
    class Flaky(FakeContainerRuntime):
        attempts: int = 0

        async def check_health(self, url: str, timeout_seconds: float) -> HealthResult:
            self.attempts += 1
            self.calls.append(f"health:{url}:{timeout_seconds:g}")
            return HealthResult(
                self.attempts >= 3, "HTTP 200" if self.attempts >= 3 else "HTTP 503"
            )

    runtime = Flaky()
    deployer = ServiceDeployer(_resources(runtime))
    deployer.health_retry_interval_seconds = 0
    job = _job(_item("report_api", {"PORT": "8000"})).model_copy(
        update={"environment": "production", "health_retries": 3, "health_timeout_seconds": 7}
    )
    result = await deployer.deploy(job)
    assert result["status"] == "succeeded" and runtime.attempts == 3
    assert all(call.endswith(":7") for call in runtime.calls if call.startswith("health:"))


# ---- 重啟與探測（P7-h #60）----

PROD = "jb-one-svc-prod-111111111111111111"


async def _seed_prod(runtime: FakeContainerRuntime, name: str = PROD) -> None:
    await runtime.start(
        ContainerSpec(
            name=name,
            image="img",
            port=8000,
            network="svc-net",
            environment={},
            labels={
                LABEL_CODE_SERVICE: "1",
                LABEL_APP: CODE,
                LABEL_SERVICE: "report_api",
                LABEL_ENVIRONMENT: "production",
            },
        )
    )
    runtime.started.clear()
    runtime.calls.clear()


def _restart_job(**overrides: Any) -> ServiceRestartJob:
    values: dict[str, Any] = {
        "job_id": "restart-job",
        "app_code": CODE,
        "environment": "production",
        "service": "report_api",
        "container_name": PROD,
        "port": 8000,
        "health_path": "/healthz",
        "deadline": time.time() + 60,
        "health_retries": 2,
        "health_timeout_seconds": 1,
    }
    values.update(overrides)
    return ServiceRestartJob.model_validate(values)


async def test_restart_restarts_matching_container_and_checks_health() -> None:
    runtime = FakeContainerRuntime(unhealthy={"report_api": "HTTP 503"})
    await _seed_prod(runtime)
    runtime.stop(PROD)
    result = await ServiceDeployer(_resources(runtime)).restart(_restart_job())
    assert result["status"] == "succeeded", result
    assert runtime.calls == [f"restart:{PROD}", f"health:http://{PROD}:8000/healthz"]
    assert runtime.containers[PROD].running and runtime.restarted == [PROD]
    assert result["services"]["report_api"]["status"] == "healthy"


async def test_restart_refuses_container_with_other_labels() -> None:
    runtime = FakeContainerRuntime()
    await _seed_prod(runtime)
    deployer = ServiceDeployer(_resources(runtime))
    # 環境不同（測試環境的工作不能重啟正式 container）
    result = await deployer.restart(_restart_job(environment="test"))
    assert result["status"] == "failed" and result["error_code"] == "SERVICE_CONTAINER_NOT_FOUND"
    # 服務名稱不同
    result = await deployer.restart(_restart_job(service="other_api"))
    assert result["error_code"] == "SERVICE_CONTAINER_NOT_FOUND"
    # 名稱不同（不在這個應用）
    result = await deployer.restart(
        _restart_job(container_name="jb-one-svc-prod-222222222222222222")
    )
    assert result["error_code"] == "SERVICE_CONTAINER_NOT_FOUND"
    assert runtime.restarted == []


async def test_restart_reports_failures_and_expired_jobs() -> None:
    runtime = FakeContainerRuntime(restart_errors={"report_api": "daemon error"})
    await _seed_prod(runtime)
    deployer = ServiceDeployer(_resources(runtime))
    result = await deployer.restart(_restart_job())
    assert result["error_code"] == "SERVICE_START_FAILED" and "daemon error" in result["message"]

    runtime.restart_errors.clear()
    result = await deployer.restart(_restart_job(deadline=time.time() - 1))
    assert result["error_code"] == "SERVICE_DEPLOY_EXPIRED" and runtime.restarted == []

    class AlwaysBad(FakeContainerRuntime):
        async def check_health(self, url: str, timeout_seconds: float) -> HealthResult:
            await super().check_health(url, timeout_seconds)
            return HealthResult(False, "HTTP 500")

    still_bad = AlwaysBad()
    await _seed_prod(still_bad)
    result = await ServiceDeployer(_resources(still_bad)).restart(_restart_job())
    assert result["error_code"] == "SERVICE_HEALTH_CHECK_FAILED"
    assert result["services"]["report_api"]["status"] == "unhealthy"


def test_restart_job_rejects_foreign_container_names() -> None:
    with pytest.raises(ValidationError):
        _restart_job(container_name="postgres")
    with pytest.raises(ValidationError):
        _restart_job(health_path="http://evil/")


async def test_probe_checks_each_target_once_without_touching_containers() -> None:
    runtime = FakeContainerRuntime()
    await _seed_prod(runtime)
    await _seed_prod(runtime, "jb-one-svc-prod-333333333333333333")
    runtime.stop("jb-one-svc-prod-333333333333333333")
    job = ServiceProbeJob(
        job_id="probe",
        deadline=time.time() + 30,
        timeout_seconds=1,
        targets=[
            ServiceProbeTarget(
                app_code=CODE,
                service="report_api",
                container_name=PROD,
                port=8000,
                health_path="/healthz",
            ),
            ServiceProbeTarget(
                app_code="other_app",
                service="page",
                container_name="jb-one-svc-prod-333333333333333333",
                port=3000,
                health_path="/",
            ),
        ],
    )
    result = await ServiceDeployer(_resources(runtime)).probe(job)
    assert result["status"] == "succeeded"
    assert result["results"][f"{CODE}/report_api"] == {"ok": True, "detail": "HTTP 200"}
    assert result["results"]["other_app/page"]["ok"] is False
    assert all(call.startswith("health:") for call in runtime.calls)
    expired = await ServiceDeployer(_resources(runtime)).probe(
        job.model_copy(update={"deadline": time.time() - 1})
    )
    assert expired == {"status": "expired", "results": {}}
