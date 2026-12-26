"""程式碼服務完整流程的真實環境 smoke test（P4-c #51 起；P4-h #58 擴充成完整流程）。

**CI 不跑**，owner 驗收時手動執行。腳本在同一個程序內，把平台「程式碼服務」的完整流程串一遍，
使用的是和平台同一份程式（`jb_one_agents` 的 Agent 與工具、`jb_one_git` 的 Gitea client、
`jb_one_sandbox` 的 Docker runner 與 container 啟動參數），不經過平台的 api 與資料庫：

    1 contract   服務合約（Architect Agent A03）
    2 repo       Gitea：建 repo、main 分支保護、只限該 repo 的 Agent token
    3 code       A05／A06／A07 在 feature branch 寫程式、開 PR、Sandbox 建置與品質檢查（含自動修正）
    4 merge      合併閘門＋管理 token 合併 PR（鎖 head commit、force_merge）＋ Gitea 狀態檢查
    5 release    main commit 建正式 image、推到 registry（digest 鎖定）
    6 deploy     依 digest 啟動服務 container（非 root、唯讀、internal 網路）、健康檢查、簽章請求
    7 upgrade    v2：改一行程式碼 → PR → 建置 → 合併 → 新 image → 部署新版、切換後移除舊版
    8 rollback   新版起不來時只移除新 container（舊版繼續服務）；再手動回復到 v1（從 registry 拉）

沒有的環境就略過對應段落（印出 SKIP 與原因），略過不算失敗。三個「真」的環境各用一個旗標啟用，
必須先設 `JB_ONE_CODE_SERVICE_SMOKE=1`（沒設就直接結束，避免誤跑；腳本會真的建 image 與容器）：

- `JB_ONE_SMOKE_GITEA=1`：真 Gitea。需要 `GITEA_URL`（主機上是 http://127.0.0.1:3001）與
  `GITEA_ADMIN_TOKEN`（`make gitea-admin-token`）。管理 token 只用來建臨時 repo、分支保護、
  Agent token 與合併 PR；其餘一律用只限該 repo 的 Agent token（與 sandbox-worker 相同）。
  沒設旗標用記憶體假 Gitea（`--fake-git` 也是強制用假的）。
- `JB_ONE_SMOKE_DOCKER=1`：真 Docker。需要 `make sandbox-images` 建好的 base image
  （tag 與 `SANDBOX_PYTHON_IMAGE`、`SANDBOX_NODE_IMAGE` 一致）與主機 Docker。啟用後第 3 段用真的
  Sandbox 建置與檢查，並執行第 5～8 段（腳本自己起一個臨時 registry 與 internal 網路，結束後移除；
  `--registry host:port` 可改用現成的 registry，例如 compose 的 127.0.0.1:5001）。
  沒設旗標時第 3 段用假 Sandbox（腳本化的通過結果），第 5～8 段略過。
- `JB_ONE_SMOKE_MODEL=1`：真模型。需要 `ANTHROPIC_API_KEY`（只在本程序讀，經 AI Gateway 遮罩與預算；
  **會花錢**）。啟用後第 1 段由 Architect Agent 依 `--request` 產出服務合約、第 3 段由 A05／A06／A07
  依合約寫程式（失敗時自動修正）。沒設旗標時合約與程式碼都是腳本化的（固定的假模型回覆），同一條流程照走，
  所以不花錢也能驗證 Gitea、Docker 與平台流程本身。

    cd apps/api
    # 離線（假 Gitea、假 Sandbox、腳本化模型）：只驗證腳本與流程的接線
    JB_ONE_CODE_SERVICE_SMOKE=1 uv run --frozen python ../../scripts/code-service-smoke.py
    # 真 Gitea＋真 Docker，模型仍是腳本化（不花錢）
    JB_ONE_CODE_SERVICE_SMOKE=1 JB_ONE_SMOKE_GITEA=1 JB_ONE_SMOKE_DOCKER=1 \\
        GITEA_URL=http://127.0.0.1:3001 GITEA_ADMIN_TOKEN=... \\
        uv run --frozen python ../../scripts/code-service-smoke.py --kind api
    # 再加上真模型（花錢）
    ... JB_ONE_SMOKE_MODEL=1 ANTHROPIC_API_KEY=... \\
        uv run --frozen python ../../scripts/code-service-smoke.py --request "每週算工時匯出 Excel"

結束代碼：0＝執行到的段落全部通過；1＝有段落失敗；2＝環境不完整（沒設總旗標、旗標啟用了但缺設定、
Docker 或 base image 不可用）。臨時 repo（`smoke_<隨機>`）留在 Gitea 方便檢查，不需要時到網頁刪除；
臨時 registry、網路與 container 一律在結束時移除（`--keep` 保留，方便除錯）。

不涵蓋（只有 pytest 以假實作驗證）：平台的資料庫狀態機（`app_versions`、`deployments`、
`applications.test_version_id` 切換、`waiting_secrets`）與 api 代理；腳本只驗證 Git、Docker、
container 與簽章這些「真的外部系統」的部分。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import secrets
import socket
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import docker
from docker.errors import DockerException, ImageNotFound, NotFound
from pydantic import SecretStr

from jb_one_agents.agents import ContextDocument, ConversationMessage, ProjectContext
from jb_one_agents.agents.architect.contract import (
    SUBMIT_CONTRACT_TOOL_NAME,
    ServiceContractOutput,
    parse_service_contract,
    run_contract_agent,
)
from jb_one_agents.agents.backend import run_backend_agent
from jb_one_agents.agents.code import AWAITING_MERGE, run_build_stage
from jb_one_agents.agents.database import run_database_agent
from jb_one_agents.agents.frontend import run_frontend_agent
from jb_one_agents.testing import (
    InMemoryAgentRuntime,
    InMemoryCodeRuntime,
    code_turn,
    sample_api_service,
    sample_contract,
    sample_page_service,
)
from jb_one_codegen import derive_app_signing_key
from jb_one_codegen.signing import sign_headers
from jb_one_git import GitClient, GiteaClient, GiteaSettings, GitError
from jb_one_git.testing import FakeGitClient
from jb_one_llm.providers import AnthropicProvider
from jb_one_llm.testing import FakeProvider, FakeStep, gateway_test_settings, make_test_gateway
from jb_one_sandbox import (
    ContainerSpec,
    ContainerStartError,
    DockerContainerRuntime,
    DockerSandboxRunner,
    HealthResult,
    SandboxError,
    SandboxSettings,
    ServiceSpec,
    load_sandbox_settings,
    service_base_url,
    service_container_name,
    service_fingerprint,
)
from jb_one_sandbox.testing import FakeSandbox

FLAG = "JB_ONE_CODE_SERVICE_SMOKE"
FLAG_GITEA = "JB_ONE_SMOKE_GITEA"
FLAG_DOCKER = "JB_ONE_SMOKE_DOCKER"
FLAG_MODEL = "JB_ONE_SMOKE_MODEL"
CONTEXT = "jb-one/checks"
REGISTRY_IMAGE = "registry:3.1.5"
SMOKE_LABEL = "jb-one.smoke"
DIGEST_LABEL = "jb-one.image-digest"
REPOSITORY_PREFIX = "jb-one-apps"
USER_ID = "11111111-1111-1111-1111-111111111111"
DEPARTMENT_ID = "22222222-2222-2222-2222-222222222222"
PLATFORM_SECRET = secrets.token_hex(24)  # 每次執行隨機產生的假主金鑰
DEFAULT_REQUEST = "每週自動依規則計算各部門工時並產出可下載的 Excel"
EXIT_OK, EXIT_FAILED, EXIT_ENV = 0, 1, 2

# 腳本化模型寫入的程式碼（真模型時由 Agent 自己寫）
API_ROUTES = '''"""合約端點（smoke 腳本化實作）。"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()


