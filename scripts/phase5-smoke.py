#!/usr/bin/env python3
"""phase5-smoke：手動驗證 Phase 5 的三段端到端情境（P5-h #79）。**CI 不跑**，只給人手動執行。

三個情境，各自獨立，可用 `--scenario` 選（預設全部）：

  scan-gate  資安掃描閘門（P5-c #74）：建一個含已知 High 弱點的服務 image → 閘門擋下 → 新增例外 →
             放行 → 例外到期 → 再擋；另外驗證弱點資料庫過期時 `trivy_image` 是 `SECURITY_DB_STALE`。
             閘門判定用的是平台同一份程式（`app.services.security_gate.evaluate`／`match_exception`／
             `exception_status`）；例外清單放在記憶體（資料表與 API 由 pytest 驗證）。
  qa         QA（P5-b1 #75）：把 MVP 範例 DSL（`it_request`）的版本部署到測試環境、跑一次 QA，
             回報每個類型的案例數與結果，並與平台依同一份 DSL 產生的預期案例數核對。
  release    發布與回復（P5-e1 #139、P5-e2 #77）：版本 A、B 各走「發布申請 → 核准 → 正式部署」→
             人為讓版本 C 的健康檢查失敗 → 部署當下自動回復 → 手動回復到更早的版本 A。每一步核對
             `deployments`、發布申請、稽核紀錄與站內通知。

沒有旗標什麼都不做（結束碼 2）。總旗標 `JB_ONE_PHASE5_SMOKE=1` 必須設；
每個「真」的環境各用一個旗標啟用，
沒啟用的環境用**模擬**（離線）：scan-gate 用假 Sandbox 回腳本化的 finding；qa 與 release
對一個記憶體內的
假平台（`httpx.MockTransport`，實作腳本會用到的那幾個端點）執行同一份腳本程式，
所以不花錢也不需要任何服務，
就能驗證腳本、請求路徑與判定邏輯本身。`--dry-run` 一律強制離線（連總旗標都不用設）。

  JB_ONE_PHASE5_DOCKER=1       真 Docker＋離線 Trivy DB（scan-gate）。需要主機 Docker、
                               `make sandbox-images` 建好的資安掃描
                               image（`SANDBOX_SECURITY_IMAGE`）、
                               已由 ops-worker 下載好的弱點資料庫
                               volume（`SANDBOX_TRIVY_DB_VOLUME`，預設
                               `jb-one-trivy-db`，沒有就先 `make security-db-refresh`）。
  JB_ONE_PHASE5_PLATFORM=1     真平台（qa、release）：用 api 的 HTTP
  端點操作已啟動的平台（`make up`）。
                               需要 `SEED_ADMIN_EMAIL`、`SEED_ADMIN_PASSWORD`（要是這個 Project
                               的 owner，
                               申請發布時 owner 階段才會自動通過）與 `--project-id`（或
                               `PHASE5_SMOKE_PROJECT_ID`）；Project 的應用要先匯入範例 DSL：
                               qa 至少一個版本，release 至少三個版本（`make import-example-dsl
                               PROJECT_ID=<uuid>` 跑三次）。位址：`PHASE5_SMOKE_BASE_URL` →
                               `AI_SMOKE_BASE_URL` → `http://127.0.0.1:${API_HOST_PORT:-8000}`。
  JB_ONE_PHASE5_WORKER_EXEC=1  release 的「人為健康檢查失敗」那一步在 worker 容器裡執行
                               （`docker compose exec -T worker python -`；指令可用
                               `PHASE5_SMOKE_COMPOSE`
                               改，例如 `docker compose -f docker-compose.yml -f
                               docker-compose.prod.yml`）。
                               要和 PLATFORM 一起設；沒設時這一步與後面的手動回復略過（不算失敗）。

腳本**只讀環境變數**（不讀 `.env` 檔、不印密碼與金鑰）。執行前自己載入，例如：`set -a; source
../../.env; set +a`。

    cd apps/api
    # 離線：驗證腳本本身與判定邏輯（不連任何服務）
    uv run --frozen python ../../scripts/phase5-smoke.py --dry-run
    # scan-gate 用真 Docker＋Trivy DB（不需要平台）
    JB_ONE_PHASE5_SMOKE=1 JB_ONE_PHASE5_DOCKER=1 \\
        uv run --frozen python ../../scripts/phase5-smoke.py --scenario scan-gate
    # qa 與 release 用真平台
    set -a; source ../../.env; set +a
    JB_ONE_PHASE5_SMOKE=1 JB_ONE_PHASE5_PLATFORM=1 JB_ONE_PHASE5_WORKER_EXEC=1 \\
        uv run --frozen python ../../scripts/phase5-smoke.py --scenario qa,release --project-id
        <uuid>

結束碼：0 通過（略過的段落不算失敗）；1 有段落失敗；2 環境不完整（沒設總旗標、旗標啟用了但缺設定、
Docker 或 image 不可用、版本數不足）。

不涵蓋（只有 pytest 以假實作驗證）：資料庫層的細節（`security_exceptions` 的約束、
`release_requests` 的
部分唯一索引等）、瀏覽器畫面、Nginx。QA 結束後 `app_<code>_qa` schema 與角色是否清乾淨、
備份檔是否真的存在，
腳本讀不到資料庫與檔案系統，請照 PHASE_5_REPORT.md 的指令人工確認。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

EXIT_OK, EXIT_FAILED, EXIT_ENV = 0, 1, 2
MASTER_FLAG = "JB_ONE_PHASE5_SMOKE"
FLAG_DOCKER = "JB_ONE_PHASE5_DOCKER"
FLAG_PLATFORM = "JB_ONE_PHASE5_PLATFORM"
FLAG_WORKER = "JB_ONE_PHASE5_WORKER_EXEC"
ALL_FLAGS = (MASTER_FLAG, FLAG_DOCKER, FLAG_PLATFORM, FLAG_WORKER)
SCENARIOS = ("scan-gate", "qa", "release")
REPO_ROOT = Path(__file__).resolve().parent.parent

# scan-gate 用的已知弱點：urllib3 1.26.4 有多個 High（例如 CVE-2021-33503，1.26.5 修正）。
# 只放 dist-info 的 METADATA（Trivy 靠它辨識 Python 套件），不需要網路也不需要 base image，
# 所以結果不受平台 base image 本身的弱點影響。
VULN_PACKAGE = "urllib3"
VULN_VERSION = "1.26.4"
OFFLINE_FINDING_RULE = "CVE-2021-33503"
SMOKE_THRESHOLD = "high"
TRIVY_MARKER = "jb-one-refresh.json"
TERMINAL_DEPLOYMENT = ("succeeded", "failed", "waiting_secrets")
TERMINAL_QA = ("passed", "failed", "error", "cancelled")
TERMINAL_RELEASE = ("deployed", "failed", "rejected", "cancelled", "rolled_back")

# 強制讓第一輪健康檢查失敗，在 worker 容器內執行（argv：application_id version_id）。
# 只讓前 `retries` 次失敗：部署當下的自動回復在還原上一版時，健康檢查要能通過。
WORKER_SNIPPET = """
import asyncio, json, os, sys, uuid
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from jb_one_worker.deploys import RuntimeCallError
from jb_one_worker.production import ProductionHealthStep, deploy_production

calls = {"n": 0}
original = ProductionHealthStep._fetch

async def forced(self, code):
    calls["n"] += 1
    if calls["n"] <= self.retries:
        raise RuntimeCallError("SMOKE_FORCED_FAILURE", "phase5-smoke 人為製造的健康檢查失敗")
    return await original(self, code)

ProductionHealthStep._fetch = forced
ProductionHealthStep.retry_interval_seconds = 0.0

async def main():
    engine = create_async_engine(os.environ["DATABASE_URL"])
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            deployment = await deploy_production(
                session, uuid.UUID(sys.argv[1]), uuid.UUID(sys.argv[2]), triggered_by="maintenance"
            )
            print("RESULT=" + json.dumps({"id": str(deployment.id), "status": deployment.status}))
    finally:
        await engine.dispose()

