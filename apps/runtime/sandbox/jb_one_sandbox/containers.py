"""程式碼服務的測試環境 container（P4-f #54）：啟動參數、介面與 docker SDK 實作。

只有 sandbox-worker 會用到（唯一掛 Docker socket 的程序）。隔離規則（docs/SECURITY.md）：

- 非 root：一律 `user=10001:10001`（模板 Dockerfile 的 app 使用者），不採用 image 自己的 USER。
- 唯讀根檔案系統：`read_only=True`，只有 `/tmp` 是 tmpfs（nosuid、nodev、noexec、64 MB）。
- 不發布任何 port 到主機：只 expose manifest 宣告的那一個 port（平台代理在容器網路內連）。
- 網路只接 `CODE_SERVICE_NETWORK`（compose 建的 internal 網路，只有平台代理、資料庫與
  sandbox-worker 在上面；沒有對外路由）。
- `cap_drop=ALL`、`no-new-privileges`、記憶體（不給 swap）／CPU／PID 上限。
- 環境變數含秘密（DB 連線字串、簽章金鑰、應用憑證）：`ContainerSpec.environment` 不進 repr，
  也不寫進任何日誌或部署計畫。

容器名稱由 `service_container_name(應用代碼, 服務, 指紋, 環境)` 決定，指紋＝image digest＋環境變數
的雜湊（`service_fingerprint`）：只改 DSL 的版本沿用同一個 container；平台代理的 `base_url` 就是
`http://<容器名稱>:<port>`。正式環境（P5-e1 #139）的名稱是 `jb-one-svc-prod-<雜湊>`、標籤
`jb-one.environment=production`；測試環境維持 `jb-one-svc-<雜湊>`（P4-f 起的名稱不變，既有 container
照樣沿用），標籤 `jb-one.environment=test`（P5-e1 之前建立的 container 沒有這個標籤，視為 test）。

`restart(name)`（P7-h #60）：Maintenance Agent 的白名單動作「重啟不健康的程式碼服務」經
sandbox-worker 的 `ServiceDeployer.restart` 呼叫；只重啟既有的 container（同一個 image 與
環境變數），
不重建、不換版本。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

import docker
from docker.errors import APIError, DockerException, ImageNotFound, NotFound
from requests.exceptions import RequestException

from jb_one_sandbox.errors import SandboxUnavailableError

SERVICE_UID = 10001
LABEL_CODE_SERVICE = "jb-one.code-service"
LABEL_APP = "jb-one.app"
LABEL_SERVICE = "jb-one.service"
LABEL_VERSION = "jb-one.app-version-id"
LABEL_DIGEST = "jb-one.image-digest"
LABEL_ENVIRONMENT = "jb-one.environment"
TMPFS_OPTIONS = "rw,nosuid,nodev,noexec,size=64m"


class ContainerStartError(RuntimeError):
    """container 起不來（拉不到 image、建立或啟動失敗）。訊息給人看，不含環境變數。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def service_fingerprint(image_digest: str, environment: Mapping[str, str]) -> str:
    """image digest＋環境變數的指紋（環境變數只取雜湊，不外流）。

    指紋相同＝同一個 container 可以沿用：只改 DSL 的版本（image 與環境變數都沒變）不重建；
    憑證輪替或換 image 會得到新的名稱，舊的 container 在測試環境切換到新版之後才由清理工作移除。
    """
    canonical = "\n".join(f"{k}={v}" for k, v in sorted(environment.items()))
    return hashlib.sha256(f"{image_digest}\n{canonical}".encode()).hexdigest()


def service_container_name(
    app_code: str, service: str, fingerprint: str, environment: str = "test"
) -> str:
    """容器名稱（DNS label 安全：小寫英數與 -；測試 29 字、正式 34 字）。

    測試環境的雜湊輸入與 P4-f 相同（既有 container 名稱不變）；正式環境的雜湊另外包含環境，
    前綴 `jb-one-svc-prod-`，一眼看得出是正式環境，也不會和測試環境撞名。
    """
    if environment == "production":
        digest = hashlib.sha256(
            f"production/{app_code}/{service}/{fingerprint}".encode()
        ).hexdigest()
        return f"jb-one-svc-prod-{digest[:18]}"
    digest = hashlib.sha256(f"{app_code}/{service}/{fingerprint}".encode()).hexdigest()
    return f"jb-one-svc-{digest[:18]}"


def service_base_url(container_name: str, port: int) -> str:
    """平台代理連服務的位址（`deployments.plan.services[*].base_url`）。"""
    return f"http://{container_name}:{port}"


CONTAINER_NAME_PATTERN = r"^jb-one-svc-(?:prod-)?[0-9a-f]{18}$"


@dataclass(frozen=True)
class ContainerSpec:
    """一個服務 container 的啟動參數（Docker 實作與假實作共用，測試對它斷言）。"""

    name: str
    image: str
    port: int
    network: str
    environment: Mapping[str, str] = field(repr=False)
    labels: Mapping[str, str] = field(default_factory=dict)
    user: str = f"{SERVICE_UID}:{SERVICE_UID}"
    read_only: bool = True
    tmpfs: Mapping[str, str] = field(default_factory=lambda: {"/tmp": TMPFS_OPTIONS})  # noqa: S108
    cap_drop: tuple[str, ...] = ("ALL",)
    security_opt: tuple[str, ...] = ("no-new-privileges:true",)
    memory_bytes: int = 512 * 1024 * 1024
    nano_cpus: int = 1_000_000_000
    pids_limit: int = 256

    @property
    def exposed_ports(self) -> tuple[int, ...]:
        """只 expose manifest 宣告的 port。

        不發布到主機：Docker 實作的 `port_bindings` 固定為空。
        """
        return (self.port,)