@router.get("/items", summary="列出項目")
async def list_items() -> dict[str, object]:
    """列出項目（smoke：固定回一筆）。"""
    return {"success": True, "data": [{"id": 1, "name": "smoke"}]}
'''
API_TEST = '''"""端點測試（smoke 腳本化實作）。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from service.main import create_app
from service.settings import Settings
from service.signature import sign_headers

KEY = "test-signing-key-" + "0123456789abcdef" * 2
SERVICE = "__SERVICE__"


def _client() -> TestClient:
    settings = Settings(
        jb_one_app_code="demo_app", jb_one_service_name=SERVICE, jb_one_signing_key=KEY
    )
    return TestClient(create_app(settings))


def _signed() -> dict[str, str]:
    return sign_headers(
        KEY,
        user_id="11111111-1111-1111-1111-111111111111",
        department_id="22222222-2222-2222-2222-222222222222",
        app_code="demo_app",
        service=SERVICE,
    )


def test_list_items() -> None:
    response = _client().get("/items", headers=_signed())

    assert response.status_code == 200
    assert response.json()["data"][0]["name"] == "smoke"


def test_list_items_requires_a_signature() -> None:
    assert _client().get("/items").status_code == 401
'''
PAGE_PAGE = """import { headers } from "next/headers";

import { identityFromHeaders } from "@/lib/identity";

// 每個請求都帶不同的使用者身分，不能靜態化
export const dynamic = "force-dynamic";