asyncio.run(main())
"""


class SmokeError(Exception):
    """帶結束碼的錯誤；訊息直接印給使用者（不得含密碼或金鑰）。"""

    def __init__(self, message: str, exit_code: int = EXIT_FAILED) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def _print(message: str) -> None:
    print(message, flush=True)


@dataclass
class Report:
    """每個段落的結果：ok／fail／skip（段落名稱是 `情境.段落`）。"""

    rows: list[tuple[str, str, str]] = field(default_factory=list)

    def ok(self, segment: str, detail: str) -> None:
        self.rows.append((segment, "ok", detail))
        _print(f"  ✓ {detail}")

    def fail(self, segment: str, detail: str) -> None:
        self.rows.append((segment, "fail", detail))
        _print(f"  ✗ {detail}")

    def skip(self, segment: str, reason: str) -> None:
        self.rows.append((segment, "skip", reason))
        _print(f"  ↷ SKIP：{reason}")

    def check(self, segment: str, condition: bool, ok: str, fail: str) -> bool:
        (self.ok if condition else self.fail)(segment, ok if condition else fail)
        return condition

    def failed_in(self, scenario: str) -> bool:
        return any(s == "fail" and name.startswith(f"{scenario}.") for name, s, _ in self.rows)

    @property
    def failed(self) -> bool:
        return any(status == "fail" for _, status, _ in self.rows)

    def summary(self) -> None:
        _print("\n── 結果 ──")
        for segment in dict.fromkeys(name for name, _, _ in self.rows):
            rows = [(status, detail) for name, status, detail in self.rows if name == segment]
            statuses = {status for status, _ in rows}
            if "fail" in statuses:
                _print(f"  {segment:24} ✗ 失敗")
            elif "ok" in statuses:
                _print(f"  {segment:24} ✓ 通過")
            else:
                _print(f"  {segment:24} ↷ 略過（{rows[0][1]}）")


@dataclass
class Config:
    scenarios: tuple[str, ...]
    dry_run: bool
    docker: bool
    platform: bool
    worker_exec: bool
    base_url: str
    email: str
    password: str
    project_id: str | None
    timeout: int
    exception_seconds: int
    compose: list[str]
    poll_interval: float
    trivy_volume: str = "jb-one-trivy-db"

    def mode(self, scenario: str) -> str:
        if scenario == "scan-gate":
            return "真 Docker＋Trivy DB" if self.docker else "模擬（假 Sandbox）"
        return "真平台（HTTP）" if self.platform else "模擬（假平台）"


# ---------------------------------------------------------------- 設定


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="phase5-smoke.py",
        description="Phase 5 手動冒煙測試（CI 不跑）。沒有設 JB_ONE_PHASE5_SMOKE=1 就什麼都不做。",
    )
    parser.add_argument(
        "--scenario",
        default="all",
        help=f"情境，逗號分隔：{'、'.join(SCENARIOS)}（預設 all）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="強制離線：不連 Docker、不連平台、不需要旗標（驗證腳本本身與判定邏輯）",
    )
    parser.add_argument("--project-id", help="qa／release 要用的 Project（真平台時必填）")
    parser.add_argument("--base-url", help="api 位址（真平台）")
    parser.add_argument(
        "--timeout", type=int, default=600, help="每一個等待（部署、QA、發布）的秒數，預設 600"
    )
    parser.add_argument(
        "--exception-seconds",
        type=int,
        default=4,
        help="scan-gate 的例外有效秒數（到期後會再擋），預設 4",
    )
    return parser.parse_args(list(argv))


def parse_scenarios(text: str) -> tuple[str, ...]:
    if text.strip() in ("", "all"):
        return SCENARIOS
    chosen = tuple(dict.fromkeys(part.strip() for part in text.split(",") if part.strip()))
    unknown = [name for name in chosen if name not in SCENARIOS]
    if unknown:
        raise SmokeError(
            f"未知的情境：{'、'.join(unknown)}（可用：{'、'.join(SCENARIOS)}）", EXIT_ENV
        )
    return chosen


def build_config(args: argparse.Namespace, environ: Mapping[str, str]) -> Config:
    """檢查旗標與設定；缺設定丟 `SmokeError(EXIT_ENV)`（訊息只列變數名稱）。"""
    if not args.dry_run and environ.get(MASTER_FLAG) != "1":
        raise SmokeError(
            f"沒有設定 {MASTER_FLAG}=1，不執行（真實環境的段落會建 Docker image、操作平台）。"
            "只想驗證腳本本身請加 --dry-run。",
            EXIT_ENV,
        )
    scenarios = parse_scenarios(args.scenario)
    docker = platform = worker = False
    if not args.dry_run:
        docker = environ.get(FLAG_DOCKER) == "1"
        platform = environ.get(FLAG_PLATFORM) == "1"
        worker = environ.get(FLAG_WORKER) == "1"
    missing: list[str] = []
    if worker and not platform:
        missing.append(f"{FLAG_WORKER}=1 要和 {FLAG_PLATFORM}=1 一起設")
    email = environ.get("SEED_ADMIN_EMAIL", "")
    password = environ.get("SEED_ADMIN_PASSWORD", "")
    project_id = args.project_id or environ.get("PHASE5_SMOKE_PROJECT_ID")
    needs_platform = platform and any(s in ("qa", "release") for s in scenarios)
    if needs_platform:
        missing += [
            f"環境變數 {name}"
            for name, value in (("SEED_ADMIN_EMAIL", email), ("SEED_ADMIN_PASSWORD", password))
            if not value
        ]
        if not project_id:
            missing.append("--project-id（或環境變數 PHASE5_SMOKE_PROJECT_ID）")
    if worker and shutil.which("docker") is None:
        missing.append("docker 指令（WORKER_EXEC 要用 docker compose exec）")
    if missing:
        raise SmokeError(
            "缺少設定："
            + "；".join(missing)
            + "。見腳本開頭的說明（或 README「Phase 5 手動驗證」）。",
            EXIT_ENV,
        )
    base_url = (
        args.base_url
        or environ.get("PHASE5_SMOKE_BASE_URL")
        or environ.get("AI_SMOKE_BASE_URL")
        or f"http://127.0.0.1:{environ.get('API_HOST_PORT') or '8000'}"
    )
    return Config(
        scenarios=scenarios,
        dry_run=bool(args.dry_run),
        docker=docker,
        platform=platform,
        worker_exec=worker,
        base_url=base_url.rstrip("/"),
        email=email,
        password=password,
        project_id=project_id,
        timeout=max(args.timeout, 1),
        exception_seconds=max(args.exception_seconds, 1),
        compose=shlex.split(environ.get("PHASE5_SMOKE_COMPOSE", "docker compose")),
        poll_interval=3.0 if platform else 0.0,
        trivy_volume=environ.get("SANDBOX_TRIVY_DB_VOLUME", "jb-one-trivy-db"),
    )


# ---------------------------------------------------------------- scan-gate


def make_exception(finding: Any, seconds: int, application_id: uuid.UUID) -> Any:
    """與 `POST /security/exceptions` 建立的列同樣的欄位（記憶體內的 ORM 物件，不寫資料庫）。"""
    from app.models import SecurityException

    now = datetime.now(UTC)
    return SecurityException(
        id=uuid.uuid4(),
        application_id=application_id,
        tool=finding.tool,
        rule_id=finding.rule_id,
        package=finding.package,
        reason="phase5-smoke 驗證例外放行與到期",
        expires_at=now + timedelta(seconds=seconds),
        created_by=None,
        revoked_at=None,
    )


def active_exceptions(exceptions: Sequence[Any], now: datetime) -> list[Any]:
    """與 `security_gate.active_exceptions` 的查詢條件相同：沒撤銷、而且還沒到期。"""
    return [e for e in exceptions if e.revoked_at is None and e.expires_at > now]


def vulnerable_image_context() -> io.BytesIO:
    """建置 context：`FROM scratch`＋一份假的 urllib3 1.26.4 套件記錄（不連網路）。"""
    metadata = (
        f"Metadata-Version: 2.1\nName: {VULN_PACKAGE}\nVersion: {VULN_VERSION}\n"
        "Summary: phase5-smoke 用的套件記錄（沒有實際程式碼）\n"
    ).encode()
    dockerfile = b"FROM scratch\nCOPY site-packages/ /usr/lib/python3.13/site-packages/\n"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, payload in (
            ("Dockerfile", dockerfile),
            (f"site-packages/{VULN_PACKAGE}-{VULN_VERSION}.dist-info/METADATA", metadata),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            info.mtime = 0
            tar.addfile(info, io.BytesIO(payload))
    buffer.seek(0)
    return buffer


SMOKE_SOURCE = {"app.py": 'print("phase5-smoke")\n'}


class RealScanEnv:
    """真 Docker：建假 image、用平台的 `DockerSandboxRunner` 掃描、結束後移除 image 與暫存。"""

    def __init__(self, cfg: Config, log: Callable[[str], None]) -> None:
        import docker

        from jb_one_sandbox import DockerSandboxRunner, SandboxSettings, load_sandbox_settings

        self.cfg = cfg
        try:
            self.client = docker.from_env()
        except docker.errors.DockerException:
            raise SmokeError("連不上 Docker daemon，請確認 Docker 已啟動", EXIT_ENV) from None
        self.tmp = Path(tempfile.mkdtemp(prefix="jb-one-p5-smoke-"))
        self.tag = f"jb-one-p5-smoke/vulnerable:{uuid.uuid4().hex[:8]}"
        base: SandboxSettings = load_sandbox_settings()
        self.settings = base.model_copy(
            update={
                "sandbox_trivy_db_volume": cfg.trivy_volume,
                "sandbox_trivy_db_dir": str(self.tmp / "fresh"),
                "sandbox_workdir": str(self.tmp / "work"),
            }
        )
        self.stale_settings = self.settings.model_copy(
            update={"sandbox_trivy_db_dir": str(self.tmp / "stale")}
        )
        self.runner = DockerSandboxRunner(None, log, settings=self.settings)  # type: ignore[arg-type]
        self.stale_runner = DockerSandboxRunner(None, log, settings=self.stale_settings)  # type: ignore[arg-type]

    def check(self) -> dict[str, Any]:
        """前置條件（缺就 `EXIT_ENV`）：Docker daemon、掃描 image、弱點資料庫 volume 與下載時間。"""
        s = self.settings
        problems: list[str] = []
        try:
            self.client.ping()
        except Exception:
            raise SmokeError("連不上 Docker daemon，請確認 Docker 已啟動", EXIT_ENV) from None
        try:
            self.client.images.get(s.sandbox_security_image)
        except Exception:
            problems.append(
                f"找不到資安掃描 image {s.sandbox_security_image}（make sandbox-images）"
            )
        try:
            self.client.volumes.get(s.sandbox_trivy_db_volume)
        except Exception:
            problems.append(
                f"找不到弱點資料庫 volume {s.sandbox_trivy_db_volume}"
                "（make up && make security-db-refresh）"
            )
        if problems:
            raise SmokeError("；".join(problems), EXIT_ENV)
        return self._read_marker()

    def prepare(self) -> None:
        """寫入弱點資料庫狀態的替身檔（只讀 volume 的下載時間）、建假的服務 image。"""
        marker = self.check()
        for name, downloaded in (("fresh", marker["downloaded_at"]), ("stale", None)):
            root = self.tmp / name
            (root / "db").mkdir(parents=True)
            (root / "db" / "trivy.db").touch()  # 只用來通過「資料庫檔存在」的檢查；真資料在 volume
            stamp = (
                downloaded
                if downloaded is not None
                else (datetime.now(UTC) - timedelta(days=30)).isoformat()
            )
            (root / TRIVY_MARKER).write_text(json.dumps({"downloaded_at": stamp}))
        self.client.images.build(
            fileobj=vulnerable_image_context(), custom_context=True, tag=self.tag, rm=True
        )

    def _read_marker(self) -> dict[str, Any]:
        s = self.settings
        script = (
            f"cat /trivy-cache/{TRIVY_MARKER} && test -f /trivy-cache/db/trivy.db "
            "|| { echo MISSING; exit 1; }"
        )
        container = None
        try:
            container = self.client.containers.create(
                s.sandbox_security_image,
                ["sh", "-c", script],
                network_mode="none",
                read_only=True,
                user="10001:10001",
                volumes={s.sandbox_trivy_db_volume: {"bind": "/trivy-cache", "mode": "ro"}},
            )
            container.start()
            container.wait(timeout=60)
            raw = container.logs(stdout=True, stderr=False)
            marker = json.loads(raw.decode("utf-8", errors="replace"))
            datetime.fromisoformat(str(marker["downloaded_at"]))
        except Exception:
            raise SmokeError(
                f"弱點資料庫 volume {s.sandbox_trivy_db_volume} 沒有可用的資料庫"
                f"（缺 {TRIVY_MARKER} 或 db/trivy.db）；請先 make security-db-refresh",
                EXIT_ENV,
            ) from None
        finally:
            if container is not None:
                with contextlib.suppress(Exception):
                    container.remove(force=True)
        return dict(marker)

    def image(self) -> Any:
        from jb_one_sandbox import BuiltImage, ServiceSpec

        service = ServiceSpec("smoke_api", "api")
        return BuiltImage(
            reference=self.tag,
            digest="sha256:" + "0" * 64,
            service=service,
            commit="0" * 40,
            files=SMOKE_SOURCE,
        )

    def cleanup(self) -> None:
        try:
            self.client.images.remove(self.tag, force=True)
        except Exception:
            _print(f"警告：沒能移除暫時的 image {self.tag}，請手動 docker rmi")
        shutil.rmtree(self.tmp, ignore_errors=True)


class OfflineScanEnv:
    """假 Sandbox：腳本化的 finding（和真環境同一個 `scan` 介面）。"""

    def __init__(self, log: Callable[[str], None]) -> None:
        from jb_one_sandbox import ScanFinding
        from jb_one_sandbox.testing import FakeSandbox, Script

        self.finding = ScanFinding(
            tool="trivy_image",
            rule_id=OFFLINE_FINDING_RULE,
            severity="high",
            message=f"{VULN_PACKAGE} ReDoS（模擬）",
            file=f"usr/lib/python3.13/site-packages/{VULN_PACKAGE}-{VULN_VERSION}.dist-info/METADATA",
            package=VULN_PACKAGE,
            installed_version=VULN_VERSION,
            fixed_version="1.26.5",
        )
        self.fresh = FakeSandbox(default=Script(scan_findings={"trivy_image": (self.finding,)}))
        self.stale = FakeSandbox(default=Script(trivy_db_stale=True))
        self.runner = self.fresh.factory(None, log)  # type: ignore[arg-type]
        self.stale_runner = self.stale.factory(None, log)  # type: ignore[arg-type]

    def prepare(self) -> None:
        return None

    def image(self) -> Any:
        from jb_one_sandbox import BuiltImage, ServiceSpec

        service = ServiceSpec("smoke_api", "api")
        return BuiltImage(
            reference="fake-sandbox/smoke_api:0",
            digest="sha256:" + "0" * 64,
            service=service,
            commit="0" * 40,
            files=SMOKE_SOURCE,
        )

    def cleanup(self) -> None:
        return None


async def scenario_scan_gate(cfg: Config, report: Report) -> None:
    from app.services.security_gate import evaluate, exception_status
    from jb_one_sandbox import SECURITY_CHECKS, SECURITY_DB_STALE, TRIVY_IMAGE

    def log(line: str) -> None:
        if line.strip():
            _print(f"      {line[:160]}")

    env: RealScanEnv | OfflineScanEnv = RealScanEnv(cfg, log) if cfg.docker else OfflineScanEnv(log)
    env.prepare()
    application_id = uuid.uuid4()
    try:
        image = env.image()
        service = image.service
        exceptions: list[Any] = []

        # 1. 含已知 High 弱點 → 被擋
        results = await env.runner.scan(image, service, tools=SECURITY_CHECKS)
        trivy = next((r for r in results if r.name == TRIVY_IMAGE), None)
        report.check(
            "scan-gate.scan",
            trivy is not None and trivy.status == "passed" and len(results) == len(SECURITY_CHECKS),
            f"三項掃描都跑完（{'、'.join(f'{r.name}={r.status}' for r in results)}）",
            "掃描沒有完整跑完：" + "；".join(f"{r.name}={r.status} {r.summary}" for r in results),
        )
        if trivy is None or trivy.status != "passed":
            return
        vulnerable = [
            f
            for f in trivy.findings
            if f.package == VULN_PACKAGE and f.severity in ("high", "critical")
        ]
        outcome = evaluate(
            results, SMOKE_THRESHOLD, active_exceptions(exceptions, datetime.now(UTC))
        )
        report.check(
            "scan-gate.blocked",
            bool(vulnerable) and outcome.blocked and outcome.blocking_count >= 1,
            f"{VULN_PACKAGE} {VULN_VERSION} 的 {len(vulnerable)} 項 High 以上弱點被擋下"
            f"（例如 {vulnerable[0].rule_id if vulnerable else '-'}；"
            f"擋下 {outcome.blocking_count} 項）",
            f"預期 {VULN_PACKAGE} {VULN_VERSION} 被判定達到門檻，"
            f"實際擋下 {outcome.blocking_count} 項"
            f"（trivy 發現 {len(trivy.findings)} 項；弱點資料庫是不是空的？）",
        )
        if not vulnerable or not outcome.blocked:
            return

        # 2. 新增例外 → 放行
        blocking = [item.finding for item in outcome.findings if item.blocking]
        exceptions = [make_exception(f, cfg.exception_seconds, application_id) for f in blocking]
        outcome = evaluate(
            results, SMOKE_THRESHOLD, active_exceptions(exceptions, datetime.now(UTC))
        )
        report.check(
            "scan-gate.excepted",
            not outcome.blocked and len(outcome.applied_exceptions) == len(exceptions),
            f"新增 {len(exceptions)} 筆例外（{cfg.exception_seconds} 秒後到期）後放行，"
            f"{len(outcome.applied_exceptions)} 筆例外生效",
            f"新增例外後仍被擋（{outcome.blocking_count} 項）或例外沒有生效"
            f"（{len(outcome.applied_exceptions)}/{len(exceptions)}）",
        )

        # 3. 例外到期 → 再擋
        wait = max((e.expires_at for e in exceptions), default=datetime.now(UTC)) - datetime.now(
            UTC
        )
        await asyncio.sleep(max(wait.total_seconds(), 0) + 0.5)
        now = datetime.now(UTC)
        statuses = {exception_status(e, now) for e in exceptions}
        outcome = evaluate(results, SMOKE_THRESHOLD, active_exceptions(exceptions, now))
        report.check(
            "scan-gate.expired",
            statuses == {"expired"} and outcome.blocked,
            f"例外到期（狀態 {', '.join(sorted(statuses))}）後再次被擋下 "
            f"{outcome.blocking_count} 項",
            f"例外到期後預期再擋，實際狀態 {sorted(statuses)}、blocked={outcome.blocked}",
        )

        # 4. 弱點資料庫過期 → trivy_image 是 error（SECURITY_DB_STALE），建置會失敗但不交給 Agent 修
        stale = await env.stale_runner.scan(image, service, tools=(TRIVY_IMAGE,))
        gated = evaluate(stale, SMOKE_THRESHOLD, [])
        report.check(
            "scan-gate.db-stale",
            len(stale) == 1
            and stale[0].status == "error"
            and stale[0].error_code == SECURITY_DB_STALE
            and gated.blocked
            and gated.db_stale is not None,
            "弱點資料庫過期時 trivy_image 回 error（SECURITY_DB_STALE），閘門擋下",
            "弱點資料庫過期時預期 SECURITY_DB_STALE，實際 "
            f"{[(r.status, r.error_code) for r in stale]}",
        )
    finally:
        env.cleanup()


# ---------------------------------------------------------------- 平台 API（真與模擬共用）


def api_data(response: Any, action: str) -> Any:
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code >= 400 or not body.get("success", False):
        error = body.get("error") or {}
        raise SmokeError(
            f"{action}失敗：HTTP {response.status_code} {error.get('code', '')} "
            f"{error.get('message', '')}".strip()
        )
    return body


class Api:
    """對平台 api 的薄包裝（`httpx.Client`；模擬時換成 `MockTransport`）。"""

    def __init__(self, client: Any) -> None:
        self.client = client

    def call(self, method: str, path: str, action: str, **kwargs: Any) -> dict[str, Any]:
        response = self.client.request(method, path, **kwargs)
        body: dict[str, Any] = api_data(response, action)
        return body

    def data(self, method: str, path: str, action: str, **kwargs: Any) -> Any:
        return self.call(method, path, action, **kwargs)["data"]

    def login(self, email: str, password: str) -> None:
        data = self.data(
            "POST", "/api/v1/auth/login", "登入", json={"identifier": email, "password": password}
        )
        self.client.headers["Authorization"] = f"Bearer {data['access_token']}"


def open_real_api(cfg: Config) -> Api:
    try:
        import httpx
    except ImportError:
        raise SmokeError(
            "需要 httpx；請在 apps/api 用 uv 執行：cd apps/api && uv run --frozen python "
            "../../scripts/phase5-smoke.py ...",
            EXIT_ENV,
        ) from None
    client = httpx.Client(
        base_url=cfg.base_url, timeout=httpx.Timeout(30.0, read=120.0), follow_redirects=False
    )
    api = Api(client)
    try:
        api.login(cfg.email, cfg.password)
    except httpx.HTTPError as exc:
        client.close()
        raise SmokeError(
            f"連不上 {cfg.base_url}（{type(exc).__name__}）；api 啟動了嗎？", EXIT_ENV
        ) from None
    return api


def wait_for(
    cfg: Config,
    fetch: Callable[[], Any],
    done: Callable[[Any], bool],
    what: str,
) -> Any:
    """輪詢到 `done(fetch())` 為真；逾時丟 SmokeError。"""
    deadline = time.monotonic() + cfg.timeout
    while True:
        value = fetch()
        if done(value):
            return value
        if time.monotonic() >= deadline:
            raise SmokeError(f"等待{what}逾時（{cfg.timeout} 秒）")
        time.sleep(cfg.poll_interval)


def poll_deployment(api: Api, cfg: Config, deployment_id: str) -> dict[str, Any]:
    deployment: dict[str, Any] = wait_for(
        cfg,
        lambda: api.data("GET", f"/api/v1/deployments/{deployment_id}", "讀取部署"),
        lambda d: d["status"] in TERMINAL_DEPLOYMENT,
        "部署",
    )
    return deployment


def find_application(api: Api, project_id: str) -> dict[str, Any]:
    application: dict[str, Any] = api.data(
        "GET", f"/api/v1/projects/{project_id}/application", "讀取 Project 的應用"
    )
    return application


def list_versions(api: Api, application_id: str) -> list[dict[str, Any]]:
    versions: list[dict[str, Any]] = api.data(
        "GET",
        f"/api/v1/applications/{application_id}/versions",
        "列出版本",
        params={"page_size": 100},
    )
    return sorted(versions, key=lambda v: v["version"])


def expected_case_counts(dsl: dict[str, Any]) -> dict[str, int] | None:
    """平台依同一份 DSL 產生的案例數（純函式）；agent-engine 不可用時回 None。"""
    try:
        import jb_one_dsl
        from jb_one_agents.agents.qa import generate_platform_cases
    except ImportError:
        return None
    cases = generate_platform_cases(jb_one_dsl.load_dsl(dsl))
    return dict(Counter(c.type for c in cases))


def ensure_test_deployed(
    api: Api,
    cfg: Config,
    report: Report,
    segment: str,
    application_id: str,
    version: dict[str, Any],
) -> bool:
    application = api.data("GET", f"/api/v1/applications/{application_id}", "讀取應用")
    if (
        application["test_version_id"] == version["id"]
        and application["test_environment_status"] == "succeeded"
    ):
        report.ok(segment, f"v{version['version']} 已經在測試環境")
        return True
    created = api.data(
        "POST",
        f"/api/v1/applications/{application_id}/deployments",
        "部署到測試環境",
        json={"app_version_id": version["id"]},
    )
    deployment = poll_deployment(api, cfg, created["id"])
    return report.check(
        segment,
        deployment["status"] == "succeeded",
        f"v{version['version']} 部署到測試環境成功",
        f"v{version['version']} 部署到測試環境沒有成功：{deployment['status']}",
    )


def run_qa_once(
    api: Api, cfg: Config, application_id: str, version: dict[str, Any]
) -> dict[str, Any]:
    created = api.data(
        "POST",
        f"/api/v1/applications/{application_id}/qa/runs",
        "執行 QA",
        json={"version_id": version["id"]},
    )
    run: dict[str, Any] = wait_for(
        cfg,
        lambda: api.data("GET", f"/api/v1/qa/runs/{created['id']}", "讀取 QA 執行"),
        lambda r: r["status"] in TERMINAL_QA,
        "QA 執行",
    )
    return run


# ---------------------------------------------------------------- qa


def scenario_qa(cfg: Config, report: Report, api: Api) -> None:
    project_id = cfg.project_id or "00000000-0000-0000-0000-000000000000"
    application = find_application(api, project_id)
    versions = list_versions(api, application["id"])
    if not versions:
        raise SmokeError(
            f"應用 {application['code']} 還沒有任何版本；"
            f"先 make import-example-dsl PROJECT_ID={project_id}",
            EXIT_ENV,
        )
    version = versions[-1]
    _print(f"  應用 {application['code']}，使用 v{version['version']}")
    if not ensure_test_deployed(api, cfg, report, "qa.deploy", application["id"], version):
        return
    run = run_qa_once(api, cfg, application["id"], version)
    detail = api.data("GET", f"/api/v1/qa/runs/{run['id']}", "讀取 QA 明細")
    summary = detail["summary"]
    by_type = {k: v for k, v in summary.get("by_type", {}).items() if v.get("total")}
    for name, counts in sorted(by_type.items()):
        _print(
            f"    {name:11} 共 {counts['total']}：通過 {counts['passed']}、"
            f"失敗 {counts['failed']}、"
            f"錯誤 {counts['error']}、略過 {counts['skipped']}"
        )
    report.check(
        "qa.result",
        detail["status"] == "passed" and summary["total"] > 0 and summary["failed"] == 0,
        f"QA 通過：共 {summary['total']} 個案例（通過 {summary['passed']}）",
        f"QA 沒有通過：狀態 {detail['status']}，失敗 {summary['failed']}、錯誤 {summary['error']}；"
        f"錯誤碼 {detail.get('error_code')}；失敗案例 "
        + "、".join(c["title"] for c in summary.get("failed_cases", [])[:5]),
    )
    dsl = api.data("GET", f"/api/v1/app-versions/{version['id']}", "讀取版本 DSL")["dsl"]
    expected = expected_case_counts(dsl)
    actual = {k: v["total"] for k, v in by_type.items()}
    if expected is None:
        report.skip("qa.cases", "沒有 agent-engine，無法算預期案例數")
    else:
        report.check(
            "qa.cases",
            expected == actual,
            f"各類型案例數與平台依 DSL 產生的預期一致：{actual}",
            f"各類型案例數 {actual}，預期 {expected}",
        )
    refreshed = next(v for v in list_versions(api, application["id"]) if v["id"] == version["id"])
    report.check(
        "qa.version",
        refreshed["qa_status"] == "passed",
        "版本的 qa_status 是 passed",
        f"版本的 qa_status 是 {refreshed['qa_status']}",
    )
    cases = api.data(
        "GET",
        f"/api/v1/applications/{application['id']}/test-cases",
        "列出測試案例",
        params={"version_id": version["id"]},
    )
    report.check(
        "qa.cases-list",
        len(cases) == summary["total"] and all(c["source"] == "platform" for c in cases),
        f"測試案例清單 {len(cases)} 筆，來源都是 platform（不呼叫模型）",
        f"測試案例清單 {len(cases)} 筆，與執行的 {summary['total']} 個不符或來源不是 platform",
    )


# ---------------------------------------------------------------- release


def audit_actions(api: Api, *, resource_type: str, resource_id: str) -> set[str]:
    rows = api.data(
        "GET",
        "/api/v1/audit-logs",
        "讀取稽核紀錄",
        params={"resource_type": resource_type, "page_size": 200},
    )
    return {r["action"] for r in rows if r["resource_id"] == resource_id}


def application_audits(api: Api, application_id: str, deployment_id: str) -> set[str]:
    rows = api.data(
        "GET",
        "/api/v1/audit-logs",
        "讀取稽核紀錄",
        params={"action": "application.production_", "page_size": 200},
    )
    return {
        r["action"]
        for r in rows
        if r["resource_id"] == application_id
        and str((r.get("details") or {}).get("deployment_id")) == deployment_id
    }


def release_notifications(
    api: Api, *, resource_type: str, resource_id: str
) -> list[dict[str, Any]]:
    rows = api.data("GET", "/api/v1/notifications", "讀取通知", params={"page_size": 100})
    return [
        n
        for n in rows
        if n["category"] == "release"
        and n["resource_type"] == resource_type
        and n["resource_id"] == resource_id
    ]


def request_release(
    api: Api,
    cfg: Config,
    report: Report,
    segment: str,
    application: dict[str, Any],
    version: dict[str, Any],
) -> dict[str, Any] | None:
    app_id = application["id"]
    if not ensure_test_deployed(api, cfg, report, f"{segment}", app_id, version):
        return None
    run = run_qa_once(api, cfg, app_id, version)
    if not report.check(
        segment,
        run["status"] == "passed",
        f"v{version['version']} 的 QA 通過（發布閘門要求）",
        f"v{version['version']} 的 QA 沒有通過：{run['status']}",
    ):
        return None
    preview = api.data(
        "GET",
        f"/api/v1/applications/{app_id}/releases/preview",
        "發布預覽",
        params={"version_id": version["id"]},
    )
    if not report.check(
        segment,
        bool(preview["can_request"]) and bool(preview["gates_passed"]),
        f"預覽：變更類型 {preview['change_class']}、"
        f"需要 {'＋'.join(preview['required_stages'])} 核准、閘門全過",
        "預覽顯示不能申請：" + "；".join(g["message"] for g in preview["gates"] if not g["passed"]),
    ):
        return None
    created = api.data(
        "POST",
        f"/api/v1/applications/{app_id}/releases",
        "申請發布",
        json={"version_id": version["id"], "note": "phase5-smoke"},
    )
    release: dict[str, Any] = wait_for(
        cfg,
        lambda: api.data("GET", f"/api/v1/releases/{created['id']}", "讀取發布申請"),
        lambda r: r["status"] in TERMINAL_RELEASE or r["status"] in ("pending", "owner_approved"),
        "發布申請",
    )
    if release["status"] in ("pending", "owner_approved"):
        report.fail(
            segment,
            f"發布申請停在 {release['status']}：這個帳號不是 Project owner"
            "（或版本需要 IT Admin 核准），"
            "腳本不能核准自己的申請；請用 Project owner 的帳號執行",
        )
        return None
    return release


def check_published(
    api: Api,
    report: Report,
    segment: str,
    application: dict[str, Any],
    version: dict[str, Any],
    release: dict[str, Any],
    *,
    first: bool,
) -> None:
    app_id = application["id"]
    report.check(
        segment,
        release["status"] == "deployed",
        f"發布申請 {release['status']}（變更類型 {release['change_class']}，owner 階段自動通過）",
        f"發布申請沒有完成：{release['status']} {release.get('error_code') or ''}",
    )
    detail = api.data("GET", f"/api/v1/releases/{release['id']}", "讀取發布明細")
    deployment = detail.get("deployment") or {}
    report.check(
        segment,
        deployment.get("environment") == "production"
        and deployment.get("status") == "succeeded"
        and deployment.get("triggered_by") == "release",
        f"正式部署 succeeded（triggered_by=release，備份 {'無（第一次發布）' if first else '有'}）",
        f"正式部署不符：{deployment.get('environment')} {deployment.get('status')} "
        f"{deployment.get('triggered_by')}",
    )
    if first:
        report.check(
            segment,
            not deployment.get("backup_path"),
            "第一次發布沒有備份檔（schema 還不存在）",
            f"第一次發布不該有備份，實際 {deployment.get('backup_path')}",
        )
    else:
        report.check(
            segment,
            bool(deployment.get("backup_path")),
            "第二次起正式部署前有備份檔路徑",
            "正式部署沒有 backup_path",
        )
    current = api.data("GET", f"/api/v1/applications/{app_id}", "讀取應用")
    report.check(
        segment,
        current["current_version_id"] == version["id"] and current["status"] == "published",
        f"應用的正式版本是 v{version['version']}，狀態 published",
        f"應用的正式版本不是 v{version['version']}：{current['current_version_id']}",
    )
    actions = audit_actions(api, resource_type="release_request", resource_id=release["id"])
    needed = {
        "release.requested",
        "release.owner_auto_approved",
        "release.deploying",
        "release.deployed",
    }
    report.check(
        segment,
        needed <= actions,
        f"稽核紀錄有 {'、'.join(sorted(needed))}",
        f"稽核紀錄缺 {'、'.join(sorted(needed - actions))}",
    )
    notices = release_notifications(api, resource_type="release_request", resource_id=release["id"])
    report.check(
        segment,
        bool(notices),
        f"站內通知有 {len(notices)} 則（發布 {release['id'][:8]}）",
        "沒有這筆發布申請的站內通知（category=release）",
    )


def run_worker_forced_failure(cfg: Config, application_id: str, version_id: str) -> dict[str, Any]:
    """在 worker 容器內呼叫 `deploy_production`，讓健康檢查的前幾次失敗；回傳 {id, status}。"""
    command = [*cfg.compose, "exec", "-T", "worker", "python", "-", application_id, version_id]
    try:
        proc = subprocess.run(  # noqa: S603 - 固定的子指令；前綴是使用者自己設定的 compose 指令
            command,
            input=WORKER_SNIPPET,
            capture_output=True,
            text=True,
            timeout=cfg.timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SmokeError(f"無法在 worker 容器執行（{type(exc).__name__}）") from None
    for line in proc.stdout.splitlines():
        if line.startswith("RESULT="):
            result: dict[str, Any] = json.loads(line[len("RESULT=") :])
            return result
    tail = " | ".join((proc.stderr or proc.stdout).strip().splitlines()[-3:])
    raise SmokeError(f"worker 內執行失敗（結束碼 {proc.returncode}）：{tail[:300]}")


def scenario_release(
    cfg: Config,
    report: Report,
    api: Api,
    forced_failure: Callable[[str, str], dict[str, Any]] | None,
) -> None:
    project_id = cfg.project_id or "00000000-0000-0000-0000-000000000000"
    application = find_application(api, project_id)
    versions = list_versions(api, application["id"])
    current_number = application.get("current_version") or 0
    candidates = [v for v in versions if v["version"] > current_number]
    if len(candidates) < 3:
        raise SmokeError(
            f"release 情境需要 3 個比目前正式版本（v{current_number}）新的版本，應用 "
            f"{application['code']} 只有 {len(candidates)} 個；請再執行 "
            f"make import-example-dsl PROJECT_ID={project_id}",
            EXIT_ENV,
        )
    a, b, c = candidates[-3:]
    _print(f"  應用 {application['code']}：A=v{a['version']}、B=v{b['version']}、C=v{c['version']}")
    app_id = application["id"]

    # 1～2. 發布 A、B
    releases: dict[str, dict[str, Any]] = {}
    for name, version, first in (("publish-a", a, current_number == 0), ("publish-b", b, False)):
        segment = f"release.{name}"
        release = request_release(api, cfg, report, segment, application, version)
        if release is None:
            return
        releases[name] = release
        check_published(api, report, segment, application, version, release, first=first)
        if report.failed_in("release"):
            return

    # 3. 人為讓 C 的健康檢查失敗 → 部署當下自動回復到 B
    segment = "release.auto-rollback"
    if forced_failure is None:
        report.skip(segment, f"沒有設 {FLAG_WORKER}=1（需要在 worker 容器內執行）")
        report.skip("release.manual-rollback", f"沒有設 {FLAG_WORKER}=1，略過手動回復")
        return
    if not ensure_test_deployed(api, cfg, report, segment, app_id, c):
        return
    outcome = forced_failure(app_id, c["id"])
    deployments = api.data(
        "GET",
        f"/api/v1/applications/{app_id}/deployments",
        "列出正式部署",
        params={"environment": "production", "page_size": 20},
    )
    failed: dict[str, Any] = next((d for d in deployments if d["id"] == outcome["id"]), {})
    auto = next(
        (
            d
            for d in deployments
            if d["triggered_by"] == "auto_rollback"
            and d.get("rollback_from") in (c["id"], failed.get("app_version_id"))
        ),
        None,
    )
    report.check(
        segment,
        failed.get("status") == "failed" and failed.get("app_version_id") == c["id"],
        f"v{c['version']} 的正式部署因健康檢查失敗而 failed",
        f"v{c['version']} 的正式部署預期 failed，實際 {failed.get('status')}",
    )
    report.check(
        segment,
        auto is not None and auto["status"] == "succeeded" and auto["app_version_id"] == b["id"],
        f"自動回復部署 succeeded，回到 v{b['version']}"
        f"（rollback_reason：{(auto or {}).get('rollback_reason', '')[:60]}）",
        "沒有找到成功的 auto_rollback 部署（回到上一個正式版本）",
    )
    current = api.data("GET", f"/api/v1/applications/{app_id}", "讀取應用")
    report.check(
        segment,
        current["current_version_id"] == b["id"],
        f"正式版本維持 v{b['version']}",
        f"正式版本不是 v{b['version']}：{current['current_version_id']}",
    )
    audits = application_audits(api, app_id, outcome["id"])
    auto_audits = application_audits(api, app_id, auto["id"]) if auto else set()
    report.check(
        segment,
        "application.production_deployed" in audits
        and "application.production_rolled_back" in auto_audits,
        "稽核紀錄有失敗的 production_deployed 與自動回復的 production_rolled_back",
        f"稽核紀錄不完整：失敗部署 {sorted(audits)}、自動回復 {sorted(auto_audits)}",
    )
    rollback_notices = [
        n
        for n in api.data("GET", "/api/v1/notifications", "讀取通知", params={"page_size": 100})
        if n["category"] == "release" and "回復" in n["title"] and n["resource_id"] == app_id
    ]
    report.check(
        segment,
        bool(rollback_notices),
        f"站內通知有 {len(rollback_notices)} 則正式環境回復通知",
        "沒有正式環境回復的站內通知",
    )

    # 4. 手動回復到更早的版本 A
    segment = "release.manual-rollback"
    preview = api.data(
        "GET",
        f"/api/v1/applications/{app_id}/environments/production/rollback-preview",
        "回復預覽",
        params={"to": a["id"]},
    )
    report.check(
        segment,
        not preview.get("blocked"),
        f"回復預覽：v{b['version']} → v{a['version']}，資料結構不會被擋",
        f"回復預覽顯示會被擋下：{preview.get('schema_check')}",
    )
    started = api.data(
        "POST",
        f"/api/v1/applications/{app_id}/environments/production/rollback",
        "手動回復",
        json={"to_version_id": a["id"], "reason": "phase5-smoke 手動回復"},
    )
    deployment = poll_deployment(api, cfg, started["id"])
    report.check(
        segment,
        deployment["status"] == "succeeded"
        and deployment["triggered_by"] == "user"
        and deployment.get("rollback_from") == b["id"]
        and bool(deployment.get("backup_path")),
        f"手動回復部署 succeeded（triggered_by=user、rollback_from=v{b['version']}、有備份）",
        f"手動回復部署不符：{deployment['status']} {deployment['triggered_by']} "
        f"rollback_from={deployment.get('rollback_from')}",
    )
    current = api.data("GET", f"/api/v1/applications/{app_id}", "讀取應用")
    report.check(
        segment,
        current["current_version_id"] == a["id"],
        f"正式版本回到 v{a['version']}",
        f"正式版本不是 v{a['version']}：{current['current_version_id']}",
    )
    b_release = wait_for(
        cfg,
        lambda: api.data("GET", f"/api/v1/releases/{releases['publish-b']['id']}", "讀取發布申請"),
        lambda r: r["status"] == "rolled_back",
        "發布申請標成 rolled_back",
    )
    report.check(
        segment,
        b_release["status"] == "rolled_back",
        f"v{b['version']} 的發布申請改成 rolled_back",
        f"v{b['version']} 的發布申請是 {b_release['status']}",
    )
    audits = application_audits(api, app_id, started["id"])
    release_audits = audit_actions(
        api, resource_type="release_request", resource_id=releases["publish-b"]["id"]
    )
    requested = {
        r["action"]
        for r in api.data(
            "GET",
            "/api/v1/audit-logs",
            "讀取稽核紀錄",
            params={"action": "application.production_rollback_requested", "page_size": 50},
        )
        if r["resource_id"] == app_id
    }
    report.check(
        segment,
        "application.production_rolled_back" in audits
        and "release.rolled_back" in release_audits
        and "application.production_rollback_requested" in requested,
        "稽核紀錄有 production_rollback_requested、production_rolled_back 與 release.rolled_back",
        f"稽核紀錄不完整：{sorted(audits)}、{sorted(release_audits)}、{sorted(requested)}",
    )


# ---------------------------------------------------------------- 模擬平台（離線）


class FakePlatform:
    """記憶體內的假平台：只實作腳本會用到的端點，狀態機照 API_SPEC 與 RELEASE_PROCESS。

    非同步的東西（部署、QA、發布）在第一次被讀取時是進行中，第二次讀取才完成，
    所以腳本的輪詢邏輯也會被走到。請求會記在 `calls`（測試拿去和真實路由表核對）。
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.app_id = str(uuid.uuid4())
        self.owner = {"id": str(uuid.uuid4()), "username": "smoke-owner"}
        self.versions = [
            {
                "id": str(uuid.uuid4()),
                "version": n,
                "qa_status": "not_run",
                "scan_status": "not_applicable",
                "change_class": None,
            }
            for n in (1, 2, 3)
        ]
        self.app: dict[str, Any] = {
            "id": self.app_id,
            "code": "it_request_smoke",
            "name": "IT 工作需求管理系統（模擬）",
            "status": "draft",
            "test_version_id": None,
            "test_environment_status": None,
            "current_version_id": None,
            "current_version": None,
        }
        self.deployments: dict[str, dict[str, Any]] = {}
        self.deployment_reads: dict[str, int] = {}
        self.qa_runs: dict[str, dict[str, Any]] = {}
        self.releases: dict[str, dict[str, Any]] = {}
        self.audits: list[dict[str, Any]] = []
        self.notifications: list[dict[str, Any]] = []
        self.pending: dict[str, str] = {}  # 讀取次數
        self.production_history: list[str] = []
        self._dsl: dict[str, Any] | None = None

    # ---- 工具 ----

    def _version(self, version_id: str) -> dict[str, Any] | None:
        return next((v for v in self.versions if v["id"] == version_id), None)

    def _known_version(self, version_id: str) -> dict[str, Any]:
        version = self._version(version_id)
        if version is None:
            raise KeyError(version_id)
        return version

    def _ok(self, data: Any, status: int = 200, meta: dict[str, Any] | None = None) -> Any:
        import httpx

        body: dict[str, Any] = {"success": True, "data": data}
        if meta is not None:
            body["meta"] = meta
        return httpx.Response(status, json=body)

    def _error(self, status: int, code: str, message: str) -> Any:
        import httpx

        return httpx.Response(
            status, json={"success": False, "error": {"code": code, "message": message}}
        )

    def _audit(self, action: str, resource_type: str, resource_id: str, **details: Any) -> None:
        self.audits.append(
            {
                "action": action,
                "resource_type": resource_type,
                "resource_id": resource_id,
                "details": details,
            }
        )

    def _notify(self, title: str, resource_type: str, resource_id: str) -> None:
        self.notifications.insert(
            0,
            {
                "category": "release",
                "title": title,
                "resource_type": resource_type,
                "resource_id": resource_id,
            },
        )

    def _new_deployment(self, version: dict[str, Any], **extra: Any) -> dict[str, Any]:
        deployment = {
            "id": str(uuid.uuid4()),
            "app_version_id": version["id"],
            "version": version["version"],
            "environment": "test",
            "status": "queued",
            "triggered_by": "user",
            "rollback_from": None,
            "rollback_reason": None,
            "backup_path": None,
            "release_request_id": None,
            **extra,
        }
        self.deployments[deployment["id"]] = deployment
        return deployment

    def _switch_production(self, version: dict[str, Any]) -> None:
        self.app["current_version_id"] = version["id"]
        self.app["current_version"] = version["version"]
        self.app["status"] = "published"
        self.production_history.append(version["id"])

    # ---- 端點 ----

    def handle(self, request: Any) -> Any:
        method, path = request.method, request.url.path
        self.calls.append((method, path))
        query = dict(request.url.params)
        body = json.loads(request.content) if request.content else {}
        if method == "POST" and path == "/api/v1/auth/login":
            return self._ok({"access_token": "smoke-token", "expires_in": 900})
        if method == "GET" and re.fullmatch(r"/api/v1/projects/[^/]+/application", path):
            return self._ok(self.app)
        if method == "GET" and path == f"/api/v1/applications/{self.app_id}":
            return self._ok(self.app)
        if method == "GET" and path == f"/api/v1/applications/{self.app_id}/versions":
            return self._ok(list(reversed(self.versions)), meta={"total": len(self.versions)})
        m = re.fullmatch(r"/api/v1/app-versions/([^/]+)", path)
        if method == "GET" and m:
            return self._ok({"id": m.group(1), "dsl": self._example_dsl()})
        if method == "POST" and path == f"/api/v1/applications/{self.app_id}/deployments":
            return self._post_deployment(body)
        m = re.fullmatch(r"/api/v1/deployments/([^/]+)", path)
        if method == "GET" and m:
            return self._get_deployment(m.group(1))
        if method == "GET" and path == f"/api/v1/applications/{self.app_id}/deployments":
            rows = [
                d
                for d in reversed(list(self.deployments.values()))
                if d["environment"] == query.get("environment", d["environment"])
            ]
            return self._ok(rows, meta={"total": len(rows)})
        if method == "POST" and path == f"/api/v1/applications/{self.app_id}/qa/runs":
            return self._post_qa(body)
        m = re.fullmatch(r"/api/v1/qa/runs/([^/]+)", path)
        if method == "GET" and m:
            return self._get_qa(m.group(1))
        if method == "GET" and path == f"/api/v1/applications/{self.app_id}/test-cases":
            return self._ok(self._cases(query.get("version_id", "")))
        if method == "GET" and path == f"/api/v1/applications/{self.app_id}/releases/preview":
            return self._preview(query.get("version_id", ""))
        if method == "POST" and path == f"/api/v1/applications/{self.app_id}/releases":
            return self._post_release(body)
        m = re.fullmatch(r"/api/v1/releases/([^/]+)", path)
        if method == "GET" and m:
            return self._get_release(m.group(1))
        prod = f"/api/v1/applications/{self.app_id}/environments/production"
        if method == "GET" and path == f"{prod}/rollback-preview":
            return self._ok({"blocked": False, "schema_check": {"status": "planned"}})
        if method == "POST" and path == f"{prod}/rollback":
            return self._post_rollback(body)
        if method == "GET" and path == "/api/v1/audit-logs":
            rows = [
                a
                for a in reversed(self.audits)
                if a["resource_type"] == query.get("resource_type", a["resource_type"])
                and a["action"].startswith(query.get("action", ""))
            ]
            return self._ok(rows, meta={"total": len(rows)})
        if method == "GET" and path == "/api/v1/notifications":
            return self._ok(
                self.notifications, meta={"total": len(self.notifications), "unread": 0}
            )
        return self._error(404, "NOT_FOUND", f"假平台沒有這個端點：{method} {path}")

    def _example_dsl(self) -> dict[str, Any]:
        if self._dsl is None:
            try:
                import jb_one_dsl

                self._dsl = jb_one_dsl.mvp_example()
            except ImportError:
                self._dsl = {}
        return self._dsl

    def _post_deployment(self, body: dict[str, Any]) -> Any:
        version = self._version(body.get("app_version_id", ""))
        if version is None:
            return self._error(422, "VALIDATION_ERROR", "找不到這個版本")
        deployment = self._new_deployment(version)
        self.deployment_reads[deployment["id"]] = 0
        return self._ok(deployment, 202)

    def _get_deployment(self, deployment_id: str) -> Any:
        deployment = self.deployments.get(deployment_id)
        if deployment is None:
            return self._error(404, "NOT_FOUND", "找不到這筆部署")
        self.deployment_reads[deployment_id] = self.deployment_reads.get(deployment_id, 0) + 1
        if deployment["status"] == "queued" and self.deployment_reads[deployment_id] == 1:
            deployment["status"] = "running"
            return self._ok(deployment)
        if deployment["status"] in ("queued", "running"):
            self._finish_deployment(deployment)
        return self._ok(deployment)

    def _finish_deployment(self, deployment: dict[str, Any]) -> None:
        version = self._known_version(deployment["app_version_id"])
        deployment["status"] = "succeeded"
        if deployment["environment"] == "test":
            self.app["test_version_id"] = version["id"]
            self.app["test_environment_status"] = "succeeded"
            self.app["status"] = "testing" if not self.app["current_version_id"] else "published"
            return
        # 正式環境（手動回復）
        deployment["backup_path"] = f"/data/backups/apps/{self.app['code']}/{deployment['id']}.dump"
        self._switch_production(version)
        self._audit(
            "application.production_rolled_back",
            "application",
            self.app_id,
            deployment_id=deployment["id"],
        )
        for release in self.releases.values():
            if (
                release["status"] == "deployed"
                and release["version"]["id"] == deployment["rollback_from"]
            ):
                release["status"] = "rolled_back"
                self._audit("release.rolled_back", "release_request", release["id"])
        origin = self._known_version(deployment["rollback_from"])
        self._notify(
            f"［正式環境手動回復完成］{self.app['name']} "
            f"v{origin['version']} → v{version['version']}",
            "application",
            self.app_id,
        )

    def _post_qa(self, body: dict[str, Any]) -> Any:
        version = self._version(body.get("version_id", ""))
        if version is None:
            return self._error(422, "VALIDATION_ERROR", "找不到這個版本")
        if self.app["test_version_id"] != version["id"]:
            return self._error(409, "APP_NOT_DEPLOYED", "版本沒有成功部署到測試環境")
        run = {
            "id": str(uuid.uuid4()),
            "status": "queued",
            "app_version_id": version["id"],
            "reads": 0,
        }
        self.qa_runs[run["id"]] = run
        version["qa_status"] = "running"
        return self._ok({k: v for k, v in run.items() if k != "reads"}, 202)

    def _cases(self, version_id: str) -> list[dict[str, Any]]:
        try:
            import jb_one_dsl
            from jb_one_agents.agents.qa import generate_platform_cases

            cases = generate_platform_cases(jb_one_dsl.load_dsl(self._example_dsl()))
            rows = [{"type": c.type, "title": c.title, "source": "platform"} for c in cases]
        except ImportError:
            rows = [{"type": "api", "title": f"案例 {n}", "source": "platform"} for n in range(20)]
        return (
            rows
            if any(v["id"] == version_id and v["qa_status"] == "passed" for v in self.versions)
            else []
        )

    def _get_qa(self, run_id: str) -> Any:
        run = self.qa_runs.get(run_id)
        if run is None:
            return self._error(404, "NOT_FOUND", "找不到這次 QA 執行")
        run["reads"] += 1
        if run["status"] == "queued":
            run["status"] = "running"
        elif run["status"] == "running" and run["reads"] >= 2:
            run["status"] = "passed"
            version = self._known_version(run["app_version_id"])
            version["qa_status"] = "passed"
        cases = self._cases(run["app_version_id"]) if run["status"] == "passed" else []
        by_type: dict[str, dict[str, int]] = {}
        for case in cases:  # 和真實的 summary 一樣，只列有案例的類型
            counts = by_type.setdefault(
                case["type"], {"total": 0, "passed": 0, "failed": 0, "error": 0, "skipped": 0}
            )
            counts["total"] += 1
            counts["passed"] += 1
        summary = {
            "total": len(cases),
            "passed": len(cases),
            "failed": 0,
            "error": 0,
            "skipped": 0,
            "by_type": by_type,
            "failed_cases": [],
        }
        data = {k: v for k, v in run.items() if k != "reads"}
        return self._ok({**data, "summary": summary, "error_code": None, "results": []})

    def _preview(self, version_id: str) -> Any:
        version = self._version(version_id)
        if version is None:
            return self._error(422, "VALIDATION_ERROR", "找不到這個版本")
        gates = [
            {
                "key": "qa",
                "label": "QA",
                "passed": version["qa_status"] == "passed",
                "message": "QA 尚未通過",
            },
        ]
        ok = all(g["passed"] for g in gates)
        return self._ok(
            {
                "change_class": "dsl_only",
                "required_stages": ["owner"],
                "owner_auto_approved": True,
                "gates": gates,
                "gates_passed": ok,
                "can_request": ok,
            }
        )

    def _post_release(self, body: dict[str, Any]) -> Any:
        version = self._version(body.get("version_id", ""))
        if version is None:
            return self._error(422, "VALIDATION_ERROR", "找不到這個版本")
        if version["qa_status"] != "passed":
            return self._error(409, "RELEASE_GATE_FAILED", "QA 沒有通過")
        if any(r["status"] not in TERMINAL_RELEASE for r in self.releases.values()):
            return self._error(409, "RELEASE_IN_PROGRESS", "已有進行中的申請")
        release: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "status": "deploying",
            "change_class": "dsl_only",
            "version": {"id": version["id"], "version": version["version"]},
            "error_code": None,
            "deployment": None,
            "reads": 0,
        }
        self.releases[release["id"]] = release
        for action in ("release.requested", "release.owner_auto_approved"):
            self._audit(action, "release_request", release["id"])
        return self._ok(self._release_view(release), 201)

    def _release_view(self, release: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in release.items() if k != "reads"}

    def _get_release(self, release_id: str) -> Any:
        release = self.releases.get(release_id)
        if release is None:
            return self._error(404, "NOT_FOUND", "找不到這筆發布申請")
        release["reads"] += 1
        if release["status"] == "deploying" and release["reads"] >= 2:
            version = self._known_version(release["version"]["id"])
            first = not self.production_history
            deployment = self._new_deployment(
                version,
                environment="production",
                status="succeeded",
                triggered_by="release",
                release_request_id=release["id"],
                backup_path=None if first else f"/data/backups/apps/{self.app['code']}/x.dump",
            )
            self._switch_production(version)
            release["status"] = "deployed"
            release["deployment"] = deployment
            self._audit("release.deploying", "release_request", release["id"])
            self._audit("release.deployed", "release_request", release["id"])
            self._audit(
                "application.production_deployed",
                "application",
                self.app_id,
                deployment_id=deployment["id"],
            )
            self._notify(
                f"［發布］{self.app['name']} v{version['version']}：發布完成",
                "release_request",
                release["id"],
            )
        return self._ok(self._release_view(release))

    def _post_rollback(self, body: dict[str, Any]) -> Any:
        target = self._version(body.get("to_version_id", ""))
        if target is None:
            return self._error(422, "VALIDATION_ERROR", "找不到這個版本")
        if target["id"] not in self.production_history:
            return self._error(409, "CONFLICT", "目標從沒在正式環境部署成功過")
        if not body.get("reason"):
            return self._error(422, "VALIDATION_ERROR", "reason 必填")
        deployment = self._new_deployment(
            target,
            environment="production",
            rollback_from=self.app["current_version_id"],
            rollback_reason=body["reason"],
        )
        self.deployment_reads[deployment["id"]] = 0
        self._audit(
            "application.production_rollback_requested",
            "application",
            self.app_id,
            deployment_id=deployment["id"],
        )
        return self._ok(deployment, 202)

    # ---- worker 容器內的「人為健康檢查失敗」----

    def forced_failure(self, application_id: str, version_id: str) -> dict[str, Any]:
        version = self._known_version(version_id)
        if application_id != self.app_id:
            raise KeyError(application_id)
        previous = next(v for v in self.versions if v["id"] == self.app["current_version_id"])
        failed = self._new_deployment(
            version,
            environment="production",
            status="failed",
            triggered_by="maintenance",
            backup_path=f"/data/backups/apps/{self.app['code']}/f.dump",
        )
        auto = self._new_deployment(
            previous,
            environment="production",
            status="succeeded",
            triggered_by="auto_rollback",
            rollback_from=version["id"],
            rollback_reason="APP_HEALTH_CHECK_FAILED：phase5-smoke 人為製造的健康檢查失敗",
            backup_path=f"/data/backups/apps/{self.app['code']}/a.dump",
        )
        self._audit(
            "application.production_deployed",
            "application",
            self.app_id,
            deployment_id=failed["id"],
            result="failed",
        )
        self._audit(
            "application.production_rolled_back",
            "application",
            self.app_id,
            deployment_id=auto["id"],
        )
        self._notify(
            f"［正式環境部署當下自動回復完成］{self.app['name']} "
            f"v{version['version']} → v{previous['version']}",
            "application",
            self.app_id,
        )
        return {"id": failed["id"], "status": "failed"}


