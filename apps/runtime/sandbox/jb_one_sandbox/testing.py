"""假 Sandbox runner：依服務名稱或第幾次 attempt 回傳腳本化的結果（測試注入，CI 不連 Docker）。

    sandbox = FakeSandbox(
        scripts={
            "report_api": Script(failed_checks={"pytest": "2 個測試失敗"}),   # 這個服務每次都失敗
            ("report_api", 2): Script(),                                     # 第 2 次修正通過
        }
    )
    runner = sandbox.factory(git, log)       # 與正式的 RunnerFactory 同一個簽名

- `build` 真的透過 `GitClient`（測試用 `FakeGitClient`）取出服務目錄，所以秘密掃描與 Dockerfile
  檢查跑的是 repo 裡真正的檔案；其餘工具檢查（Ruff、pytest…）照腳本回傳。
- 查腳本的順序：`(服務名稱, attempt)` → `服務名稱` → `default`。
- `sandbox.calls` 依序記錄每次呼叫（`build:<service>`、`run_checks:<service>`、
  `scan:<service>`、`release:<service>`…）；`sandbox.scans` 記錄每次 `scan` 的（服務, 工具）。
- 資安掃描（P5-c #74）：`Script(scan_findings={"semgrep": (ScanFinding(...),)})` 腳本化每一項的
  findings，`scan_errors` 讓某一項無法執行（error），`trivy_db_stale=True` 模擬弱點資料庫過期，
  `scan_durations` 指定耗時；`release_scan_findings` 只用在合併後正式 image 的掃描
  （只跑 trivy_image）。
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from jb_one_git import GitClient
from jb_one_sandbox.containers import (
    LABEL_SERVICE,
    ContainerSpec,
    ContainerStartError,
    HealthResult,
    ServiceContainer,
)
from jb_one_sandbox.errors import SandboxBuildError, SandboxUnavailableError
from jb_one_sandbox.security import DB_STALE_MESSAGE
from jb_one_sandbox.source import fetch_service_source
from jb_one_sandbox.static_checks import static_checks
from jb_one_sandbox.types import (
    SECURITY_CHECKS,
    SECURITY_DB_STALE,
    TRIVY_IMAGE,
    BuiltImage,
    CheckResult,
    LogSink,
    Preview,
    ScanFinding,
    ServiceSpec,
    tool_checks_for,
)


@dataclass(frozen=True)
class Script:
    """一次建置的腳本。

    - `build_error`：建 image 就失敗（訊息）；`unavailable`：模擬 Docker 不可用；
      `crash`：丟非預期例外。
    - `failed_checks`：{檢查名稱: 失敗摘要}；也可以覆寫共同檢查（secret_scan、dockerfile_user）。
    - `digest`：指定 image digest（預設由服務名稱與 commit 算出）。
    """

    build_error: str | None = None
    unavailable: str | None = None
    crash: str | None = None  # 丟非預期的 RuntimeError（測 worker 的最後防線）
    failed_checks: Mapping[str, str] = field(default_factory=dict)
    digest: str | None = None
    log_lines: tuple[str, ...] = ()
    push_error: str | None = None  # 推到 registry 失敗（P4-f #54）
    # ---- 資安掃描（P5-c #74）----
    scan_findings: Mapping[str, Sequence[ScanFinding]] = field(default_factory=dict)
    # 合併後的正式 image（scan 只帶 trivy_image）改用這份；None＝同 scan_findings。
    # 模擬「feature branch 通過、合併後重建裝到有弱點的套件版本」
    release_scan_findings: Mapping[str, Sequence[ScanFinding]] | None = None
    scan_errors: Mapping[str, str] = field(default_factory=dict)  # {工具: 無法執行的原因}
    scan_durations: Mapping[str, int] = field(default_factory=dict)
    trivy_db_stale: bool = False
    scan_unavailable: str | None = None  # scan 丟 SandboxUnavailableError


ScriptKey = str | tuple[str, int]


@dataclass
class FakeSandbox:
    scripts: Mapping[ScriptKey, Script] = field(default_factory=dict)
    default: Script = field(default_factory=Script)
    calls: list[str] = field(default_factory=list)
    built: list[BuiltImage] = field(default_factory=list)
    released: list[str] = field(default_factory=list)
    pushed: list[str] = field(default_factory=list)  # push 回傳的 `repository@sha256:...`
    scans: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)  # (服務, 工具)
    previews: dict[str, Preview] = field(default_factory=dict)

    def script_for(self, service: ServiceSpec) -> Script:
        return (
            self.scripts.get((service.name, service.attempt))
            or self.scripts.get(service.name)
            or self.default
        )

    def factory(self, git: GitClient, log: LogSink) -> FakeSandboxRunner:
        return FakeSandboxRunner(self, git, log)


class FakeSandboxRunner:
    def __init__(self, sandbox: FakeSandbox, git: GitClient, log: LogSink) -> None:
        self._sandbox = sandbox
        self._git = git
        self._log = log

    async def build(self, repo: str, commit: str, service: ServiceSpec) -> BuiltImage:
        self._sandbox.calls.append(f"build:{service.name}")
        script = self._sandbox.script_for(service)
        self._log(f"[fake] 取出 {repo}@{commit[:12]} 的 {service.path}/")
        files = await fetch_service_source(self._git, repo, commit, service.path)
        for line in script.log_lines:
            self._log(line)
        if script.crash:
            raise RuntimeError(script.crash)
        if script.unavailable:
            raise SandboxUnavailableError(script.unavailable)
        if script.build_error:
            self._log(f"[fake] 建置失敗：{script.build_error}")
            raise SandboxBuildError(script.build_error, details=(script.build_error,))
        digest = script.digest or (
            "sha256:" + hashlib.sha256(f"{service.name}@{commit}".encode()).hexdigest()
        )
        image = BuiltImage(
            reference=f"fake-sandbox/{service.name}:{commit[:12]}",
            digest=digest,
            service=service,
            commit=commit,
            files=files,
        )
        self._sandbox.built.append(image)
        self._log(f"[fake] image 建置完成 {digest}")
        return image

    async def run_checks(self, image: BuiltImage, service: ServiceSpec) -> list[CheckResult]:
        self._sandbox.calls.append(f"run_checks:{service.name}")
        script = self._sandbox.script_for(service)
        results: list[CheckResult] = []
        for result in static_checks(image.files):
            override = script.failed_checks.get(result.name)
            results.append(
                CheckResult(result.name, "failed", override) if override is not None else result
            )
        for name in tool_checks_for(service.kind):
            failure = script.failed_checks.get(name)
            results.append(
                CheckResult(name, "failed", failure, (failure,), 5)
                if failure is not None
                else CheckResult(name, "passed", "通過", (), 5)
            )
        for result in results:
            self._log(f"[fake] {result.name}: {result.status}")
        return results

    async def scan(
        self,
        image: BuiltImage,
        service: ServiceSpec,
        *,
        tools: Sequence[str] = SECURITY_CHECKS,
    ) -> list[CheckResult]:
        self._sandbox.calls.append(f"scan:{service.name}")
        self._sandbox.scans.append((service.name, tuple(tools)))
        script = self._sandbox.script_for(service)
        if script.scan_unavailable:
            raise SandboxUnavailableError(script.scan_unavailable)
        results: list[CheckResult] = []
        scripted = script.scan_findings
        if tuple(tools) == (TRIVY_IMAGE,) and script.release_scan_findings is not None:
            scripted = script.release_scan_findings
        for tool in tools:
            duration = script.scan_durations.get(tool, 7)
            if tool == TRIVY_IMAGE and script.trivy_db_stale:
                results.append(
                    CheckResult(
                        tool,
                        "error",
                        DB_STALE_MESSAGE,
                        (DB_STALE_MESSAGE,),
                        duration,
                        error_code=SECURITY_DB_STALE,
                    )
                )
            elif tool in script.scan_errors:
                reason = script.scan_errors[tool]
                results.append(CheckResult(tool, "error", reason, (reason,), duration))
            else:
                findings = tuple(scripted.get(tool, ()))
                results.append(
                    CheckResult(
                        tool,
                        "passed",
                        f"掃描完成（{len(findings)} 項）",
                        (),
                        duration,
                        findings=findings,
                    )
                )
        for result in results:
            self._log(f"[fake] {result.name}: {result.status}（{len(result.findings)} 項）")
        return results

    async def start_preview(self, image: BuiltImage) -> Preview:
        self._sandbox.calls.append(f"start_preview:{image.service.name}")
        handle = f"preview-{image.service.name}-{len(self._sandbox.previews) + 1}"
        preview = Preview(
            url=f"http://{handle}.sandbox.fake:8000",
            handle=handle,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        self._sandbox.previews[handle] = preview
        return preview

    async def stop_preview(self, preview: Preview) -> None:
        self._sandbox.calls.append(f"stop_preview:{preview.handle}")
        self._sandbox.previews.pop(preview.handle, None)

    async def push(self, image: BuiltImage, repository: str) -> str:
        self._sandbox.calls.append(f"push:{image.service.name}")
        script = self._sandbox.script_for(image.service)
        if script.push_error:
            raise SandboxUnavailableError(script.push_error)
        digest = "sha256:" + hashlib.sha256(f"{repository}@{image.digest}".encode()).hexdigest()
        reference = f"{repository}@{digest}"
        self._sandbox.pushed.append(reference)
        return reference

    async def release(self, image: BuiltImage) -> None:
        self._sandbox.calls.append(f"release:{image.service.name}")
        self._sandbox.released.append(image.reference)


# ---- 程式碼服務 container（P4-f #54）----


@dataclass
class FakeContainerRuntime:
    """假的 container runtime：記錄每個 `ContainerSpec`，健康檢查依服務名稱腳本化。

        runtime = FakeContainerRuntime(unhealthy={"report_api": "HTTP 500"})
        runtime.started            # 依序啟動過的 ContainerSpec（測試對啟動參數斷言）
        runtime.containers         # 目前「存在」的 container：名稱 → ServiceContainer

    - `unhealthy`：{服務名稱: 失敗說明}，該服務的健康檢查一律失敗
      （服務名稱取自 `jb-one.service` 標籤）。
    - `start_errors`：{服務名稱: 訊息}，啟動時丟 `ContainerStartError`。
    - `restart_errors`：{服務名稱: 訊息}，重啟時丟 `ContainerStartError`（P7-h #60）。
    - `restart(name)` 會把該服務從 `unhealthy` 移除（重啟後恢復）；`stop(name)` 模擬
      container 停掉。
    - `calls`：`start:<服務>`、`remove:<名稱>`、`restart:<名稱>`、`health:<url>`。
    """

    unhealthy: dict[str, str] = field(default_factory=dict)
    start_errors: dict[str, str] = field(default_factory=dict)
    restart_errors: dict[str, str] = field(default_factory=dict)
    started: list[ContainerSpec] = field(default_factory=list)
    restarted: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    containers: dict[str, ServiceContainer] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    _services: dict[str, str] = field(default_factory=dict)  # 容器名稱 → 服務名稱

    def factory(self) -> FakeContainerRuntime:
        return self

    async def list_containers(self, labels: Mapping[str, str]) -> list[ServiceContainer]:
        return [
            c
            for c in self.containers.values()
            if all(c.labels.get(key) == value for key, value in labels.items())
        ]

    async def start(self, spec: ContainerSpec) -> None:
        service = spec.labels.get(LABEL_SERVICE, spec.name)
        self.calls.append(f"start:{service}")
        if service in self.start_errors:
            raise ContainerStartError(self.start_errors[service])
        self.started.append(spec)
        self._services[spec.name] = service
        self.containers[spec.name] = ServiceContainer(spec.name, dict(spec.labels), True)

    async def remove(self, name: str) -> None:
        self.calls.append(f"remove:{name}")
        if self.containers.pop(name, None) is not None:
            self.removed.append(name)

    async def restart(self, name: str) -> None:
        """重啟：container 要存在；`unhealthy` 裡的服務重啟後會恢復健康（模擬卡住的程序）。"""
        self.calls.append(f"restart:{name}")
        container = self.containers.get(name)
        if container is None:
            raise ContainerStartError("container 不存在")
        service = self._services.get(name, container.labels.get(LABEL_SERVICE, name))
        if service in self.restart_errors:
            raise ContainerStartError(self.restart_errors[service])
        self.restarted.append(name)
        self.unhealthy.pop(service, None)
        self.containers[name] = ServiceContainer(name, dict(container.labels), True)

    def stop(self, name: str) -> None:
        """模擬 container 停掉（故障演練）：還在、但 running=False，健康檢查失敗。"""
        container = self.containers[name]
        self.containers[name] = ServiceContainer(name, dict(container.labels), False)

    async def check_health(self, url: str, timeout_seconds: float) -> HealthResult:
        self.calls.append(f"health:{url}")
        host = url.split("://", 1)[-1].split(":", 1)[0].split("/", 1)[0]
        service = self._services.get(host)
        if host not in self.containers:
            return HealthResult(False, "container 不存在")
        if not self.containers[host].running:
            return HealthResult(False, "連不上（container 已停止）")
        if service is not None and service in self.unhealthy:
            return HealthResult(False, self.unhealthy[service])
        return HealthResult(True, "HTTP 200")
