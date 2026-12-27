"""資安掃描（P5-c #74）：工具輸出解析、弱點資料庫新鮮度、假實作的腳本化、Docker 實作的容器參數。

真 Docker、真 Semgrep／Trivy／gitleaks 不在測試裡跑（CI 不碰 Docker）；Docker 實作用 MagicMock
的 docker client 驗證「無網路、唯讀、非 root、Trivy DB 唯讀掛載」這些容器參數與輸出解析。
"""

from __future__ import annotations

import json
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from jb_one_git.testing import FakeGitClient
from jb_one_sandbox import (
    GITLEAKS,
    SECURITY_CHECKS,
    SECURITY_DB_STALE,
    SEMGREP,
    TRIVY_DB_MARKER,
    TRIVY_IMAGE,
    BuiltImage,
    CheckResult,
    DockerSandboxRunner,
    SandboxSettings,
    SandboxUnavailableError,
    ScanFinding,
    ScanOutputError,
    ServiceSpec,
    finding_line,
    parse_gitleaks,
    parse_semgrep,
    parse_trivy,
    severity_counts,
    trivy_db_status,
    write_trivy_db_marker,
)
from jb_one_sandbox.docker_runner import (
    SCAN_WORKSPACE,
    TRIVY_CACHE,
    scan_results_from_output,
    scan_script,
    write_image_archive,
)
from jb_one_sandbox.testing import FakeSandbox, Script

SEMGREP_OUTPUT = {
    "results": [
        {
            "check_id": "opt.jb-one.py-eval-exec",
            "path": "/workspace/app/main.py",
            "start": {"line": 12, "col": 5},
            "extra": {"message": "不可對任何字串使用 eval", "severity": "ERROR"},
        },
        {
            "check_id": "opt.jb-one.py-tempfile-mktemp",
            "path": "/workspace/app/util.py",
            "start": {"line": 3},
            "extra": {"message": "mktemp 有 race condition", "severity": "WARNING"},
        },
        {
            "check_id": "x.info-rule",
            "path": "app/x.py",
            "start": {"line": 1},
            "extra": {"message": "提示", "severity": "INFO"},
        },
    ],
    "errors": [],
}
TRIVY_OUTPUT = {
    "Results": [
        {
            "Target": "app (python-pkg)",
            "Class": "lang-pkgs",
            "Vulnerabilities": [
                {
                    "VulnerabilityID": "CVE-2026-0001",
                    "PkgName": "jinja2",
                    "PkgPath": "opt/venv/lib/python3.13/site-packages/jinja2",
                    "InstalledVersion": "3.1.4",
                    "FixedVersion": "3.1.6",
                    "Severity": "CRITICAL",
                    "Title": "sandbox breakout",
                },
                {
                    "VulnerabilityID": "CVE-2026-0002",
                    "PkgName": "libc6",
                    "InstalledVersion": "2.41-1",
                    "Severity": "UNKNOWN",
                },
            ],
        },
        {"Target": "debian", "Class": "os-pkgs"},
    ]
}
GITLEAKS_OUTPUT = [
    {
        "RuleID": "generic-api-key",
        "Description": "Generic API Key",
        "File": "/workspace/app/config.py",
        "StartLine": 7,
        "Secret": "REDACTED",
        "Match": "api_key = REDACTED",
    }
]


# ---- 解析 ----


def test_parse_semgrep_maps_severity_strips_workspace_and_rule_prefix() -> None:
    findings = parse_semgrep(json.dumps(SEMGREP_OUTPUT))

    assert [(f.rule_id, f.severity, f.file, f.line) for f in findings] == [
        ("py-eval-exec", "high", "app/main.py", 12),
        ("py-tempfile-mktemp", "medium", "app/util.py", 3),
        ("info-rule", "low", "app/x.py", 1),
    ]
    assert {f.tool for f in findings} == {SEMGREP}


def test_parse_trivy_keeps_package_versions_and_unknown_severity() -> None:
    first, second = parse_trivy(json.dumps(TRIVY_OUTPUT))

    assert (first.rule_id, first.severity, first.package) == ("CVE-2026-0001", "critical", "jinja2")
    assert (first.installed_version, first.fixed_version) == ("3.1.4", "3.1.6")
    assert first.file == "opt/venv/lib/python3.13/site-packages/jinja2"
    assert second.severity == "unknown" and second.fixed_version is None
    assert second.message == "CVE-2026-0002"  # 沒有 Title 時用弱點 ID
    assert "套件 jinja2 3.1.4，修正版本 3.1.6" in finding_line(first)


