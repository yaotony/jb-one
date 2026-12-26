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
  `release:<service>`…）。
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from jb_one_git import GitClient
from jb_one_sandbox.errors import SandboxBuildError, SandboxUnavailableError
from jb_one_sandbox.source import fetch_service_source
from jb_one_sandbox.static_checks import static_checks
from jb_one_sandbox.types import (
    BuiltImage,
    CheckResult,
    LogSink,
    Preview,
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


ScriptKey = str | tuple[str, int]


@dataclass
class FakeSandbox:
    scripts: Mapping[ScriptKey, Script] = field(default_factory=dict)
    default: Script = field(default_factory=Script)
    calls: list[str] = field(default_factory=list)
    built: list[BuiltImage] = field(default_factory=list)
    released: list[str] = field(default_factory=list)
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

    async def release(self, image: BuiltImage) -> None:
        self._sandbox.calls.append(f"release:{image.service.name}")
        self._sandbox.released.append(image.reference)
