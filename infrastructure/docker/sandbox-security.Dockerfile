# syntax=docker/dockerfile:1
# Docker Sandbox 的資安掃描 image（P5-c #74）：程式碼服務的 semgrep、trivy_image、gitleaks 三項掃描。
#   make sandbox-images        # tag：jb-one/sandbox-security:2026.12-1（與 SANDBOX_SECURITY_IMAGE 一致）
#
# - 版本全部鎖死並驗 checksum（做法比照 .github/workflows/ci.yml 的工具下載）：
#   Semgrep 1.146.0 與相依套件用 pip --require-hashes（sandbox-security/requirements.txt），
#   Trivy 0.77.0、gitleaks 8.30.1 下載官方 release 後比對 sha256（amd64 與 arm64）。
# - 規則集在 image 內（sandbox-security/semgrep-rules.yml），掃描時不從網路抓規則；
#   掃描容器一律 --network none、唯讀 rootfs、uid 10001、cap_drop ALL（見 jb_one_sandbox/docker_runner.py）。
# - 不含弱點資料庫：Trivy DB 由 ops-worker 每日下載到 volume jb-one-trivy-db，掃描時唯讀掛進來。
# - 改版本或規則：改這個檔案或 sandbox-security/ 底下的檔案、tag 加一（-2、-3…）重建，
#   並同步 .env 的 SANDBOX_SECURITY_IMAGE。

ARG PYTHON_IMAGE=python:3.13.18-slim-trixie

FROM ${PYTHON_IMAGE}
ARG TARGETARCH
ARG TRIVY_VERSION=0.77.0
ARG TRIVY_SHA256_AMD64=c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6
ARG TRIVY_SHA256_ARM64=fd74c0251b136a68532f1cdbe38c3a52c2da1b4f11b0b81f643babfbc36ca595
ARG GITLEAKS_VERSION=8.30.1
ARG GITLEAKS_SHA256_AMD64=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
ARG GITLEAKS_SHA256_ARM64=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SEMGREP_SEND_METRICS=off \
    SEMGREP_ENABLE_VERSION_CHECK=0 \
    TRIVY_NO_PROGRESS=true

COPY sandbox-security/requirements.txt /opt/jb-one/requirements.txt
RUN pip install --require-hashes --only-binary=:all: -r /opt/jb-one/requirements.txt

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && case "${TARGETARCH:-amd64}" in \
        amd64) trivy_arch=64bit; trivy_sum="${TRIVY_SHA256_AMD64}"; \
               leaks_arch=x64; leaks_sum="${GITLEAKS_SHA256_AMD64}" ;; \
        arm64) trivy_arch=ARM64; trivy_sum="${TRIVY_SHA256_ARM64}"; \
               leaks_arch=arm64; leaks_sum="${GITLEAKS_SHA256_ARM64}" ;; \
        *) echo "不支援的架構：${TARGETARCH}" >&2; exit 1 ;; \
       esac \
    && curl -fsSL -o /tmp/trivy.tar.gz \
        "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/trivy_${TRIVY_VERSION}_Linux-${trivy_arch}.tar.gz" \
    && echo "${trivy_sum}  /tmp/trivy.tar.gz" | sha256sum --check --strict \
    && tar -xzf /tmp/trivy.tar.gz -C /usr/local/bin trivy \
    && curl -fsSL -o /tmp/gitleaks.tar.gz \
        "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_${leaks_arch}.tar.gz" \
    && echo "${leaks_sum}  /tmp/gitleaks.tar.gz" | sha256sum --check --strict \
    && tar -xzf /tmp/gitleaks.tar.gz -C /usr/local/bin gitleaks \
    && chmod 0755 /usr/local/bin/trivy /usr/local/bin/gitleaks \
    && apt-get purge -y --auto-remove curl \
    && rm -rf /var/lib/apt/lists/* /tmp/trivy.tar.gz /tmp/gitleaks.tar.gz \
    && trivy --version && gitleaks version && semgrep --version

COPY sandbox-security/semgrep-rules.yml /opt/jb-one/semgrep-rules.yml

# 掃描容器以 --user 10001:10001 執行；image 內也直接設成非 root
RUN useradd --system --uid 10001 --home-dir /tmp --shell /usr/sbin/nologin scanner
USER 10001:10001
WORKDIR /tmp