def test_parse_gitleaks_is_always_high_and_never_keeps_the_secret() -> None:
    (finding,) = parse_gitleaks(json.dumps(GITLEAKS_OUTPUT))

    assert (finding.tool, finding.rule_id, finding.severity) == (
        GITLEAKS,
        "generic-api-key",
        "high",
    )
    assert (finding.file, finding.line) == ("app/config.py", 7)
    assert "REDACTED" not in finding.message and "Generic API Key" in finding.message


def test_parsers_accept_empty_output_and_reject_garbage() -> None:
    assert parse_semgrep("") == [] and parse_trivy("  ") == [] and parse_gitleaks("") == []
    assert parse_trivy(json.dumps({"Results": None})) == []
    for parser in (parse_semgrep, parse_trivy, parse_gitleaks):
        with pytest.raises(ScanOutputError):
            parser("not json")
    with pytest.raises(ScanOutputError):
        parse_semgrep(json.dumps({"errors": []}))
    with pytest.raises(ScanOutputError):
        parse_gitleaks(json.dumps({"x": 1}))


def test_fingerprint_is_stable_and_counts_by_severity() -> None:
    a = ScanFinding(SEMGREP, "r", "high", "m", "a.py", 1)
    b = ScanFinding(SEMGREP, "r", "high", "其他說明", "a.py", 1)
    c = ScanFinding(SEMGREP, "r", "high", "m", "a.py", 2)
    assert a.fingerprint == b.fingerprint != c.fingerprint
    assert len(a.fingerprint) == 64
    assert severity_counts([a, b, ScanFinding(GITLEAKS, "x", "low", "m")]) == {
        "critical": 0,
        "high": 2,
        "medium": 0,
        "low": 1,
        "unknown": 0,
    }


def _section(name: str, payload: Any, code: int, logs: tuple[str, ...] = ()) -> list[str]:
    return [
        f"::jb-one-begin::{name}",
        *logs,
        f"::jb-one-json-begin::{name}",
        json.dumps(payload),
        f"::jb-one-json-end::{name}",
        f"::jb-one-check::{name}::{code}",
    ]


def test_scan_output_markers_become_results_with_findings() -> None:
    output = "\n".join(
        [
            *_section(SEMGREP, SEMGREP_OUTPUT, 0, ("scanning 3 files",)),
            *_section(GITLEAKS, GITLEAKS_OUTPUT, 0),
        ]
    )

    results, log_lines = scan_results_from_output(output, (SEMGREP, GITLEAKS), duration_ms=100)

    semgrep, gitleaks = results
    assert semgrep.status == "passed" and len(semgrep.findings) == 3
    assert gitleaks.status == "passed" and len(gitleaks.findings) == 1
    assert semgrep.duration_ms == 50
    assert log_lines == ["scanning 3 files"]  # JSON 本身不寫進日誌


def test_scan_output_errors_timeout_and_bad_json() -> None:
    output = "\n".join(
        [
            *_section(SEMGREP, SEMGREP_OUTPUT, 2, ("fatal: rules invalid",)),
            "::jb-one-begin::gitleaks",
            "::jb-one-json-begin::gitleaks",
            "{broken",
            "::jb-one-json-end::gitleaks",
            "::jb-one-check::gitleaks::0",
        ]
    )
    results, _ = scan_results_from_output(output, (SEMGREP, GITLEAKS, TRIVY_IMAGE), timed_out=True)

    semgrep, gitleaks, trivy = results
    assert semgrep.status == "error" and "結束代碼 2" in semgrep.summary
    assert semgrep.details == ("fatal: rules invalid",)
    assert gitleaks.status == "error" and "JSON" in gitleaks.summary
    assert trivy.status == "error" and "逾時" in trivy.summary
    assert all(not r.passed for r in results)


def test_scan_script_is_offline() -> None:
    script = scan_script((SEMGREP, GITLEAKS, TRIVY_IMAGE))
    assert "--metrics=off" in script and "--disable-version-check" in script
    assert "--skip-db-update" in script and "--offline-scan" in script
    assert f"--cache-dir {TRIVY_CACHE}" in script and "--cache-backend memory" in script
    assert "--ignore-unfixed" in script  # 沒有修正版的弱點不判定（同 CI 的 scan-images.sh）
    assert "--redact" in script
    assert "http" not in script  # 不從網路抓規則或資料庫


# ---- 弱點資料庫 ----