@dataclass(frozen=True)
class ServiceContainer:
    name: str
    labels: Mapping[str, str]
    running: bool


@dataclass(frozen=True)
class HealthResult:
    ok: bool
    detail: str


@runtime_checkable
class ContainerRuntime(Protocol):
    async def list_containers(self, labels: Mapping[str, str]) -> list[ServiceContainer]:
        """列出帶有這些標籤（全部符合）的服務 container（含已停止的）。"""
        ...

    async def start(self, spec: ContainerSpec) -> None:
        """拉 image（本機沒有時）、建立並啟動；失敗丟 `ContainerStartError`。"""
        ...

    async def remove(self, name: str) -> None:
        """停止並移除（不存在不算錯）。"""
        ...

    async def restart(self, name: str) -> None:
        """重啟既有的 container（已停止的會啟動）；不存在或失敗丟 `ContainerStartError`。"""
        ...

    async def check_health(self, url: str, timeout_seconds: float) -> HealthResult:
        """在時限內輪詢 `url`，回 2xx 就算健康。"""
        ...


ContainerRuntimeFactory = Callable[[], ContainerRuntime]


def _http_ok(url: str, timeout: float) -> tuple[bool, str]:
    if not url.startswith("http://"):
        return False, "健康檢查網址格式不正確"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - 只允許 http://
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, f"連不上（{type(exc).__name__}）"
    return 200 <= status < 300, f"HTTP {status}"


class DockerContainerRuntime:
    """docker SDK 實作；health check 從 sandbox-worker 直接連容器網路內的位址。"""

    def __init__(
        self,
        client_factory: Callable[[], docker.DockerClient] | None = None,
        *,
        poll_seconds: float = 2.0,
    ) -> None:
        self._client_factory = client_factory or (lambda: docker.from_env(timeout=120))
        self._client: docker.DockerClient | None = None
        self._poll = poll_seconds

    def _docker(self) -> docker.DockerClient:
        if self._client is None:
            try:
                self._client = self._client_factory()
                self._client.ping()
            except DockerException as exc:
                self._client = None
                raise SandboxUnavailableError(
                    f"連不上 Docker daemon（{type(exc).__name__}），"
                    "請確認 sandbox-worker 掛了 Docker socket"
                ) from None
        return self._client

    async def list_containers(self, labels: Mapping[str, str]) -> list[ServiceContainer]:
        def run() -> list[ServiceContainer]:
            filters: dict[str, str | list[str] | bool] = {
                "label": [f"{k}={v}" for k, v in labels.items()]
            }
            found = self._docker().containers.list(all=True, filters=filters)
            return [
                ServiceContainer(str(c.name), dict(c.labels or {}), c.status == "running")
                for c in found
            ]

        return await asyncio.to_thread(run)

    async def start(self, spec: ContainerSpec) -> None:
        await asyncio.to_thread(self._start, spec)

    def _start(self, spec: ContainerSpec) -> None:
        client = self._docker()
        try:
            try:
                client.images.get(spec.image)
            except ImageNotFound:
                client.images.pull(spec.image)
            api = client.api
            host_config = api.create_host_config(
                read_only=spec.read_only,
                tmpfs=dict(spec.tmpfs),
                cap_drop=list(spec.cap_drop),
                security_opt=list(spec.security_opt),
                mem_limit=spec.memory_bytes,
                memswap_limit=spec.memory_bytes,
                nano_cpus=spec.nano_cpus,
                pids_limit=spec.pids_limit,
                # 使用者自訂網路：容器名稱就是網路內的主機名稱，不另外接其他網路
                network_mode=spec.network,
                port_bindings={},  # 不發布到主機
                restart_policy={"Name": "unless-stopped"},
            )
            created = api.create_container(
                spec.image,
                name=spec.name,
                user=spec.user,
                environment=dict(spec.environment),
                labels=dict(spec.labels),
                ports=list(spec.exposed_ports),
                host_config=host_config,
            )
            api.start(created["Id"])
        except (APIError, DockerException, RequestException) as exc:
            with contextlib.suppress(Exception):
                client.containers.get(spec.name).remove(force=True, v=True)
            raise ContainerStartError(f"container 啟動失敗（{type(exc).__name__}）") from None

    async def remove(self, name: str) -> None:
        def run() -> None:
            try:
                self._docker().containers.get(name).remove(force=True, v=True)
            except (NotFound, APIError):
                return

        await asyncio.to_thread(run)

    async def restart(self, name: str) -> None:
        def run() -> None:
            try:
                self._docker().containers.get(name).restart(timeout=10)
            except NotFound:
                raise ContainerStartError("container 不存在") from None
            except (APIError, DockerException, RequestException) as exc:
                raise ContainerStartError(f"container 重啟失敗（{type(exc).__name__}）") from None

        await asyncio.to_thread(run)

    async def check_health(self, url: str, timeout_seconds: float) -> HealthResult:
        deadline = time.monotonic() + timeout_seconds
        detail = "沒有回應"
        while True:
            ok, detail = await asyncio.to_thread(_http_ok, url, min(5.0, timeout_seconds))
            if ok:
                return HealthResult(True, detail)
            if time.monotonic() >= deadline:
                return HealthResult(False, f"{timeout_seconds:g} 秒內沒有通過健康檢查（{detail}）")
            await asyncio.sleep(self._poll)