def open_fake_api(cfg: Config) -> tuple[Api, FakePlatform]:
    import httpx

    fake = FakePlatform()
    client = httpx.Client(
        base_url="http://platform.fake", transport=httpx.MockTransport(fake.handle)
    )
    api = Api(client)
    api.login(cfg.email or "smoke@example.com", cfg.password or "x")
    return api, fake


# ---------------------------------------------------------------- 進入點

LAST_FAKE: FakePlatform | None = None  # 測試用：最近一次離線執行的假平台（含請求紀錄）


async def run_all(cfg: Config) -> int:
    global LAST_FAKE
    report = Report()
    _print(
        "phase5-smoke："
        + "；".join(f"{name}＝{cfg.mode(name)}" for name in cfg.scenarios)
        + ("（--dry-run）" if cfg.dry_run else "")
    )
    api: Api | None = None
    fake: FakePlatform | None = None
    try:
        for scenario in cfg.scenarios:
            _print(f"\n▶ {scenario}（{cfg.mode(scenario)}）")
            try:
                if scenario == "scan-gate":
                    await scenario_scan_gate(cfg, report)
                    continue
                if api is None:
                    if cfg.platform:
                        api = open_real_api(cfg)
                    else:
                        api, fake = open_fake_api(cfg)
                        LAST_FAKE = fake
                if scenario == "qa":
                    scenario_qa(cfg, report, api)
                else:
                    forced = _forced_failure_runner(cfg, fake)
                    scenario_release(cfg, report, api, forced)
            except SmokeError as exc:
                if exc.exit_code == EXIT_ENV:
                    raise
                report.fail(f"{scenario}.error", str(exc))
    finally:
        if api is not None:
            api.client.close()
    report.summary()
    return EXIT_FAILED if report.failed else EXIT_OK