def _db(root: Path, downloaded_at: datetime | None, *, with_file: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    if with_file:
        (root / "db").mkdir(parents=True, exist_ok=True)
        (root / "db" / "trivy.db").write_bytes(b"bolt")
    if downloaded_at is not None:
        write_trivy_db_marker(root, downloaded_at, {"trivy_version": "0.77.0"})
    return root


def test_trivy_db_status_fresh_stale_and_missing(tmp_path: Path) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)

    fresh = trivy_db_status(_db(tmp_path / "a", now - timedelta(hours=10)), 72, now=now)
    stale = trivy_db_status(_db(tmp_path / "b", now - timedelta(hours=73)), 72, now=now)
    no_marker = trivy_db_status(_db(tmp_path / "c", None), 72, now=now)
    no_file = trivy_db_status(_db(tmp_path / "d", now, with_file=False), 72, now=now)
    (tmp_path / "e").mkdir()
    (tmp_path / "e" / TRIVY_DB_MARKER).write_text("{oops", encoding="utf-8")
    broken = trivy_db_status(tmp_path / "e", 72, now=now)

    assert fresh.fresh and fresh.downloaded_at == now - timedelta(hours=10)
    assert not stale.fresh and "73 小時前" in stale.message
    for status in (stale, no_marker, no_file, broken):
        assert not status.fresh
        assert "弱點資料庫過期或不存在，請確認 ops-worker 的 security_db_refresh" in status.message


def test_write_marker_is_atomic_json(tmp_path: Path) -> None:
    moment = datetime(2026, 12, 27, 3, 30, tzinfo=UTC)
    path = write_trivy_db_marker(tmp_path, moment, {"repository": None})
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {"downloaded_at": "2026-12-27T03:30:00+00:00", "repository": None}
    assert [p.name for p in tmp_path.iterdir()] == [TRIVY_DB_MARKER]  # 沒有殘留暫存檔


def test_image_archive_wraps_docker_save_stream(tmp_path: Path) -> None:
    target = tmp_path / "scan.tar"
    size = write_image_archive([b"a" * 700, b"b" * 300], target)

    with tarfile.open(target) as archive:
        (member,) = archive.getmembers()
        assert (member.name, member.size, member.uid) == ("image.tar", 1000, 10001)
        extracted = archive.extractfile(member)
        assert extracted is not None and extracted.read() == b"a" * 700 + b"b" * 300
    assert size == 1000


# ---- 假實作 ----


async def test_fake_scan_scripts_findings_errors_and_db_stale_and_records_calls() -> None:
    high = ScanFinding(SEMGREP, "py-eval-exec", "high", "eval", "app/main.py", 3)
    sandbox = FakeSandbox(
        scripts={
            "report_api": Script(
                scan_findings={SEMGREP: (high,)},
                scan_errors={GITLEAKS: "gitleaks 當掉"},
                scan_durations={SEMGREP: 1234},
                trivy_db_stale=True,
            )
        }
    )
    runner = sandbox.factory(FakeGitClient(), lambda line: None)
    service = ServiceSpec("report_api", "api")
    image = BuiltImage("fake/report_api:1", "sha256:x", service, "c" * 40)

    results = await runner.scan(image, service)
    merge = await runner.scan(image, service, tools=(TRIVY_IMAGE,))

    by_name = {r.name: r for r in results}
    assert [r.name for r in results] == list(SECURITY_CHECKS)
    assert by_name[SEMGREP].findings == (high,) and by_name[SEMGREP].duration_ms == 1234
    assert by_name[GITLEAKS].status == "error"
    assert by_name[TRIVY_IMAGE].error_code == SECURITY_DB_STALE
    assert [r.name for r in merge] == [TRIVY_IMAGE]
    assert sandbox.calls == ["scan:report_api", "scan:report_api"]
    assert sandbox.scans == [("report_api", SECURITY_CHECKS), ("report_api", (TRIVY_IMAGE,))]


async def test_fake_scan_unavailable_raises() -> None:
    sandbox = FakeSandbox(default=Script(scan_unavailable="找不到資安掃描 image"))
    runner = sandbox.factory(FakeGitClient(), lambda line: None)
    service = ServiceSpec("report_api", "api")
    with pytest.raises(SandboxUnavailableError):
        await runner.scan(BuiltImage("r", "d", service, "c"), service)


# ---- Docker 實作（MagicMock 的 docker client）----


def _docker_runner(
    tmp_path: Path, output: str, *, fresh_db: bool = True
) -> tuple[DockerSandboxRunner, MagicMock, MagicMock]:
    db_dir = tmp_path / "trivy-db"
    _db(db_dir, datetime.now(UTC) - (timedelta(hours=1) if fresh_db else timedelta(days=10)))
    container = MagicMock()
    container.logs.return_value = output.encode("utf-8")
    client = MagicMock()
    client.containers.create.return_value = container
    client.images.get.return_value.save.return_value = iter([b"layer" * 10])
    settings = SandboxSettings(
        sandbox_trivy_db_dir=str(db_dir), sandbox_workdir=str(tmp_path / "work")
    )
    runner = DockerSandboxRunner(
        FakeGitClient(), lambda line: None, settings=settings, client_factory=lambda s: client
    )
    return runner, client, container


