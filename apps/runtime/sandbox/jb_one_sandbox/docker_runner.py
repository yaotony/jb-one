"""Docker Sandbox runner（docker SDK）。

只有 sandbox-worker 會建立它；sandbox-worker 是唯一掛 Docker socket 的容器。

隔離（#40「Docker Sandbox」、docs/SECURITY.md）：
- 建置：用平台預製的 base image（`SANDBOX_PYTHON_IMAGE`／`SANDBOX_NODE_IMAGE`，固定 tag），
  以 build arg 換掉模板 Dockerfile 的 `PYTHON_IMAGE`／`UV_IMAGE`／`NODE_IMAGE`；`pull=False`
  （不從外部抓 image）、`network_mode=SANDBOX_BUILD_NETWORK`
  （預設 none，套件來自 base image 的離線快取），
  記憶體上限同檢查容器，總時限 `SANDBOX_BUILD_TIMEOUT_SECONDS`。
- 檢查：每組檢查一個用過即丟的容器（base image＋來源碼複本，uid 10001），`network_mode=none`；
  CPU、記憶體（不給 swap）、PID、時限由設定控制，`cap_drop=ALL`、`no-new-privileges`。
- 需要資料庫的測試（api 服務有 migration 或 `tests/synthetic_data.py`）：建一個 `internal=True`
  的專用網路（沒有對外路由），臨時啟動 PostgreSQL（資料在 tmpfs、密碼每次隨機），
  測試容器只接這個網路；  先跑 migration，再跑 `tests/synthetic_data.py` 灌合成資料，最後跑 pytest。
- 資安掃描（P5-c #74，`scan`）：`SANDBOX_SECURITY_IMAGE`（Semgrep、Trivy、gitleaks，鎖版本），
  每組一個用過即丟的容器：`network_mode=none`、uid 10001、唯讀 rootfs（只有 /tmp tmpfs 與
  放來源碼或 image tar 的匿名 volume `/workspace` 可寫）、`cap_drop=ALL`、`no-new-privileges`、
  資源上限同檢查容器。`trivy_image` 先確認弱點資料庫（`SANDBOX_TRIVY_DB_DIR` 的下載時間）
  沒有過期，再把 image `docker save` 成 tar 放進容器，並以唯讀方式掛 Trivy DB volume
  （`SANDBOX_TRIVY_DB_VOLUME`）。
- 清理：容器（連同匿名 volume，`v=True`）、網路在 `finally` 移除；
  `release` 移除 image 與暫存來源碼；
  每次建置前先清掉超過時限仍殘留、帶 `jb-one.sandbox` 標籤的容器與網路（worker 當掉時的遺留）。
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import re
import secrets
import shutil
import tarfile
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import docker
from docker.errors import APIError, DockerException, ImageNotFound, NotFound
from docker.models.containers import Container
from docker.types import Mount
from requests.exceptions import RequestException

from jb_one_git import GitClient
from jb_one_sandbox.errors import SandboxBuildError, SandboxSourceError, SandboxUnavailableError
from jb_one_sandbox.security import PARSERS, ScanOutputError, trivy_db_status
from jb_one_sandbox.settings import SandboxSettings
from jb_one_sandbox.source import fetch_service_source
from jb_one_sandbox.static_checks import redact_secrets, static_checks
from jb_one_sandbox.types import (
    GITLEAKS,
    SECURITY_CHECKS,
    SECURITY_DB_STALE,
    SEMGREP,
    TRIVY_IMAGE,
    BuiltImage,
    CheckResult,
    LogSink,
    Preview,
    ServiceSpec,
)

LABEL = "jb-one.sandbox"
LABEL_BUILD = "jb-one.sandbox.build-id"
LABEL_CREATED = "jb-one.sandbox.created-at"
LABEL_EXPIRES = "jb-one.sandbox.expires-at"
SANDBOX_UID = 10001
WORKSPACE = "/workspace"
MAX_DETAIL_LINES = 40
DEFAULT_PORTS = {"api": 8000, "page": 3000}

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# push 串流最後一行：`<tag>: digest: sha256:<hex> size: <n>`（經典 image store 另外有 aux.Digest，
# containerd image store 只有這一行）
_PUSH_DIGEST = re.compile(r"digest:\s*(sha256:[0-9a-f]{64})")
_BEGIN = re.compile(r"^::jb-one-begin::(?P<name>[a-z_]+)$")
_END = re.compile(r"^::jb-one-check::(?P<name>[a-z_]+)::(?P<code>\d+)$")
_INSTALL_FAILED = "::jb-one-install-failed::"

_PY_INSTALL = (
    "if [ -f uv.lock ]; then uv sync --frozen --offline; else uv sync --offline; fi"
    " > /tmp/install.log 2>&1 || { cat /tmp/install.log; echo '" + _INSTALL_FAILED + "'; exit 0; }"
)
_NODE_INSTALL = (
    "if [ -f pnpm-lock.yaml ]; then pnpm install --frozen-lockfile --offline;"
    " else pnpm install --offline; fi"
    " > /tmp/install.log 2>&1 || { cat /tmp/install.log; echo '" + _INSTALL_FAILED + "'; exit 0; }"
)
_RUN = (
    'run() { name=$1; shift; echo "::jb-one-begin::$name"; "$@" 2>&1; '
    'echo "::jb-one-check::$name::$?"; }'
)

# 每組檢查：（容器用途, 需要資料庫時接專用網路, 指令）
_PY_LINT = "\n".join(
    (
        "set -u",
        f"cd {WORKSPACE}",
        _PY_INSTALL,
        _RUN,
        "run ruff sh -c 'uv run --offline --no-sync ruff check . && "
        "uv run --offline --no-sync ruff format --check .'",
        "run mypy uv run --offline --no-sync mypy .",
    )
)
_PY_TEST = "\n".join(
    (
        "set -u",
        f"cd {WORKSPACE}",
        _PY_INSTALL,
        _RUN,
        "run pytest sh -c '"
        'if [ -n "${DATABASE_URL:-}" ] && [ -f alembic.ini ]; then '
        "uv run --offline --no-sync alembic upgrade head || exit 90; fi; "
        'if [ -n "${DATABASE_URL:-}" ] && [ -f tests/synthetic_data.py ]; then '
        "uv run --offline --no-sync python tests/synthetic_data.py || exit 91; fi; "
        "uv run --offline --no-sync pytest -q'",
    )
)
_NODE_LINT = "\n".join(
    (
        "set -u",
        f"cd {WORKSPACE}",
        _NODE_INSTALL,
        _RUN,
        "run eslint pnpm exec eslint .",
        "run tsc pnpm exec tsc --noEmit",
    )
)
_NODE_TEST = "\n".join(
    ("set -u", f"cd {WORKSPACE}", _NODE_INSTALL, _RUN, "run vitest pnpm exec vitest run")
)

_PHASES: dict[str, tuple[tuple[str, tuple[str, ...], str], ...]] = {
    "api": (("lint", ("ruff", "mypy"), _PY_LINT), ("test", ("pytest",), _PY_TEST)),
    "page": (("lint", ("eslint", "tsc"), _NODE_LINT), ("test", ("vitest",), _NODE_TEST)),
}

_EXIT_HINTS = {
    90: "migration 失敗（alembic upgrade head）",
    91: "灌合成資料失敗（tests/synthetic_data.py）",
    5: "沒有收集到任何測試",
    124: "逾時",
    137: "被中止（記憶體不足或逾時）",
}

ClientFactory = Callable[[SandboxSettings], docker.DockerClient]


def default_client(settings: SandboxSettings) -> docker.DockerClient:
    """連 DOCKER_HOST（預設 unix socket）；socket 讀取逾時取建置與檢查時限較大者。"""
    timeout = max(settings.sandbox_build_timeout_seconds, settings.sandbox_check_timeout_seconds)
    return docker.from_env(timeout=timeout + 60)


def needs_database(service: ServiceSpec, files: Mapping[str, str]) -> bool:
    if service.kind != "api":
        return False
    has_migration = any(
        path.startswith("migrations/versions/") and path.endswith(".py") for path in files
    )
    return has_migration or "tests/synthetic_data.py" in files


def workspace_tar(files: Mapping[str, str], root: str = "workspace") -> bytes:
    """來源碼打成 tar（放在 /workspace，擁有者 uid 10001）；給 `put_archive` 用。

    `root=""` 時不加最上層目錄（直接解到 `put_archive` 指定的目錄，例如掃描容器的
    /workspace volume）。
    """
    buffer = io.BytesIO()
    now = time.time()
    prefix = f"{root}/" if root else ""
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        directories = {root} if root else set()
        for path in files:
            parts = path.split("/")[:-1]
            for depth in range(1, len(parts) + 1):
                directories.add(prefix + "/".join(parts[:depth]))
        for directory in sorted(directories):
            info = tarfile.TarInfo(directory)
            info.type = tarfile.DIRTYPE
            info.mode = 0o755
            info.uid = info.gid = SANDBOX_UID
            info.mtime = now
            archive.addfile(info)
        for path, content in sorted(files.items()):
            data = content.encode("utf-8")
            info = tarfile.TarInfo(f"{prefix}{path}")
            info.size = len(data)
            info.mode = 0o644
            info.uid = info.gid = SANDBOX_UID
            info.mtime = now
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def parse_check_output(
    output: str, names: tuple[str, ...], *, timed_out: bool = False
) -> list[CheckResult]:
    """依 `::jb-one-begin::`／`::jb-one-check::` 標記把容器輸出切成每項檢查的結果。"""
    lines = output.splitlines()
    if _INSTALL_FAILED in output:
        tail = tuple(line for line in lines if line != _INSTALL_FAILED)[-MAX_DETAIL_LINES:]
        return [
            CheckResult(
                name,
                "failed",
                "安裝相依套件失敗：套件可能不在 base image 的離線快取，"
                "或 lockfile 與 pyproject 不一致",
                tail,
            )
            for name in names
        ]
    sections: dict[str, list[str]] = {}
    codes: dict[str, int] = {}
    current: str | None = None
    for line in lines:
        begin = _BEGIN.match(line)
        if begin:
            current = begin.group("name")
            sections[current] = []
            continue
        end = _END.match(line)
        if end:
            codes[end.group("name")] = int(end.group("code"))
            current = None
            continue
        if current is not None:
            sections[current].append(line)
    results: list[CheckResult] = []
    for name in names:
        detail = tuple(sections.get(name, []))[-MAX_DETAIL_LINES:]
        code = codes.get(name)
        if code is None:
            reason = "逾時，檢查沒有完成" if timed_out else "檢查沒有完成（容器提早結束）"
            results.append(CheckResult(name, "failed", reason, detail))
        elif code == 0:
            results.append(CheckResult(name, "passed", "通過"))
        else:
            hint = _EXIT_HINTS.get(code, f"結束代碼 {code}")
            results.append(CheckResult(name, "failed", f"未通過（{hint}）", detail))
    return results


# ---- 資安掃描（P5-c #74）----

SCAN_WORKSPACE = "/workspace"
TRIVY_CACHE = "/trivy-cache"
SEMGREP_RULES = "/opt/jb-one/semgrep-rules.yml"
_JSON_BEGIN = re.compile(r"^::jb-one-json-begin::(?P<name>[a-z_]+)$")
_JSON_END = re.compile(r"^::jb-one-json-end::(?P<name>[a-z_]+)$")
# 工具結束代碼：semgrep 0（沒有 --error 時有 finding 也是 0）／1；gitleaks、trivy 用 --exit-code 0。
# trivy 加 --ignore-unfixed（同 scripts/scan-images.sh 的政策）：上游還沒有修正版的弱點，
# Agent 與平台都修不了，擋下只會讓自動修正白跑；有修正版的照常判定。
_OK_CODES: dict[str, frozenset[int]] = {
    SEMGREP: frozenset({0, 1}),
    GITLEAKS: frozenset({0}),
    TRIVY_IMAGE: frozenset({0}),
}
_SCAN = (
    'scan() { name=$1; out=$2; shift 2; echo "::jb-one-begin::$name"; rm -f "$out"; '
    '"$@" > "/tmp/$name.log" 2>&1; code=$?; tail -n 20 "/tmp/$name.log"; '
    'echo "::jb-one-json-begin::$name"; if [ -f "$out" ]; then cat "$out"; echo; fi; '
    'echo "::jb-one-json-end::$name"; echo "::jb-one-check::$name::$code"; }'
)
_SCAN_COMMANDS: dict[str, str] = {
    SEMGREP: (
        f"scan semgrep /tmp/semgrep.json semgrep scan --config {SEMGREP_RULES} --metrics=off "
        f"--disable-version-check --json --output /tmp/semgrep.json --quiet {SCAN_WORKSPACE}"
    ),
    GITLEAKS: (
        f"scan gitleaks /tmp/gitleaks.json gitleaks dir {SCAN_WORKSPACE} --no-banner --redact "
        "--exit-code 0 --report-format json --report-path /tmp/gitleaks.json"
    ),
    TRIVY_IMAGE: (
        f"scan trivy_image /tmp/trivy.json trivy image --input {SCAN_WORKSPACE}/image.tar "
        f"--cache-dir {TRIVY_CACHE} --cache-backend memory --skip-db-update "
        "--skip-java-db-update --offline-scan --skip-version-check --scanners vuln "
        "--ignore-unfixed --format json --output /tmp/trivy.json --exit-code 0 "
        "--quiet --no-progress"
    ),
}


def scan_script(tools: Sequence[str]) -> str:
    return "\n".join(("set -u", "cd /tmp", _SCAN, *(_SCAN_COMMANDS[tool] for tool in tools)))


def scan_results_from_output(
    output: str, tools: Sequence[str], *, timed_out: bool = False, duration_ms: int = 0
) -> tuple[list[CheckResult], list[str]]:
    """依標記把掃描容器的輸出切成每項的結果；回傳（結果, 要寫進日誌的非 JSON 行）。"""
    logs: dict[str, list[str]] = {}
    payloads: dict[str, list[str]] = {}
    codes: dict[str, int] = {}
    log_lines: list[str] = []
    current: str | None = None
    in_json: str | None = None
    for line in output.splitlines():
        if in_json is not None:
            end = _JSON_END.match(line)
            if end and end.group("name") == in_json:
                in_json = None
            else:
                payloads.setdefault(in_json, []).append(line)
            continue
        begin = _BEGIN.match(line)
        if begin:
            current = begin.group("name")
            logs[current] = []
            continue
        json_begin = _JSON_BEGIN.match(line)
        if json_begin:
            in_json = json_begin.group("name")
            continue
        end_check = _END.match(line)
        if end_check:
            codes[end_check.group("name")] = int(end_check.group("code"))
            current = None
            continue
        log_lines.append(line)
        if current is not None:
            logs[current].append(line)
    share = duration_ms // max(len(tools), 1)
    results: list[CheckResult] = []
    for tool in tools:
        tail = tuple(logs.get(tool, []))[-MAX_DETAIL_LINES:]
        code = codes.get(tool)
        if code is None:
            reason = "逾時，掃描沒有完成" if timed_out else "掃描沒有完成（容器提早結束）"
            results.append(CheckResult(tool, "error", reason, tail, share))
            continue
        if code not in _OK_CODES[tool]:
            results.append(
                CheckResult(tool, "error", f"{tool} 執行失敗（結束代碼 {code}）", tail, share)
            )
            continue
        try:
            findings = PARSERS[tool]("\n".join(payloads.get(tool, [])))
        except ScanOutputError as exc:
            results.append(CheckResult(tool, "error", str(exc), tail, share))
            continue
        results.append(
            CheckResult(
                tool,
                "passed",
                f"掃描完成（{len(findings)} 項）",
                (),
                share,
                findings=tuple(findings),
            )
        )
    return results, log_lines


def write_image_archive(chunks: Iterable[bytes], target: Path) -> int:
    """把 `docker save` 的串流包成只有一個 image.tar 成員的 tar（`put_archive` 解到 /workspace）。

    大小要等串流結束才知道，所以先寫一個空白標頭，寫完再回頭補上。回傳 image.tar 的大小。
    """
    size = 0
    with target.open("w+b") as handle:
        handle.write(b"\0" * tarfile.BLOCKSIZE)
        for chunk in chunks:
            handle.write(chunk)
            size += len(chunk)
        handle.write(b"\0" * ((-size) % tarfile.BLOCKSIZE) + b"\0" * (2 * tarfile.BLOCKSIZE))
        info = tarfile.TarInfo("image.tar")
        info.size = size
        info.mode = 0o644
        info.uid = info.gid = SANDBOX_UID
        info.mtime = int(time.time())
        header = info.tobuf(format=tarfile.GNU_FORMAT)
        if len(header) != tarfile.BLOCKSIZE:  # 名稱固定很短，不會用到延伸標頭
            raise SandboxUnavailableError("無法產生 image 封存檔")
        handle.seek(0)
        handle.write(header)
    return size


def _expose_port(files: Mapping[str, str], kind: str) -> int:
    port = DEFAULT_PORTS.get(kind, 8000)
    for line in files.get("Dockerfile", "").splitlines():
        match = re.match(r"^\s*EXPOSE\s+(\d+)", line, re.IGNORECASE)
        if match:
            port = int(match.group(1))
    return port


class DockerSandboxRunner:
    def __init__(
        self,
        git: GitClient,
        log: LogSink,
        *,
        settings: SandboxSettings,
        client_factory: ClientFactory = default_client,
    ) -> None:
        self._git = git
        self._log_sink = log
        self._settings = settings
        self._client_factory = client_factory
        self._client: docker.DockerClient | None = None

    # ---- 共用 ----

    def _log(self, line: str) -> None:
        self._log_sink(redact_secrets(_ANSI.sub("", line)))

    def _docker(self) -> docker.DockerClient:
        if self._client is None:
            try:
                self._client = self._client_factory(self._settings)
                self._client.ping()
            except DockerException as exc:
                self._client = None
                raise SandboxUnavailableError(
                    f"連不上 Docker daemon（{type(exc).__name__}），"
                    "請確認 sandbox-worker 掛了 Docker socket"
                ) from None
        return self._client

    def _labels(self, service: ServiceSpec, **extra: str) -> dict[str, str]:
        return {
            LABEL: "1",
            LABEL_BUILD: service.build_id or "manual",
            LABEL_CREATED: str(int(time.time())),
            **extra,
        }

    def _container_options(self) -> dict[str, Any]:
        s = self._settings
        return {
            "mem_limit": s.memory_bytes,
            "memswap_limit": s.memory_bytes,  # 等於 mem_limit：不給 swap
            "nano_cpus": s.nano_cpus,
            "pids_limit": s.sandbox_pids_limit,
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
            "tmpfs": {"/tmp": "rw,nosuid,size=512m"},  # noqa: S108 - 容器內的 tmpfs，不是主機暫存目錄
        }

    def cleanup_stale(self, older_than_seconds: int | None = None) -> int:
        """移除超過時限仍殘留的 sandbox 容器與網路（worker 當掉時的遺留）；回傳移除數量。"""
        s = self._settings
        limit = older_than_seconds or (
            s.sandbox_build_timeout_seconds + 2 * s.sandbox_check_timeout_seconds + 300
        )
        cutoff = time.time() - limit
        client = self._docker()
        removed = 0
        for container in client.containers.list(all=True, filters={"label": LABEL}):
            labels = container.labels or {}
            expires = labels.get(LABEL_EXPIRES)
            created = int(labels.get(LABEL_CREATED, "0") or 0)
            stale = float(expires) < time.time() if expires else created < cutoff
            if stale:
                try:
                    container.remove(force=True, v=True)
                    removed += 1
                except (NotFound, APIError):
                    continue
        for network in client.networks.list(filters={"label": LABEL}):
            created = int((network.attrs.get("Labels") or {}).get(LABEL_CREATED, "0") or 0)
            if created < cutoff and not network.attrs.get("Containers"):
                try:
                    network.remove()
                    removed += 1
                except (NotFound, APIError):
                    continue
        return removed

    def _base_image(self, kind: str) -> str:
        image = (
            self._settings.sandbox_python_image
            if kind == "api"
            else self._settings.sandbox_node_image
        )
        try:
            self._docker().images.get(image)
        except ImageNotFound:
            raise SandboxUnavailableError(
                f"找不到 Sandbox base image {image}；請先在主機執行 make sandbox-images"
            ) from None
        return image

    # ---- build ----

    async def build(self, repo: str, commit: str, service: ServiceSpec) -> BuiltImage:
        s = self._settings
        self._log(f"取出 {repo}@{commit[:12]} 的 {service.path}/")
        files = await fetch_service_source(
            self._git,
            repo,
            commit,
            service.path,
            max_files=s.sandbox_max_source_files,
            max_bytes=s.sandbox_max_source_bytes,
        )
        if "Dockerfile" not in files:
            raise SandboxBuildError(f"{service.path}/ 沒有 Dockerfile")
        workdir = Path(s.sandbox_workdir) / f"build-{service.build_id or uuid.uuid4().hex}"
        source_dir = workdir / "src"
        try:
            await asyncio.to_thread(self._write_source, source_dir, files)
        except OSError as exc:
            raise SandboxUnavailableError(f"寫入暫存來源碼失敗（{type(exc).__name__}）") from None
        tag = f"{s.sandbox_image_prefix}/{service.name}:{commit[:12]}-{uuid.uuid4().hex[:8]}"
        try:
            digest = await asyncio.to_thread(self._build_image, source_dir, tag, service)
        except BaseException:
            shutil.rmtree(workdir, ignore_errors=True)
            raise
        return BuiltImage(
            reference=tag,
            digest=digest,
            service=service,
            commit=commit,
            files=files,
            workdir=str(workdir),
        )

    @staticmethod
    def _write_source(source_dir: Path, files: Mapping[str, str]) -> None:
        source_dir.mkdir(parents=True, exist_ok=True)
        root = source_dir.resolve()
        for path, content in files.items():
            target = (source_dir / path).resolve()
            if root not in target.parents:
                raise SandboxSourceError(f"不合法的檔案路徑：{path}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

    def _build_image(self, source_dir: Path, tag: str, service: ServiceSpec) -> str:
        s = self._settings
        client = self._docker()
        self.cleanup_stale()
        base = self._base_image(service.kind)
        buildargs = (
            {"PYTHON_IMAGE": base, "UV_IMAGE": base}
            if service.kind == "api"
            else {"NODE_IMAGE": base}
        )
        self._log(f"以 {base} 建置 image（網路：{s.sandbox_build_network}）")
        deadline = time.monotonic() + s.sandbox_build_timeout_seconds
        tail: list[str] = []
        try:
            stream = client.api.build(
                path=str(source_dir),
                tag=tag,
                buildargs=buildargs,
                network_mode=s.sandbox_build_network,
                pull=False,
                rm=True,
                forcerm=True,
                decode=True,
                labels=self._labels(service),
                container_limits={"memory": s.memory_bytes, "memswap": s.memory_bytes},
            )
            for chunk in stream:
                if time.monotonic() > deadline:
                    raise SandboxBuildError(
                        f"建置超過 {s.sandbox_build_timeout_seconds} 秒", details=tuple(tail)
                    )
                text = chunk.get("stream") or chunk.get("status") or ""
                for line in str(text).splitlines():
                    if line.strip():
                        self._log(line)
                        tail = [*tail[-(MAX_DETAIL_LINES - 1) :], redact_secrets(line)]
                error = chunk.get("error") or (chunk.get("errorDetail") or {}).get("message")
                if error:
                    message = redact_secrets(str(error))
                    self._log(f"建置失敗：{message}")
                    raise SandboxBuildError(f"建置失敗：{message}", details=tuple(tail))
            image = client.images.get(tag)
        except BaseException as exc:
            # 失敗（含逾時）時盡量刪掉可能已產生的 tag，image 不留在主機
            with contextlib.suppress(Exception):
                client.images.remove(tag, force=True)
            if isinstance(exc, SandboxBuildError | SandboxUnavailableError):
                raise
            if isinstance(exc, ImageNotFound):
                raise SandboxBuildError("建置沒有產生 image", details=tuple(tail)) from None
            if isinstance(exc, APIError | DockerException | RequestException):
                raise SandboxBuildError(
                    f"建置失敗（{type(exc).__name__}）", details=tuple(tail)
                ) from None
            raise
        digest = str(image.id)
        self._log(f"image 建置完成 {digest}")
        return digest

    # ---- checks ----

    async def run_checks(self, image: BuiltImage, service: ServiceSpec) -> list[CheckResult]:
        results = static_checks(image.files)
        for result in results:
            self._log(f"{result.name}: {result.status}（{result.summary}）")
        results.extend(await asyncio.to_thread(self._run_tool_checks, image, service))
        return results

    def _run_tool_checks(self, image: BuiltImage, service: ServiceSpec) -> list[CheckResult]:
        client = self._docker()
        base = self._base_image(service.kind)
        session = uuid.uuid4().hex[:12]
        containers: list[Container] = []
        network_name: str | None = None
        results: list[CheckResult] = []
        try:
            database_url: str | None = None
            if needs_database(service, image.files):
                network_name = f"jb-one-sbx-{session}"
                client.networks.create(
                    network_name, driver="bridge", internal=True, labels=self._labels(service)
                )
                database_url = self._start_database(client, service, network_name, containers)
            archive = workspace_tar(image.files)
            for phase, names, script in _PHASES[service.kind]:
                use_db = phase == "test" and database_url is not None
                results.extend(
                    self._run_phase(
                        client,
                        base,
                        service,
                        session,
                        phase,
                        names,
                        script,
                        archive,
                        containers,
                        network=network_name if use_db else None,
                        database_url=database_url if use_db else None,
                    )
                )
        except SandboxUnavailableError:
            raise
        except (APIError, DockerException, RequestException) as exc:
            done = {r.name for r in results}
            for _, phase_names, _ in _PHASES[service.kind]:
                for name in phase_names:
                    if name not in done:
                        results.append(
                            CheckResult(name, "failed", f"Sandbox 執行失敗（{type(exc).__name__}）")
                        )
        finally:
            self._cleanup(client, containers, network_name)
        return results

    def _start_database(
        self,
        client: docker.DockerClient,
        service: ServiceSpec,
        network: str,
        containers: list[Container],
    ) -> str:
        """在專用網路啟動臨時 PostgreSQL（資料在 tmpfs、密碼每次隨機）；回傳連線字串。"""
        s = self._settings
        name = f"{network}-db"
        password = secrets.token_hex(16)
        self._log("啟動測試用臨時 PostgreSQL（sandbox 專用網路，無對外路由）")
        container = client.containers.run(
            s.sandbox_postgres_image,
            name=name,
            detach=True,
            network=network,
            environment={
                "POSTGRES_USER": "sandbox",
                "POSTGRES_PASSWORD": password,
                "POSTGRES_DB": "sandbox",
            },
            labels=self._labels(service),
            mem_limit=s.memory_bytes,
            memswap_limit=s.memory_bytes,
            nano_cpus=s.nano_cpus,
            pids_limit=s.sandbox_pids_limit,
            security_opt=["no-new-privileges:true"],
            tmpfs={"/var/lib/postgresql": "rw,size=512m"},
        )
        containers.append(container)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            code, _ = container.exec_run(["pg_isready", "-U", "sandbox", "-d", "sandbox"])
            if code == 0:
                return f"postgresql://sandbox:{password}@{name}:5432/sandbox"
            time.sleep(1)
        raise SandboxUnavailableError("測試用 PostgreSQL 60 秒內沒有就緒")

    def _run_phase(
        self,
        client: docker.DockerClient,
        base: str,
        service: ServiceSpec,
        session: str,
        phase: str,
        names: tuple[str, ...],
        script: str,
        archive: bytes,
        containers: list[Container],
        *,
        network: str | None,
        database_url: str | None,
    ) -> list[CheckResult]:
        s = self._settings
        environment = {"HOME": "/tmp", "CI": "1", "NEXT_TELEMETRY_DISABLED": "1"}  # noqa: S108
        if database_url is not None:
            environment["DATABASE_URL"] = database_url
        options = self._container_options()
        if network is None:
            options["network_mode"] = "none"
        else:
            options["network"] = network
        container = client.containers.create(
            base,
            command=["sh", "-c", script],
            name=f"jb-one-sbx-{session}-{phase}",
            user=f"{SANDBOX_UID}:{SANDBOX_UID}",
            working_dir="/",
            environment=environment,
            labels=self._labels(service),
            **options,
        )
        containers.append(container)
        container.put_archive("/", archive)
        self._log(f"執行 {phase}：{'、'.join(names)}（網路：{network or 'none'}）")
        started = time.monotonic()
        container.start()
        timed_out = False
        try:
            container.wait(timeout=s.sandbox_check_timeout_seconds)
        except Exception:  # requests 的逾時例外（ReadTimeout／ConnectionError）
            timed_out = True
            with contextlib.suppress(NotFound, APIError):
                container.kill()
        output = container.logs(stdout=True, stderr=True).decode("utf-8", errors="replace")
        output = redact_secrets(_ANSI.sub("", output))
        for line in output.splitlines():
            self._log(line)
        elapsed = int((time.monotonic() - started) * 1000)
        results = parse_check_output(output, names, timed_out=timed_out)
        return [
            CheckResult(r.name, r.status, r.summary, r.details, elapsed // len(names))
            for r in results
        ]

    def _cleanup(
        self, client: docker.DockerClient, containers: list[Container], network: str | None
    ) -> None:
        for container in containers:
            try:
                container.remove(force=True, v=True)
            except (NotFound, APIError):
                continue
        if network is not None:
            try:
                client.networks.get(network).remove()
            except (NotFound, APIError):
                self._log(f"移除網路 {network} 失敗，會在下次建置時清理")

    # ---- 資安掃描（P5-c #74）----

    async def scan(
        self,
        image: BuiltImage,
        service: ServiceSpec,
        *,
        tools: Sequence[str] = SECURITY_CHECKS,
    ) -> list[CheckResult]:
        results = await asyncio.to_thread(self._scan, image, service, tuple(tools))
        for result in results:
            self._log(
                f"{result.name}: {result.status}（{result.summary}；{len(result.findings)} 項）"
            )
        return results

    def _scan(
        self, image: BuiltImage, service: ServiceSpec, tools: tuple[str, ...]
    ) -> list[CheckResult]:
        source_tools = tuple(t for t in tools if t in (SEMGREP, GITLEAKS))
        results: dict[str, CheckResult] = {}
        if source_tools:
            for result in self._scan_source(image, service, source_tools):
                results[result.name] = result
        if TRIVY_IMAGE in tools:
            results[TRIVY_IMAGE] = self._scan_image(image, service)
        return [results[tool] for tool in tools if tool in results]

    def _security_image(self) -> str:
        reference = self._settings.sandbox_security_image
        try:
            self._docker().images.get(reference)
        except ImageNotFound:
            raise SandboxUnavailableError(
                f"找不到資安掃描 image {reference}；請先在主機執行 make sandbox-images"
            ) from None
        return reference

    def _scan_container(
        self,
        service: ServiceSpec,
        tools: tuple[str, ...],
        archive: Any,
        *,
        mounts: list[Mount],
    ) -> list[CheckResult]:
        """啟動一個掃描容器（無網路、唯讀、非 root），放入 `archive`、跑完收結果、移除容器。"""
        s = self._settings
        client = self._docker()
        reference = self._security_image()
        options = self._container_options()
        name = f"jb-one-scan-{uuid.uuid4().hex[:12]}"
        try:
            container = client.containers.create(
                reference,
                command=["sh", "-c", scan_script(tools)],
                name=name,
                user=f"{SANDBOX_UID}:{SANDBOX_UID}",
                working_dir="/tmp",  # noqa: S108 - 容器內的 tmpfs
                environment={
                    "HOME": "/tmp",  # noqa: S108 - 容器內的 tmpfs
                    "XDG_CACHE_HOME": "/tmp/.cache",  # noqa: S108
                    "SEMGREP_SEND_METRICS": "off",
                    "SEMGREP_ENABLE_VERSION_CHECK": "0",
                    "TRIVY_NO_PROGRESS": "true",
                },
                labels=self._labels(service),
                network_mode="none",
                read_only=True,
                mounts=[Mount(target=SCAN_WORKSPACE, source=None, type="volume"), *mounts],
                **options,
            )
        except (APIError, DockerException, RequestException) as exc:
            return [
                CheckResult(tool, "error", f"無法建立掃描容器（{type(exc).__name__}）")
                for tool in tools
            ]
        try:
            container.put_archive(SCAN_WORKSPACE, archive)
            self._log(f"執行資安掃描：{'、'.join(tools)}（網路：none）")
            started = time.monotonic()
            container.start()
            timed_out = False
            try:
                container.wait(timeout=s.sandbox_scan_timeout_seconds)
            except Exception:  # requests 的逾時例外
                timed_out = True
                with contextlib.suppress(NotFound, APIError):
                    container.kill()
            output = container.logs(stdout=True, stderr=True).decode("utf-8", errors="replace")
            elapsed = int((time.monotonic() - started) * 1000)
            results, lines = scan_results_from_output(
                _ANSI.sub("", output), tools, timed_out=timed_out, duration_ms=elapsed
            )
            for line in lines:
                self._log(line)
            return results
        except (APIError, DockerException, RequestException) as exc:
            return [
                CheckResult(tool, "error", f"掃描容器執行失敗（{type(exc).__name__}）")
                for tool in tools
            ]
        finally:
            with contextlib.suppress(NotFound, APIError):
                container.remove(force=True, v=True)

    def _scan_source(
        self, image: BuiltImage, service: ServiceSpec, tools: tuple[str, ...]
    ) -> list[CheckResult]:
        return self._scan_container(service, tools, workspace_tar(image.files, root=""), mounts=[])

    def _scan_image(self, image: BuiltImage, service: ServiceSpec) -> CheckResult:
        s = self._settings
        status = trivy_db_status(s.sandbox_trivy_db_dir, s.security_db_max_age_hours)
        if not status.fresh:
            self._log(status.message)
            return CheckResult(
                TRIVY_IMAGE,
                "error",
                status.message,
                (status.message,),
                error_code=SECURITY_DB_STALE,
            )
        workdir = Path(image.workdir or Path(s.sandbox_workdir) / f"scan-{uuid.uuid4().hex}")
        archive_path = workdir / "image-scan.tar"
        try:
            workdir.mkdir(parents=True, exist_ok=True)
            chunks = self._docker().images.get(image.reference).save(named=True)
            size = write_image_archive(chunks, archive_path)
            self._log(f"image 封存完成（{size // (1024 * 1024)} MB），交給 trivy 掃描")
            with archive_path.open("rb") as handle:
                (result,) = self._scan_container(
                    service,
                    (TRIVY_IMAGE,),
                    handle,
                    mounts=[
                        Mount(
                            target=TRIVY_CACHE,
                            source=s.sandbox_trivy_db_volume,
                            type="volume",
                            read_only=True,
                        )
                    ],
                )
            return result
        except (OSError, APIError, DockerException, RequestException) as exc:
            return CheckResult(
                TRIVY_IMAGE, "error", f"無法匯出 image 給 trivy（{type(exc).__name__}）"
            )
        finally:
            archive_path.unlink(missing_ok=True)
            if image.workdir is None:
                shutil.rmtree(workdir, ignore_errors=True)

    # ---- preview ----

    async def start_preview(self, image: BuiltImage) -> Preview:
        return await asyncio.to_thread(self._start_preview, image)

    def _start_preview(self, image: BuiltImage) -> Preview:
        s = self._settings
        client = self._docker()
        try:
            client.networks.get(s.sandbox_preview_network)
        except NotFound:
            client.networks.create(
                s.sandbox_preview_network,
                driver="bridge",
                internal=True,
                labels={LABEL: "preview", LABEL_CREATED: "0"},
            )
        expires = datetime.now(UTC) + timedelta(seconds=s.sandbox_preview_ttl_seconds)
        name = f"jb-one-preview-{image.service.name.replace('_', '-')}-{uuid.uuid4().hex[:8]}"
        options = self._container_options()
        client.containers.run(
            image.reference,
            name=name,
            detach=True,
            network=s.sandbox_preview_network,
            read_only=True,
            labels=self._labels(image.service, **{LABEL_EXPIRES: str(int(expires.timestamp()))}),
            **options,
        )
        port = _expose_port(image.files, image.service.kind)
        return Preview(url=f"http://{name}:{port}", handle=name, expires_at=expires)

    async def stop_preview(self, preview: Preview) -> None:
        def stop() -> None:
            try:
                self._docker().containers.get(preview.handle).remove(force=True, v=True)
            except NotFound:
                return

        await asyncio.to_thread(stop)

    # ---- push（P4-f #54）----

    async def push(self, image: BuiltImage, repository: str) -> str:
        return await asyncio.to_thread(self._push, image, repository)

    def _push(self, image: BuiltImage, repository: str) -> str:
        client = self._docker()
        tag = image.commit[:12] or "release"
        self._log(f"推送 image 到 {repository}:{tag}")
        try:
            client.images.get(image.reference).tag(repository, tag=tag)
            digest: str | None = None
            for chunk in client.api.push(repository, tag=tag, stream=True, decode=True):
                error = chunk.get("error") or (chunk.get("errorDetail") or {}).get("message")
                if error:
                    raise SandboxUnavailableError(f"推送 image 失敗：{redact_secrets(str(error))}")
                aux = chunk.get("aux") or {}
                if isinstance(aux, dict) and str(aux.get("Digest", "")).startswith("sha256:"):
                    digest = str(aux["Digest"])
                elif digest is None and (
                    found := _PUSH_DIGEST.search(str(chunk.get("status", "")))
                ):
                    digest = found.group(1)
        except SandboxUnavailableError:
            raise
        except (APIError, DockerException, RequestException) as exc:
            raise SandboxUnavailableError(f"推送 image 失敗（{type(exc).__name__}）") from None
        finally:
            with contextlib.suppress(Exception):
                client.images.remove(f"{repository}:{tag}")
        if digest is None:
            raise SandboxUnavailableError("推送 image 後沒有取得 registry 的 digest")
        self._log(f"image 已推送 {repository}@{digest}")
        return f"{repository}@{digest}"

    # ---- release ----

    async def release(self, image: BuiltImage) -> None:
        def remove() -> None:
            if self._client is not None:
                with contextlib.suppress(NotFound, APIError):
                    self._client.images.remove(image.reference, force=True)
            if image.workdir:
                shutil.rmtree(image.workdir, ignore_errors=True)

        await asyncio.to_thread(remove)

    async def aclose(self) -> None:
        if self._client is not None:
            await asyncio.to_thread(self._client.close)
            self._client = None
