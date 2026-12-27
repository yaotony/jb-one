"""Sandbox runner 介面（#40 Implementation Decisions「Docker Sandbox」）。

    # 每次建置建一個 runner；git 是只限這個 repo 的 Agent token client
    runner = factory(git, log)
    image = await runner.build(repo, commit, service)
    results = await runner.run_checks(image, service)
    scans = await runner.scan(image, service)  # 資安掃描（P5-c #74），在既有檢查之後
    await runner.release(image)           # 清掉 image 與暫存來源碼（不論成功失敗都要呼叫）

    # 合併後的正式 image（P4-f #54）：build 之後只跑 trivy_image（P5-c #74），通過才推到 registry
    scans = await runner.scan(image, service, tools=(TRIVY_IMAGE,))
    reference = await runner.push(image, "127.0.0.1:5001/jb-one-apps/<應用>/<服務>")

Docker 實作在 `docker_runner.py`，假實作在 `testing.py`（測試注入，CI 不連 Docker）。
秘密掃描與 Dockerfile 檢查兩種實作都在 `run_checks` 內呼叫 `static_checks.static_checks`。
工具輸出轉 finding、弱點資料庫的新鮮度判斷兩種實作都用 `security.py`。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Protocol, runtime_checkable

from jb_one_git import GitClient
from jb_one_sandbox.types import (
    SECURITY_CHECKS,
    BuiltImage,
    CheckResult,
    LogSink,
    Preview,
    ServiceSpec,
)


@runtime_checkable
class SandboxRunner(Protocol):
    async def build(self, repo: str, commit: str, service: ServiceSpec) -> BuiltImage:
        """取出 `commit` 的服務目錄並建 image；建不起來丟 `SandboxBuildError`。"""
        ...

    async def run_checks(self, image: BuiltImage, service: ServiceSpec) -> list[CheckResult]:
        """跑全部檢查（共同兩項＋依種類的三項工具）；回傳每一項的結果，不因單項失敗而中斷。"""
        ...

    async def scan(
        self,
        image: BuiltImage,
        service: ServiceSpec,
        *,
        tools: Sequence[str] = SECURITY_CHECKS,
    ) -> list[CheckResult]:
        """資安掃描（P5-c #74）：`semgrep`、`gitleaks` 掃原始碼，`trivy_image` 掃剛建好的 image。

        每一項回一個 `CheckResult`，`findings` 帶全部發現。這裡**不判斷門檻與例外**
        （那是 worker 依資料庫的設定做的）：工具跑完就是 `passed`，工具無法執行是 `error`
        （弱點資料庫過期或不存在時 `error_code="SECURITY_DB_STALE"`）。不因單項失敗而中斷。
        """
        ...

    async def start_preview(self, image: BuiltImage) -> Preview:
        """在預覽網路啟動服務，回傳平台內部可連的網址與到期時間。"""
        ...

    async def stop_preview(self, preview: Preview) -> None: ...

    async def push(self, image: BuiltImage, repository: str) -> str:
        """把 image 推到內部 registry（P4-f #54：合併後的正式 image）。

        `repository` 不含 tag，例如 `127.0.0.1:5001/jb-one-apps/it_request/report_api`。
        回傳以 digest 鎖定的參照 `repository@sha256:...`（部署一律用它拉取，不用 tag）。
        registry 連不上或推送失敗丟 `SandboxUnavailableError`（平台問題，不是服務程式碼的錯）。
        """
        ...

    async def release(self, image: BuiltImage) -> None:
        """移除這次建置留下的 image 與暫存來源碼（冪等）。"""
        ...


RunnerFactory = Callable[[GitClient, LogSink], SandboxRunner]
