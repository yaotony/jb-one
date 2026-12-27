"""Docker Sandbox runner（P4-c #51，#40「Docker Sandbox」）。

    from jb_one_sandbox import DockerSandboxRunner, ServiceSpec, load_sandbox_settings

    runner = DockerSandboxRunner(git, log, settings=load_sandbox_settings())
    service = ServiceSpec("report_api", "api")
    image = await runner.build("jb-one-apps/it_request_a1b2c3", commit, service)
    results = await runner.run_checks(image, service)
    await runner.release(image)

假實作（測試用）在 `jb_one_sandbox.testing`；秘密掃描與 Dockerfile 檢查在 `static_checks`；
資安掃描（P5-c #74）的輸出解析與弱點資料庫新鮮度在 `security`。
"""

from jb_one_sandbox.containers import (
    ContainerRuntime,
    ContainerRuntimeFactory,
    ContainerSpec,
    ContainerStartError,
    DockerContainerRuntime,
    HealthResult,
    ServiceContainer,
    service_base_url,
    service_container_name,
    service_fingerprint,
)
from jb_one_sandbox.docker_runner import DockerSandboxRunner, parse_check_output
from jb_one_sandbox.errors import (
    SandboxBuildError,
    SandboxError,
    SandboxSourceError,
    SandboxUnavailableError,
)
from jb_one_sandbox.runner import RunnerFactory, SandboxRunner
from jb_one_sandbox.security import (
    DB_STALE_MESSAGE,
    TRIVY_DB_MARKER,
    ScanOutputError,
    TrivyDbStatus,
    finding_line,
    parse_gitleaks,
    parse_semgrep,
    parse_trivy,
    severity_counts,
    trivy_db_status,
    write_trivy_db_marker,
)
from jb_one_sandbox.settings import (
    SandboxConfigurationError,
    SandboxSettings,
    load_sandbox_settings,
)
from jb_one_sandbox.source import fetch_service_source
from jb_one_sandbox.static_checks import (
    SecretFinding,
    dockerfile_user_check,
    redact_secrets,
    scan_files,
    scan_text,
    secret_scan_check,
    static_checks,
)
from jb_one_sandbox.types import (
    BUILD,
    CHECK_LABELS,
    COMMON_CHECKS,
    DOCKERFILE_USER,
    GITLEAKS,
    SECRET_SCAN,
    SECURITY_CHECKS,
    SECURITY_DB_STALE,
    SEMGREP,
    SEVERITIES,
    TRIVY_IMAGE,
    BuiltImage,
    CheckResult,
    CheckStatus,
    LogSink,
    Preview,
    ScanFinding,
    ServiceKind,
    ServiceSpec,
    Severity,
    expected_checks,
    tool_checks_for,
)

__all__ = [
    "BUILD",
    "CHECK_LABELS",
    "COMMON_CHECKS",
    "DB_STALE_MESSAGE",
    "DOCKERFILE_USER",
    "GITLEAKS",
    "SECRET_SCAN",
    "SECURITY_CHECKS",
    "SECURITY_DB_STALE",
    "SEMGREP",
    "SEVERITIES",
    "TRIVY_DB_MARKER",
    "TRIVY_IMAGE",
    "BuiltImage",
    "CheckResult",
    "CheckStatus",
    "ContainerRuntime",
    "ContainerRuntimeFactory",
    "ContainerSpec",
    "ContainerStartError",
    "DockerContainerRuntime",
    "DockerSandboxRunner",
    "HealthResult",
    "LogSink",
    "Preview",
    "RunnerFactory",
    "SandboxBuildError",
    "SandboxConfigurationError",
    "SandboxError",
    "SandboxRunner",
    "SandboxSettings",
    "SandboxSourceError",
    "SandboxUnavailableError",
    "ScanFinding",
    "ScanOutputError",
    "SecretFinding",
    "ServiceContainer",
    "ServiceKind",
    "ServiceSpec",
    "Severity",
    "TrivyDbStatus",
    "dockerfile_user_check",
    "expected_checks",
    "fetch_service_source",
    "finding_line",
    "load_sandbox_settings",
    "parse_check_output",
    "parse_gitleaks",
    "parse_semgrep",
    "parse_trivy",
    "redact_secrets",
    "scan_files",
    "scan_text",
    "secret_scan_check",
    "service_base_url",
    "service_container_name",
    "service_fingerprint",
    "severity_counts",
    "static_checks",
    "tool_checks_for",
    "trivy_db_status",
    "write_trivy_db_marker",
]