export default async function HomePage() {
  const identity = identityFromHeaders(await headers());
  return (
    <main>
      <h1>Smoke v1</h1>
      <p>目前使用者：{identity?.userId ?? "未知"}</p>
    </main>
  );
}
"""
PRD = (
    "# 工時管理 PRD\n\n## 目標\n每週自動依規則計算各部門工時並產出可下載的 Excel。\n\n"
    "## 功能需求\n- FR-001 員工在應用內填報工時（表單，DSL 可涵蓋）\n"
    "- FR-002 每週排程彙總各部門工時並提供 Excel 下載（需要程式碼服務）\n"
)


def _print(message: str) -> None:
    print(message, flush=True)


@dataclass
class Report:
    """每個段落的結果：ok／fail／skip。"""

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

    @property
    def failed(self) -> bool:
        return any(status == "fail" for _, status, _ in self.rows)

    def summary(self) -> None:
        _print("\n── 結果 ──")
        for segment in dict.fromkeys(name for name, _, _ in self.rows):
            rows = [(status, detail) for name, status, detail in self.rows if name == segment]
            statuses = {status for status, _ in rows}
            if "fail" in statuses:
                _print(f"  {segment:10} ✗ 失敗")
            elif "ok" in statuses:
                skipped = [d for s, d in rows if s == "skip"]
                _print(f"  {segment:10} ✓ 通過" + (f"（{skipped[0]}）" if skipped else ""))
            else:
                _print(f"  {segment:10} ↷ 略過（{rows[0][1]}）")


@dataclass
class Config:
    kind: str
    request: str
    gitea: bool
    docker: bool
    model: bool
    registry: str | None
    keep: bool
    verbose: bool
    skip_upgrade: bool


@dataclass
class ServiceRelease:
    """一個服務在某個版本的 image 與 container。"""

    name: str
    kind: str
    port: int
    image: str
    digest: str
    container: str = ""


# ---- Docker 輔助（只有 JB_ONE_SMOKE_DOCKER=1 才會用到） ----


class DockerEnv:
    def __init__(self, settings: SandboxSettings, smoke_id: str, registry: str | None) -> None:
        self.client = docker.from_env(timeout=120)
        self.settings = settings
        self.smoke_id = smoke_id
        self.network = f"jb-one-smoke-{smoke_id}"
        self.registry = registry

    def check(self) -> list[str]:
        try:
            self.client.ping()
        except DockerException as exc:
            return [f"連不上 Docker daemon（{type(exc).__name__}）"]
        problems: list[str] = []
        for image in (self.settings.sandbox_python_image, self.settings.sandbox_node_image):
            try:
                self.client.images.get(image)
            except ImageNotFound:
                problems.append(f"找不到 base image {image}（先執行 make sandbox-images）")
        return problems

    def labels(self) -> dict[str, str]:
        return {SMOKE_LABEL: self.smoke_id}

    def create_network(self) -> None:
        # internal：沒有對外路由，與平台的 code-services 網路一樣
        self.client.networks.create(
            self.network, driver="bridge", internal=True, labels=self.labels()
        )

    def start_registry(self) -> str:
        if self.registry:
            return self.registry
        try:
            self.client.images.get(REGISTRY_IMAGE)
        except ImageNotFound:
            self.client.images.pull(REGISTRY_IMAGE)
        # 固定一個主機 port：Docker Desktop 對「動態指派」的 port，daemon 自己推送 image 時連不到
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = int(probe.getsockname()[1])
        self.client.containers.run(
            REGISTRY_IMAGE,
            name=f"jb-one-smoke-registry-{self.smoke_id}",
            detach=True,
            ports={"5000/tcp": ("127.0.0.1", port)},
            environment={"OTEL_TRACES_EXPORTER": "none"},
            labels=self.labels(),
        )
        address = f"127.0.0.1:{port}"
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                urllib.request.urlopen(f"http://{address}/v2/", timeout=2).close()
            except (urllib.error.URLError, OSError):
                time.sleep(0.5)
            else:
                self.registry = address
                return address
        raise RuntimeError("臨時 registry 沒有在 30 秒內啟動")

    def probe(self, url: str, headers: Mapping[str, str] | None = None) -> tuple[int, str]:
        """在同一個 internal 網路的一次性容器裡打 URL（主機連不到 internal 網路）。"""
        code = (
            "import json, sys, urllib.error, urllib.request\n"
            "req = urllib.request.Request(sys.argv[1], headers=json.loads(sys.argv[2]))\n"
            "try:\n"
            "    r = urllib.request.urlopen(req, timeout=5)\n"
            "    print(json.dumps({'status': r.status, 'body': r.read(2000).decode()}))\n"
            "except urllib.error.HTTPError as e:\n"
            "    print(json.dumps({'status': e.code, 'body': e.read(2000).decode()}))\n"
            "except Exception as e:\n"
            "    print(json.dumps({'status': 0, 'body': type(e).__name__}))\n"
        )
        container = self.client.containers.create(
            self.settings.sandbox_python_image,
            ["-c", code, url, json.dumps(dict(headers or {}))],
            entrypoint=["python"],
            network=self.network,
            labels=self.labels(),
        )
        try:
            container.start()
            container.wait(timeout=30)
            output = container.logs(stdout=True, stderr=False)
        finally:
            container.remove(force=True, v=True)
        data = json.loads(output.decode().strip().splitlines()[-1])
        return int(data["status"]), str(data["body"])

    def cleanup(self) -> None:
        for container in self.client.containers.list(
            all=True, filters={"label": f"{SMOKE_LABEL}={self.smoke_id}"}
        ):
            with contextlib.suppress(DockerException):
                container.remove(force=True, v=True)
        if self.registry:  # 從臨時 registry 拉回來的 image（依 digest，沒有 tag）
            prefix = f"{self.registry}/"
            for image in self.client.images.list():
                digests = image.attrs.get("RepoDigests") or []
                if image.id and any(str(d).startswith(prefix) for d in digests):
                    with contextlib.suppress(DockerException):
                        self.client.images.remove(image.id, force=True)
        with contextlib.suppress(DockerException):
            self.client.networks.get(self.network).remove()
        self.client.close()


class ProbeContainerRuntime(DockerContainerRuntime):
    """啟動沿用平台的 `DockerContainerRuntime`；健康檢查改從同一個 internal 網路的容器發出。"""

    def __init__(self, env: DockerEnv) -> None:
        super().__init__(lambda: env.client, poll_seconds=1.0)
        self._env = env

    async def check_health(self, url: str, timeout_seconds: float) -> HealthResult:
        deadline = time.monotonic() + timeout_seconds
        while True:
            status, body = await asyncio.to_thread(self._env.probe, url)
            if 200 <= status < 300:
                return HealthResult(True, f"HTTP {status}")
            detail = f"HTTP {status}" if status else f"連不上（{body}）"
            if time.monotonic() >= deadline:
                return HealthResult(False, f"{timeout_seconds:g} 秒內沒有通過健康檢查（{detail}）")
            await asyncio.sleep(1.0)


# ---- 2 repo：Gitea ----


async def make_repo(cfg: Config, report: Report) -> tuple[GitClient, GitClient, str] | None:
    """建臨時 repo＋分支保護＋Agent token；回傳（管理 client, Agent client, repo）。"""
    segment = "repo"
    _print("\n▶ 2 repo：Gitea 應用 repo")
    name = f"smoke_{secrets.token_hex(4)}"
    if not cfg.gitea:
        fake = FakeGitClient()
        info = await fake.create_repo(name)
        await fake.protect_branch(info.full_name, "main", required_status_contexts=(CONTEXT,))
        report.skip(segment, f"沒有設 {FLAG_GITEA}=1，改用記憶體假 Gitea（{info.full_name}）")
        return fake, fake, info.full_name
    url = os.environ["GITEA_URL"].strip()
    token = os.environ["GITEA_ADMIN_TOKEN"].strip()
    admin = GiteaClient(GiteaSettings(gitea_url=url, gitea_admin_token=SecretStr(token)))
    try:
        info = await admin.create_repo(name, description="code-service-smoke 臨時 repo")
        await admin.protect_branch(info.full_name, "main", required_status_contexts=(CONTEXT,))
        agent_token = await admin.create_repo_token(info.full_name)
    except GitError as exc:
        report.fail(segment, f"Gitea 失敗：{exc.message}")
        await admin.aclose()
        return None
    agent = GiteaClient(
        GiteaSettings(gitea_url=url, gitea_admin_token=SecretStr(agent_token.token))
    )
    report.ok(
        segment, f"repo {info.full_name}（main 分支保護 {CONTEXT}、Agent token 只限這個 repo）"
    )
    return admin, agent, info.full_name


# ---- 模型：腳本化或真的 ----


def scripted_contract(cfg: Config) -> dict[str, Any]:
    if cfg.kind == "api":
        services = [
            sample_api_service(
                "smoke_api",
                title="Smoke API",
                purpose="smoke 用的 api 服務",
                tables=[],
                required_secrets=[],
                endpoints=[{"method": "GET", "path": "/items", "summary": "列出項目"}],
            )
        ]
    else:
        page = sample_page_service("smoke_page", routes=[{"path": "/", "title": "Smoke"}])
        page.pop("api_service", None)
        services = [page]
    return sample_contract(*services, summary=f"smoke：{cfg.kind} 服務")


def scripted_code_files(kind: str, service: str) -> dict[str, str]:
    if kind == "api":
        return {
            f"{service}/service/routes/contract.py": API_ROUTES,
            f"{service}/tests/test_items.py": API_TEST.replace("__SERVICE__", service),
        }
    return {f"{service}/app/page.tsx": PAGE_PAGE}


def make_gateway(cfg: Config, steps: list[FakeStep]) -> Any:
    if cfg.model:
        key = os.environ["ANTHROPIC_API_KEY"].strip()
        settings = gateway_test_settings(
            anthropic_api_key=SecretStr(key),
            ai_request_timeout_seconds=180.0,
            ai_retry_base_delay_seconds=1.0,
            ai_retry_max_delay_seconds=8.0,
        )
        return make_test_gateway(providers=[AnthropicProvider(key)], settings=settings)
    return make_test_gateway(providers=[FakeProvider(steps)])


# ---- 1 contract ----


async def segment_contract(cfg: Config, report: Report) -> ServiceContractOutput | None:
    segment = "contract"
    _print("\n▶ 1 contract：服務合約（Architect Agent A03）")
    steps = [
        FakeStep.reply(
            "",
            tool_calls=[("toolu_contract", SUBMIT_CONTRACT_TOOL_NAME, scripted_contract(cfg))],
            input_tokens=2000,
            output_tokens=900,
        )
    ]
    runtime = InMemoryAgentRuntime(
        make_gateway(cfg, steps),
        messages=[
            ConversationMessage("user", cfg.request),
            ConversationMessage("agent", "需求分析完成"),
        ],
        agent_code="A03",
        project_context=ProjectContext(
            previous=(ContextDocument(uuid.uuid4(), "prd", 1, "draft", content=PRD),)
        ),
        budget_tokens=200_000,
        retries=2,
    )
    runtime.stage = "architecture"
    if not cfg.model:
        report.skip(segment, f"沒有設 {FLAG_MODEL}=1，合約由腳本化的假模型提交")
    try:
        result = await run_contract_agent(runtime)
    except Exception as exc:  # smoke：任何失敗都要明確回報
        report.fail(segment, f"服務合約失敗：{type(exc).__name__}：{exc}")
        return None
    [doc] = runtime.documents
    assert doc.structured is not None  # noqa: S101
    contract = parse_service_contract(doc.structured)
    names = "、".join(f"{s.name}（{s.kind}）" for s in contract.services) or "（沒有服務）"
    report.ok(segment, f"合約 v{doc.version}：{names}；Token {runtime.used_tokens}")
    if not contract.services:
        report.skip(segment, "合約沒有任何服務：程式碼階段整段略過（與平台一致）")
        return None
    if result.waiting_user:
        report.ok(segment, "合約進入 waiting_user（等 Project Owner 確認）；smoke 視為已確認")
    return contract


# ---- 3 code ----


async def segment_code(
    cfg: Config,
    report: Report,
    contract: ServiceContractOutput,
    git: GitClient,
    repo: str,
    app_code: str,
    runner_factory: Callable[[GitClient, Callable[[str], None]], Any],
    logs: list[str],
) -> list[dict[str, Any]] | None:
    """A05／A06／A07、PR、建置與品質檢查；回傳每個服務的 PR（建置通過的 commit）。"""
    segment = "code"
    _print("\n▶ 3 code：Agent 寫程式、開 PR、Sandbox 建置與品質檢查")
    steps = [
        code_turn(scripted_code_files(s.kind, s.name), "smoke 實作")
        for s in contract.services
        if not cfg.model
    ]
    runtime = InMemoryCodeRuntime(
        make_gateway(cfg, steps),
        git=git,
        runner_factory=runner_factory,
        contract=contract,
        repo=repo,
        app_code=app_code,
        retries=3,
        budget_tokens=2_000_000 if cfg.model else 200_000,
        build_log=logs,
    )
    if not cfg.model:
        report.skip(segment, f"沒有設 {FLAG_MODEL}=1，程式碼由腳本化的假模型寫入")
    try:
        runtime.stage, runtime.agent_code = "database", "A05"
        await run_database_agent(runtime)
        runtime.stage, runtime.agent_code = "backend", "A06"
        await run_backend_agent(runtime)
        runtime.stage, runtime.agent_code = "frontend", "A07"
        await run_frontend_agent(runtime)
        runtime.stage, runtime.agent_code = "build", "A11"
        result = await run_build_stage(runtime)
    except Exception as exc:
        report.fail(segment, f"程式碼階段失敗：{type(exc).__name__}：{exc}")
        _print_failed_builds(runtime)
        return None
    for build in runtime.builds:
        marks = "、".join(f"{c.name}{'✓' if c.status == 'passed' else '✗'}" for c in build.checks)
        report.ok(segment, f"{build.service} attempt {build.attempt}：{build.status}（{marks}）")
    if result.data.get("code_status") != AWAITING_MERGE:
        report.fail(segment, f"建置與檢查階段沒有停在待合併：{result.data.get('code_status')}")
        _print_failed_builds(runtime)
        return None
    pulls: list[dict[str, Any]] = list(result.data["pull_requests"])
    for pull in pulls:
        report.ok(
            segment,
            f"PR #{pull['pr_number']}（{pull['service']}，{pull['branch']}，"
            f"commit {str(pull['commit'])[:12]}）",
        )
    tool_calls = len([e for e in runtime.logs if e["type"] == "tool"])
    report.ok(segment, f"Agent 工具呼叫 {tool_calls} 次；Token {runtime.used_tokens}")
    return pulls


def _print_failed_builds(runtime: InMemoryCodeRuntime) -> None:
    for build in [b for b in runtime.builds if b.status == "failed"][-2:]:
        _print(f"    建置 {build.service} attempt {build.attempt}：{build.error_message}")
        for check in build.failed_checks:
            _print(f"      ✗ {check.name}：{check.summary}")
            for line in check.details[-12:]:
                _print(f"        {line}")


# ---- 4 merge ----


async def segment_merge(
    report: Report,
    admin: GitClient,
    agent: GitClient,
    repo: str,
    pulls: list[dict[str, Any]],
    label: str,
) -> str | None:
    """合併閘門＋管理 token 合併（鎖 head commit、force）；回傳 main 的 commit。"""
    segment = "merge" if label == "v1" else f"merge({label})"
    _print(f"\n▶ 4 merge：合併 PR（{label}）")
    for pull in pulls:
        number, commit = int(pull["pr_number"]), str(pull["commit"])
        try:
            current = await agent.get_pr(repo, number)
            if current.head_sha != commit:
                report.fail(
                    segment, f"PR #{number} 的 head（{current.head_sha[:12]}）不是建置過的 commit"
                )
                return None
            await agent.set_status(
                repo, commit, "success", context=CONTEXT, description="smoke：檢查通過"
            )
            merged = await admin.merge_pr(repo, number, force=True, head_commit_id=commit)
        except GitError as exc:
            report.fail(segment, f"合併 PR #{number} 失敗：{exc.message}")
            return None
        report.ok(
            segment, f"PR #{number} 已合併（merge commit {str(merged.merge_commit_sha)[:12]}）"
        )
    main = await admin.resolve_ref(repo, "main")
    report.ok(segment, f"main 目前在 {main[:12]}")
    return main


# ---- 5～8：registry、container、升級與回復 ----


class Stack:
    """第 5～8 段共用：registry、網路、container runtime。"""

    def __init__(self, env: DockerEnv, agent: GitClient, repo: str, app_code: str) -> None:
        self.env = env
        self.agent = agent
        self.repo = repo
        self.app_code = app_code
        self.runtime = ProbeContainerRuntime(env)
        self.key = derive_app_signing_key(PLATFORM_SECRET, app_code)
        self.runners: list[DockerSandboxRunner] = []

    def runner(self, log: Callable[[str], None]) -> DockerSandboxRunner:
        runner = DockerSandboxRunner(self.agent, log, settings=self.env.settings)
        self.runners.append(runner)
        return runner

    async def release(
        self, report: Report, label: str, services: list[ServiceSpec], commit: str, logs: list[str]
    ) -> dict[str, ServiceRelease] | None:
        """5 release：main commit 建正式 image 並推到 registry（不跑品質檢查，與平台一致）。"""
        segment = "release" if label == "v1" else f"release({label})"
        _print(f"\n▶ 5 release：正式 image 推到 registry（{label}）")
        released: dict[str, ServiceRelease] = {}
        runner = self.runner(logs.append)
        for service in services:
            started = time.monotonic()
            repository = f"{self.env.registry}/{REPOSITORY_PREFIX}/{self.app_code}/{service.name}"
            try:
                image = await runner.build(self.repo, commit, service)
                try:
                    ref = await runner.push(image, repository)
                finally:
                    await runner.release(image)
            except SandboxError as exc:
                report.fail(
                    segment, f"{service.name} 的正式 image 失敗（{exc.code}）：{exc.message}"
                )
                return None
            port = 8000 if service.kind == "api" else 3000
            released[service.name] = ServiceRelease(
                service.name, service.kind, port, ref, ref.rsplit("@", 1)[1]
            )
            report.ok(
                segment,
                f"{service.name}：{ref.rsplit('/', 1)[1]}（{time.monotonic() - started:.0f} 秒）",
            )
        return released

    def environment(self, rel: ServiceRelease, api_url: str | None) -> dict[str, str]:
        env = {
            "JB_ONE_APP_CODE": self.app_code,
            "JB_ONE_SERVICE_NAME": rel.name,
            "JB_ONE_SIGNING_KEY": self.key,
            "PORT": str(rel.port),
        }
        if rel.kind == "page" and api_url:
            env["API_SERVICE_URL"] = api_url
        return env

    def spec(self, rel: ServiceRelease, environment: dict[str, str]) -> ContainerSpec:
        name = service_container_name(
            self.app_code, rel.name, service_fingerprint(rel.digest, environment)
        )
        return ContainerSpec(
            name=name,
            image=rel.image,
            port=rel.port,
            network=self.env.network,
            environment=environment,
            labels={SMOKE_LABEL: self.env.smoke_id, DIGEST_LABEL: rel.digest},
        )

    async def start_version(
        self, report: Report, segment: str, label: str, releases: dict[str, ServiceRelease]
    ) -> bool:
        """6 deploy：依 digest 啟動 container，健康檢查通過、簽章請求正確。"""
        _print(f"\n▶ 6 deploy：啟動服務 container（{label}）")
        api_url: str | None = None
        for rel in sorted(releases.values(), key=lambda r: r.kind != "api"):
            spec = self.spec(rel, self.environment(rel, api_url))
            rel.container = spec.name
            try:
                await self.runtime.start(spec)
            except ContainerStartError as exc:
                report.fail(segment, f"{rel.name} 啟動失敗：{exc.message}")
                return False
            url = service_base_url(spec.name, rel.port)
            health = await self.runtime.check_health(f"{url}/healthz", 90)
            if not health.ok:
                report.fail(segment, f"{rel.name} 健康檢查失敗：{health.detail}")
                return False
            if rel.kind == "api":
                api_url = url
            report.ok(segment, f"{rel.name}：{spec.name} 健康（{health.detail}）")
            if not await asyncio.to_thread(self._verify_identity, report, segment, rel, url):
                return False
        return True

    def _verify_identity(self, report: Report, segment: str, rel: ServiceRelease, url: str) -> bool:
        path = "/whoami" if rel.kind == "api" else "/"
        headers = sign_headers(
            self.key,
            user_id=USER_ID,
            department_id=DEPARTMENT_ID,
            app_code=self.app_code,
            service=rel.name,
        )
        status, body = self.env.probe(f"{url}{path}", headers)
        if status != 200:
            report.fail(segment, f"{rel.name} 簽章請求回 {status}：{body[:120]}")
            return False
        if rel.kind == "api" and USER_ID not in body:
            report.fail(segment, f"{rel.name} /whoami 沒有回傳簽章裡的使用者身分：{body[:120]}")
            return False
        anonymous, _ = self.env.probe(f"{url}{path}")
        if anonymous != 401:
            report.fail(segment, f"{rel.name} 沒有簽章的請求應回 401，實際 {anonymous}")
            return False
        report.ok(segment, f"{rel.name}：簽章請求 200、沒有簽章 401")
        return True

    async def stop_version(self, releases: dict[str, ServiceRelease]) -> None:
        for rel in releases.values():
            if rel.container:
                await self.runtime.remove(rel.container)

    def verify_isolation(
        self, report: Report, segment: str, releases: dict[str, ServiceRelease]
    ) -> None:
        for rel in releases.values():
            attrs = self.env.client.containers.get(rel.container).attrs
            host = attrs["HostConfig"]
            published = [p for p, b in (attrs["NetworkSettings"]["Ports"] or {}).items() if b]
            problems = []
            if attrs["Config"]["User"] != "10001:10001":
                problems.append(f"user={attrs['Config']['User']}")
            if not host["ReadonlyRootfs"]:
                problems.append("rootfs 不是唯讀")
            if host["CapDrop"] != ["ALL"]:
                problems.append(f"cap_drop={host['CapDrop']}")
            if published:
                problems.append(f"發布了主機 port {published}")
            networks = list(attrs["NetworkSettings"]["Networks"])
            if networks != [self.env.network]:
                problems.append(f"網路 {networks}")
            if problems:
                report.fail(segment, f"{rel.name} container 隔離不符：{'；'.join(problems)}")
            else:
                report.ok(
                    segment,
                    f"{rel.name} container：user 10001、唯讀、cap_drop ALL、不發布 port、"
                    "只接 internal 網路",
                )

    async def aclose(self) -> None:
        for runner in self.runners:
            await runner.aclose()


async def v2_change(
    agent: GitClient, repo: str, services: list[ServiceSpec]
) -> list[dict[str, Any]]:
    """用 Agent token 在 feature branch 加一行註解（不經模型）並開 PR；格式同 Agent 開的 PR。"""
    pulls: list[dict[str, Any]] = []
    for service in services:
        if service.kind == "api":
            path, line = f"{service.name}/service/routes/contract.py", "# smoke v2"
        else:
            path, line = f"{service.name}/app/page.tsx", "// smoke v2"
        content = await agent.read_file(repo, path, "main")
        branch = f"smoke/v2-{service.name}"
        await agent.commit_files(
            repo, branch, {path: f"{content.rstrip()}\n\n\n{line}\n"}, "smoke：v2"
        )
        pull = await agent.open_pr(repo, head=branch, title=f"smoke v2 {service.name}")
        pulls.append({"service": service.name, "pr_number": pull.number, "branch": branch})
    return pulls


async def upgrade_and_rollback(
    cfg: Config,
    report: Report,
    stack: Stack,
    admin: GitClient,
    services: list[ServiceSpec],
    v1: dict[str, ServiceRelease],
    logs: list[str],
) -> bool:
    agent, repo, env = stack.agent, stack.repo, stack.env
    # 7 upgrade：v2
    _print("\n▶ 7 upgrade：v2（改一行程式碼 → PR → 建置 → 合併 → 新 image → 部署）")
    v2_pulls = await v2_change(agent, repo, services)
    runner = stack.runner(logs.append)
    for pull, service in zip(v2_pulls, services, strict=True):
        commit = await agent.resolve_ref(repo, pull["branch"])
        image = await runner.build(repo, commit, service)
        try:
            results = await runner.run_checks(image, service)
        finally:
            await runner.release(image)
        failed = [r for r in results if r.status == "failed"]
        if failed:
            report.fail(
                "upgrade", f"v2 {service.name} 檢查失敗：{'、'.join(r.name for r in failed)}"
            )
            return False
        pull["commit"] = commit
        report.ok("upgrade", f"v2 {service.name}：PR #{pull['pr_number']} 檢查全部通過")
    main2 = await segment_merge(report, admin, agent, repo, v2_pulls, "v2")
    if main2 is None:
        return False
    v2 = await stack.release(report, "v2", services, main2, logs)
    if v2 is None:
        return False
    for name, rel in v2.items():
        if rel.digest == v1[name].digest:
            report.fail("upgrade", f"{name} v2 的 digest 與 v1 相同，image 沒有變")
            return False
    if not await stack.start_version(report, "upgrade", "v2", v2):
        return False
    await stack.stop_version(v1)  # 切換之後才移除舊版（與平台的清理工作一致）
    report.ok("upgrade", "v2 健康、v1 container 已移除")

    # 8 rollback：新版起不來 → 只移除新 container；再手動回復到 v1
    _print("\n▶ 8 rollback：新版起不來時退回、手動回復到 v1")
    for name, rel in v2.items():
        # 簽章金鑰太短 → 服務啟動就退出（見模板的 settings 驗證），模擬「新版起不來」
        bad = {**stack.environment(rel, None), "JB_ONE_SIGNING_KEY": "too-short"}
        spec = stack.spec(rel, bad)
        try:
            await stack.runtime.start(spec)
        except ContainerStartError as exc:
            report.fail("rollback", f"{name} 壞版本沒有啟動：{exc.message}")
            return False
        health = await stack.runtime.check_health(
            f"{service_base_url(spec.name, rel.port)}/healthz", 8
        )
        await stack.runtime.remove(spec.name)  # 只移除這次新建的 container
        if health.ok:
            report.fail("rollback", f"{name} 的壞版本居然通過了健康檢查")
            return False
        status, _ = await asyncio.to_thread(
            env.probe, f"{service_base_url(rel.container, rel.port)}/healthz"
        )
        if status != 200:
            report.fail("rollback", f"{name} 的 v2 在壞版本失敗後不再健康（HTTP {status}）")
            return False
        report.ok("rollback", f"{name}：壞版本健康檢查失敗（{health.detail}）並已移除，v2 仍健康")
    # 手動回復：本機的 v1 image 先清掉，container 會依 digest 從 registry 拉回來
    for rel in v1.values():
        with contextlib.suppress(NotFound, DockerException):
            env.client.images.remove(rel.image, force=True)
    if not await stack.start_version(report, "rollback", "v1（回復）", v1):
        return False
    stack.verify_isolation(report, "rollback", v1)
    await stack.stop_version(v2)
    for name, rel in v1.items():
        attrs = env.client.containers.get(rel.container).attrs
        if attrs["Config"]["Labels"].get(DIGEST_LABEL) != rel.digest:
            report.fail("rollback", f"{name} 回復後的 digest 不是 v1")
            return False
    report.ok("rollback", "回復到 v1：依 digest 從 registry 拉回、健康、v2 已移除")
    return not report.failed


# ---- 主流程 ----


async def run(cfg: Config) -> int:
    report = Report()
    smoke_id = secrets.token_hex(4)
    started = time.monotonic()
    env: DockerEnv | None = None
    admin: GitClient | None = None
    agent: GitClient | None = None
    stack: Stack | None = None
    logs: list[str] = []
    try:
        if cfg.docker:
            env = DockerEnv(load_sandbox_settings(), smoke_id, cfg.registry)
            problems = env.check()
            if problems:
                for line in problems:
                    _print(f"環境不完整：{line}")
                env = None
                return EXIT_ENV

        contract = await segment_contract(cfg, report)
        if contract is None:
            return EXIT_FAILED if report.failed else EXIT_OK

        made = await make_repo(cfg, report)
        if made is None:
            return EXIT_FAILED
        admin, agent, repo = made
        app_code = repo.split("/")[-1]

        runner_factory: Callable[[GitClient, Callable[[str], None]], Any]
        if env is not None:
            stack = Stack(env, agent, repo, app_code)
            real_stack = stack

            def runner_factory(git: GitClient, log: Callable[[str], None]) -> Any:
                return real_stack.runner(log)

        else:
            runner_factory = FakeSandbox().factory

        pulls = await segment_code(
            cfg, report, contract, agent, repo, app_code, runner_factory, logs
        )
        if pulls is None:
            return EXIT_FAILED
        main = await segment_merge(report, admin, agent, repo, pulls, "v1")
        if main is None:
            return EXIT_FAILED

        if stack is None or env is None:
            for segment in ("release", "deploy", "upgrade", "rollback"):
                report.skip(segment, f"沒有設 {FLAG_DOCKER}=1，不啟動 registry 與服務 container")
            return EXIT_OK

        env.create_network()
        _print(f"\n臨時 registry {env.start_registry()}、internal 網路 {env.network}")
        services = [ServiceSpec(s.name, s.kind) for s in contract.services]
        v1 = await stack.release(report, "v1", services, main, logs)
        if v1 is None or not await stack.start_version(report, "deploy", "v1", v1):
            return EXIT_FAILED
        stack.verify_isolation(report, "deploy", v1)
        if report.failed:
            return EXIT_FAILED
        if cfg.skip_upgrade:
            for segment in ("upgrade", "rollback"):
                report.skip(segment, "指定了 --skip-upgrade")
            return EXIT_OK
        ok = await upgrade_and_rollback(cfg, report, stack, admin, services, v1, logs)
        return EXIT_OK if ok else EXIT_FAILED
    except GitError as exc:
        report.fail("error", f"Git 失敗：{exc.message}")
        return EXIT_FAILED
    except SandboxError as exc:
        report.fail("error", f"Sandbox 失敗（{exc.code}）：{exc.message}")
        return EXIT_ENV if exc.code == "SANDBOX_UNAVAILABLE" else EXIT_FAILED
    finally:
        if cfg.verbose:
            for line in logs[-200:]:
                _print(f"  │ {line}")
        report.summary()
        if stack is not None:
            await stack.aclose()
        if env is not None and not cfg.keep:
            env.cleanup()
        for client in {id(c): c for c in (admin, agent) if c is not None}.values():
            await client.aclose()
        _print(f"\n耗時 {time.monotonic() - started:.1f} 秒")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="程式碼服務完整流程 smoke test（CI 不跑）")
    parser.add_argument(
        "--kind", choices=("api", "page"), default="api", help="腳本化模式的服務種類"
    )
    parser.add_argument(
        "--request", default=DEFAULT_REQUEST, help="真模型時交給 Architect Agent 的需求"
    )
    parser.add_argument("--fake-git", action="store_true", help="強制用記憶體假 Gitea")
    parser.add_argument("--registry", help="用現成的 registry（host:port）；預設自己起一個臨時的")
    parser.add_argument(
        "--skip-upgrade", action="store_true", help="略過第 7、8 段（v2 升級與回復）"
    )
    parser.add_argument(
        "--keep", action="store_true", help="結束時保留臨時 container 與網路（除錯用）"
    )
    parser.add_argument("--verbose", action="store_true", help="結束時印出建置日誌")
    return parser.parse_args(argv)


def build_config(args: argparse.Namespace) -> Config | None:
    gitea = os.environ.get(FLAG_GITEA) == "1" and not args.fake_git
    model = os.environ.get(FLAG_MODEL) == "1"
    required: list[str] = []
    if gitea:
        required += ["GITEA_URL", "GITEA_ADMIN_TOKEN"]
    if model:
        required.append("ANTHROPIC_API_KEY")
    missing = [name for name in required if not os.environ.get(name, "").strip()]
    if missing:
        _print(f"旗標已啟用但缺少環境變數：{'、'.join(missing)}")
        return None
    return Config(
        kind=args.kind,
        request=args.request,
        gitea=gitea,
        docker=os.environ.get(FLAG_DOCKER) == "1",
        model=model,
        registry=args.registry,
        keep=args.keep,
        verbose=args.verbose,
        skip_upgrade=args.skip_upgrade,
    )


def main(argv: list[str]) -> int:
    if os.environ.get(FLAG) != "1":
        _print(
            f"沒有設定 {FLAG}=1，不執行（這個腳本會真的建 Docker image 與容器、呼叫 Gitea 與模型）"
        )
        return EXIT_ENV
    cfg = build_config(parse_args(argv))
    if cfg is None:
        return EXIT_ENV
    _print(
        f"Gitea：{'真' if cfg.gitea else '假'}；Docker：{'真' if cfg.docker else '略過／假'}；"
        f"模型：{'真（花錢）' if cfg.model else '腳本化'}"
    )
    return asyncio.run(run(cfg))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
