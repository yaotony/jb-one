"""程式碼服務 container 的 Docker 實作（P4-f #54）：斷言實際交給 docker SDK 的參數。

用 MagicMock 取代 docker client（不需要 Docker）：非 root、唯讀、只 expose manifest port、
不發布任何 port 到主機、只接設定的網路、cap_drop ALL、no-new-privileges、資源上限。
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from docker.errors import APIError, ImageNotFound

from jb_one_sandbox import ContainerSpec, ContainerStartError, DockerContainerRuntime


def _spec(**overrides: Any) -> ContainerSpec:
    values: dict[str, Any] = {
        "name": "jb-one-svc-0123456789abcdef01",
        "image": "127.0.0.1:5001/jb-one-apps/demo/report_api@sha256:" + "a" * 64,
        "port": 8080,
        "network": "jb-one-code-services",
        "environment": {"JB_ONE_SIGNING_KEY": "k" * 64, "ERP_API_KEY": "secret-value"},
        "labels": {"jb-one.code-service": "1"},
        "memory_bytes": 256 * 1024 * 1024,
        "nano_cpus": 500_000_000,
        "pids_limit": 128,
    }
    values.update(overrides)
    return ContainerSpec(**values)


def _client() -> MagicMock:
    client = MagicMock()
    client.api.create_host_config.side_effect = lambda **kwargs: {"host_config": kwargs}
    client.api.create_container.return_value = {"Id": "container-id"}
    return client


def test_docker_runtime_passes_isolation_parameters_to_docker() -> None:
    client = _client()
    runtime = DockerContainerRuntime(lambda: client)
    spec = _spec()

    runtime._start(spec)

    host = client.api.create_host_config.call_args.kwargs
    assert host["read_only"] is True
    assert host["tmpfs"] == {"/tmp": "rw,nosuid,nodev,noexec,size=64m"}  # noqa: S108
    assert host["cap_drop"] == ["ALL"]
    assert host["security_opt"] == ["no-new-privileges:true"]
    assert host["network_mode"] == "jb-one-code-services"
    assert host["port_bindings"] == {}  # 不發布任何 port 到主機
    assert "publish_all_ports" not in host and "privileged" not in host
    assert host["mem_limit"] == host["memswap_limit"] == 256 * 1024 * 1024  # 不給 swap
    assert host["nano_cpus"] == 500_000_000 and host["pids_limit"] == 128
    assert "binds" not in host and "volumes_from" not in host  # 不掛主機目錄

    args, kwargs = client.api.create_container.call_args
    assert args == (spec.image,)
    assert kwargs["user"] == "10001:10001"  # 覆蓋 image 自帶的 USER
    assert kwargs["ports"] == [8080]  # 只 expose manifest 的 port
    assert kwargs["name"] == spec.name
    assert kwargs["environment"]["ERP_API_KEY"] == "secret-value"
    assert kwargs["host_config"] == {"host_config": host}
    client.api.start.assert_called_once_with("container-id")


def test_docker_runtime_pulls_by_digest_only_when_missing() -> None:
    client = _client()
    client.images.get.side_effect = ImageNotFound("missing")
    DockerContainerRuntime(lambda: client)._start(_spec())
    client.images.pull.assert_called_once_with(_spec().image)

    present = _client()
    DockerContainerRuntime(lambda: present)._start(_spec())
    present.images.pull.assert_not_called()


def test_docker_runtime_start_failure_cleans_up_without_leaking_environment() -> None:
    client = _client()
    client.api.start.side_effect = APIError("boom secret-value")
    with pytest.raises(ContainerStartError) as caught:
        DockerContainerRuntime(lambda: client)._start(_spec())
    assert "secret-value" not in caught.value.message
    client.containers.get.return_value.remove.assert_called_once_with(force=True, v=True)
    # 環境變數不進 repr
    assert "secret-value" not in repr(_spec()) and "JB_ONE_SIGNING_KEY" not in repr(_spec())