def _forced_failure_runner(
    cfg: Config, fake: FakePlatform | None
) -> Callable[[str, str], dict[str, Any]] | None:
    if fake is not None:
        return fake.forced_failure
    if cfg.worker_exec:
        return lambda app_id, version_id: run_worker_forced_failure(cfg, app_id, version_id)
    return None


def main(argv: Sequence[str], environ: Mapping[str, str] | None = None) -> int:
    environ = os.environ if environ is None else environ
    try:
        cfg = build_config(parse_args(argv), environ)
        if cfg.docker and "scan-gate" in cfg.scenarios:
            preflight = RealScanEnv(cfg, lambda _line: None)
            try:
                preflight.check()  # 缺 Docker、image 或 volume 在印出任何段落之前以 EXIT_ENV 回報
            finally:
                shutil.rmtree(preflight.tmp, ignore_errors=True)
        return asyncio.run(run_all(cfg))
    except SmokeError as exc:
        _print(f"錯誤：{exc}")
        return exc.exit_code
    except ImportError as exc:
        _print(
            f"錯誤：缺少相依套件（{exc.name}）；請在 apps/api 用 uv 執行：\n"
            "  cd apps/api && uv run --frozen python ../../scripts/phase5-smoke.py --dry-run"
        )
        return EXIT_ENV
    except KeyboardInterrupt:
        _print("已中止（真 Docker 段落建立的暫時 image 請 docker images | grep jb-one-p5-smoke）。")
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