def _built(tmp_path: Path) -> BuiltImage:
    service = ServiceSpec("report_api", "api", build_id="b1")
    return BuiltImage(
        "jb-one-sandbox/report_api:1",
        "sha256:x",
        service,
        "c" * 40,
        files={"app/main.py": "print('hi')\n", "Dockerfile": "FROM x\nUSER app\n"},
        workdir=str(tmp_path / "build"),
    )


async def test_docker_scan_runs_offline_read_only_non_root_containers(tmp_path: Path) -> None:
    output = "\n".join(
        [
            *_section(SEMGREP, SEMGREP_OUTPUT, 0),
            *_section(GITLEAKS, GITLEAKS_OUTPUT, 0),
            *_section(TRIVY_IMAGE, TRIVY_OUTPUT, 0),
        ]
    )
    runner, client, container = _docker_runner(tmp_path, output)
    image = _built(tmp_path)

    results = await runner.scan(image, image.service)

    assert [r.name for r in results] == list(SECURITY_CHECKS)
    assert {r.name: r.status for r in results} == dict.fromkeys(SECURITY_CHECKS, "passed")
    assert client.containers.create.call_count == 2  # 原始碼一個、image 一個
    for call in client.containers.create.call_args_list:
        kwargs = call.kwargs
        assert kwargs["network_mode"] == "none"
        assert kwargs["read_only"] is True
        assert kwargs["user"] == "10001:10001"
        assert kwargs["cap_drop"] == ["ALL"]
        assert kwargs["security_opt"] == ["no-new-privileges:true"]
        assert kwargs["mem_limit"] == kwargs["memswap_limit"]
        assert call.args[0] == SandboxSettings().sandbox_security_image
        assert any(m["Target"] == SCAN_WORKSPACE for m in kwargs["mounts"])
    source_call, image_call = client.containers.create.call_args_list
    assert not any(m["Target"] == TRIVY_CACHE for m in source_call.kwargs["mounts"])
    (trivy_mount,) = [m for m in image_call.kwargs["mounts"] if m["Target"] == TRIVY_CACHE]
    assert trivy_mount["Source"] == "jb-one-trivy-db" and trivy_mount["ReadOnly"] is True
    # 原始碼直接解到 /workspace（匿名 volume），image 封存檔也是
    assert all(c.args[0] == SCAN_WORKSPACE for c in container.put_archive.call_args_list)
    assert container.remove.call_count == 2
    assert not (tmp_path / "build" / "image-scan.tar").exists()  # 封存檔用完就刪


async def test_docker_scan_blocks_when_vulnerability_db_is_stale(tmp_path: Path) -> None:
    runner, client, _ = _docker_runner(tmp_path, "", fresh_db=False)
    image = _built(tmp_path)

    (result,) = await runner.scan(image, image.service, tools=(TRIVY_IMAGE,))

    assert result.status == "error" and result.error_code == SECURITY_DB_STALE
    assert "security_db_refresh" in result.summary
    client.containers.create.assert_not_called()  # 不啟動掃描容器


async def test_docker_scan_missing_security_image_is_unavailable(tmp_path: Path) -> None:
    from docker.errors import ImageNotFound

    runner, client, _ = _docker_runner(tmp_path, "")
    client.images.get.side_effect = ImageNotFound("missing")
    image = _built(tmp_path)

    with pytest.raises(SandboxUnavailableError, match="make sandbox-images"):
        await runner.scan(image, image.service, tools=(SEMGREP,))


def test_check_result_error_is_not_passed() -> None:
    assert not CheckResult("x", "error", "boom").passed
    assert CheckResult("x", "skipped", "略過").passed


def test_semgrep_rules_file_is_valid_and_offline() -> None:
    """打包進 sandbox-security image 的規則集：YAML 合法、欄位齊全、
    嚴重度只用 ERROR／WARNING／INFO。

    規則檔壞掉時 semgrep 結束代碼非 0，所有建置都會以 SANDBOX_UNAVAILABLE 擋下，
    所以在這裡先擋。
    """
    import yaml

    path = (
        Path(__file__).resolve().parents[4]
        / "infrastructure"
        / "docker"
        / "sandbox-security"
        / "semgrep-rules.yml"
    )
    rules = yaml.safe_load(path.read_text(encoding="utf-8"))["rules"]
    ids = [rule["id"] for rule in rules]
    assert len(ids) == len(set(ids)) and len(ids) >= 15
    for rule in rules:
        assert rule["severity"] in {"ERROR", "WARNING", "INFO"}, rule["id"]
        assert rule["message"] and rule["languages"], rule["id"]
        assert any(key in rule for key in ("pattern", "patterns", "pattern-either")), rule["id"]
        assert "." not in rule["id"]  # 規則 ID 取 check_id 最後一段，不能含點
