"""Sandbox runner 介面（#40 Implementation Decisions「Docker Sandbox」）。

    # 每次建置建一個 runner；git 是只限這個 repo 的 Agent token client
    runner = factory(git, log)
    image = await runner.build(repo, commit, service)
    results = await runner.run_checks(image, service)
    await runner.release(image)           # 清掉 image 與暫存來源碼（不論成功失敗都要呼叫）

Docker 實作在 `docker_runner.py`，假實作在 `testing.py`（測試注入，CI 不連 Docker）。
秘密掃描與 Dockerfile 檢查兩種實作都在 `run_checks` 內呼叫 `static_checks.static_checks`。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, runtime_checkable

from jb_one_git import GitClient
from jb_one_sandbox.types import BuiltImage, CheckResult, LogSink, Preview, ServiceSpec


@runtime_checkable
class SandboxRunner(Protocol):
    async def build(self, repo: str, commit: str, service: ServiceSpec) -> BuiltImage:
        """取出 `commit` 的服務目錄並建 image；建不起來丟 `SandboxBuildError`。"""
        ...

    async def run_checks(self, image: BuiltImage, service: ServiceSpec) -> list[CheckResult]:
        """跑全部檢查（共同兩項＋依種類的三項工具）；回傳每一項的結果，不因單項失敗而中斷。"""
        ...

    async def start_preview(self, image: BuiltImage) -> Preview:
        """在預覽網路啟動服務，回傳平台內部可連的網址與到期時間。"""
        ...

    async def stop_preview(self, preview: Preview) -> None: ...

    async def release(self, image: BuiltImage) -> None:
        """移除這次建置留下的 image 與暫存來源碼（冪等）。"""
        ...


RunnerFactory = Callable[[GitClient, LogSink], SandboxRunner]
