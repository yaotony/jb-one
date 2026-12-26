"""Docker Sandbox runner（P4-c #51，#40「Docker Sandbox」）。

    from jb_one_sandbox import DockerSandboxRunner, ServiceSpec, load_sandbox_settings

    runner = DockerSandboxRunner(git, log, settings=load_sandbox_settings())
    service = ServiceSpec("report_api", "api")
    image = await runner.build("jb-one-apps/it_request_a1b2c3", commit, service)
    results = await runner.run_checks(image, service)
    await runner.release(image)

假實作（測試用）在 `jb_one_sandbox.testing`；秘密掃描與 Dockerfile 檢查在 `static_checks`。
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
    SECRET_SCAN,
    BuiltImage,
    CheckResult,
    CheckStatus,
    LogSink,
    Preview,
    ServiceKind,
    ServiceSpec,
    expected_checks,
    tool_checks_for,
)

__all__ = [
    "BUILD",
    "CHECK_LABELS",
    "COMMON_CHECKS",
    "DOCKERFILE_USER",
    "SECRET_SCAN",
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
    "SecretFinding",
    "ServiceContainer",
    "ServiceKind",
    "ServiceSpec",
    "dockerfile_user_check",
    "expected_checks",
    "fetch_service_source",
    "load_sandbox_settings",
    "parse_check_output",
    "redact_secrets",
    "scan_files",
    "scan_text",
    "secret_scan_check",
    "service_base_url",
    "service_container_name",
    "service_fingerprint",
    "static_checks",
    "tool_checks_for",
]
