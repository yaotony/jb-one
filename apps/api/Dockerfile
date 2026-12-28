# syntax=docker/dockerfile:1
# 平台後端 image（api、worker、sandbox-worker、ops-worker、runtime 共用，只換 command）。
# build context 是 repo 根目錄（需要 apps/api、apps/agent-engine、apps/worker、apps/generator/code、
# apps/runtime（含 sandbox）、integrations/llm、integrations/git、packages/application-dsl 與 database/）：
#   docker build -f apps/api/Dockerfile .
# 以非 root 使用者執行。api 與 worker 不掛 Docker socket；只有 sandbox-worker 掛（compose 用
# group_add 給 socket 的群組，見 docs/SECURITY.md）。

ARG PYTHON_IMAGE=python:3.13.18-slim-trixie
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.14.0

FROM ${UV_IMAGE} AS uv

# ---- 安裝相依套件（只依 lockfile） ----
FROM ${PYTHON_IMAGE} AS builder
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /srv/apps/api

# 先只複製相依描述檔，讓相依層可以被快取。
# AI Gateway（integrations/llm）、Gitea client（integrations/git）、Application DSL
# （packages/application-dsl）、程式碼服務模板（apps/generator/code）、Docker Sandbox runner
# （apps/runtime/sandbox）、Metadata Runtime（apps/runtime，#82）、Agent 引擎（apps/agent-engine）、
# worker（apps/worker）都是 path dependency（editable），要先放進來。
COPY integrations/llm/pyproject.toml /srv/integrations/llm/pyproject.toml
COPY integrations/llm/jb_one_llm /srv/integrations/llm/jb_one_llm
COPY integrations/git/pyproject.toml /srv/integrations/git/pyproject.toml
COPY integrations/git/jb_one_git /srv/integrations/git/jb_one_git
COPY packages/application-dsl/pyproject.toml /srv/packages/application-dsl/pyproject.toml
COPY packages/application-dsl/jb_one_dsl /srv/packages/application-dsl/jb_one_dsl
COPY apps/generator/code/pyproject.toml /srv/apps/generator/code/pyproject.toml
COPY apps/generator/code/jb_one_codegen /srv/apps/generator/code/jb_one_codegen
COPY apps/runtime/sandbox/pyproject.toml /srv/apps/runtime/sandbox/pyproject.toml
COPY apps/runtime/sandbox/jb_one_sandbox /srv/apps/runtime/sandbox/jb_one_sandbox
COPY apps/runtime/pyproject.toml /srv/apps/runtime/pyproject.toml
COPY apps/runtime/jb_one_runtime /srv/apps/runtime/jb_one_runtime
COPY apps/agent-engine/pyproject.toml /srv/apps/agent-engine/pyproject.toml
COPY apps/agent-engine/jb_one_agents /srv/apps/agent-engine/jb_one_agents
COPY apps/worker/pyproject.toml /srv/apps/worker/pyproject.toml
COPY apps/worker/jb_one_worker /srv/apps/worker/jb_one_worker
COPY apps/api/pyproject.toml apps/api/uv.lock apps/api/README.md ./
ARG UV_SYNC_ARGS="--no-dev"
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project ${UV_SYNC_ARGS}

COPY apps/api/app ./app
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen ${UV_SYNC_ARGS}

# ---- 執行環境 ----
FROM ${PYTHON_IMAGE} AS runtime
# agent-engine 版本（git commit），寫進 agent_executions.engine_version（ADR-0005）；
# CI build 時帶 --build-arg ENGINE_VERSION=$(git rev-parse HEAD)
ARG ENGINE_VERSION=unknown
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}" \
    ENGINE_VERSION=${ENGINE_VERSION}

# PostgreSQL client（pg_dump／pg_restore，#46 資料庫備份與還原演練）。版本必須 >= 伺服器
# （pgvector pg18），Debian trixie 內建的是 17，所以從 PostgreSQL 官方 apt repository（PGDG）安裝。
ARG PG_CLIENT_MAJOR=18
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -fsSL -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
        https://www.postgresql.org/media/keys/ACCC4CF8.asc \
    && . /etc/os-release \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt ${VERSION_CODENAME}-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client-${PG_CLIENT_MAJOR} \
    && apt-get purge -y --auto-remove curl \
    && rm -rf /var/lib/apt/lists/*

# Trivy（P5-c #74）：只有 ops-worker 用它下載弱點資料庫（`trivy image --download-db-only`）到
# volume `trivy-db`；掃描本身在 sandbox-security image 的無網路容器裡跑。版本鎖死並驗 checksum
# （做法同 .github/workflows/ci.yml 的工具下載）。
ARG TARGETARCH
ARG TRIVY_VERSION=0.77.0
ARG TRIVY_SHA256_AMD64=c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6
ARG TRIVY_SHA256_ARM64=fd74c0251b136a68532f1cdbe38c3a52c2da1b4f11b0b81f643babfbc36ca595
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && case "${TARGETARCH:-amd64}" in \
        amd64) trivy_arch=64bit; trivy_sum="${TRIVY_SHA256_AMD64}" ;; \
        arm64) trivy_arch=ARM64; trivy_sum="${TRIVY_SHA256_ARM64}" ;; \
        *) echo "不支援的架構：${TARGETARCH}" >&2; exit 1 ;; \
       esac \
    && curl -fsSL -o /tmp/trivy.tar.gz \
        "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/trivy_${TRIVY_VERSION}_Linux-${trivy_arch}.tar.gz" \
    && echo "${trivy_sum}  /tmp/trivy.tar.gz" | sha256sum --check --strict \
    && tar -xzf /tmp/trivy.tar.gz -C /usr/local/bin trivy \
    && chmod 0755 /usr/local/bin/trivy \
    && rm -f /tmp/trivy.tar.gz \
    && apt-get purge -y --auto-remove curl \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /srv --shell /usr/sbin/nologin app \
    # 附件目錄（volume `attachments`）與建置日誌目錄（volume `build-logs`）；先建好並交給 app，
    # 新 volume 會沿用這個擁有者
    # 備份目錄（compose volume `backups`，只有 ops-worker 掛載，#46）同理
    # 告警規則檔目錄（compose volume `prometheus-rules`，ops-worker 寫、Prometheus 讀，#48）同理
    # 弱點資料庫目錄（compose volume `trivy-db`，ops-worker 寫、sandbox-worker 唯讀，P5-c #74）同理
    # QA 完整日誌目錄（compose volume `qa-logs`，worker 寫、api 唯讀，P5-b1 #75）同理
    # 知識文件目錄（compose volume `knowledge`，api 寫、worker 唯讀，#70）同理
    && mkdir -p /data/attachments /data/build-logs /data/backups /data/prometheus-rules /data/trivy-db \
        /data/qa-logs /data/knowledge \
    && chown app:app /data/attachments /data/build-logs /data/backups /data/prometheus-rules \
        /data/trivy-db /data/qa-logs /data/knowledge

WORKDIR /srv/apps/api
COPY --from=builder --chown=app:app /opt/venv /opt/venv
COPY --chown=app:app apps/api/ /srv/apps/api/
COPY --chown=app:app database/ /srv/database/
# editable 安裝的 jb-one-llm、jb-one-git、jb-one-dsl、jb-one-codegen、jb-one-sandbox、jb-one-runtime、
# jb-one-agents、jb-one-worker 指向這些路徑
COPY --chown=app:app integrations/llm/ /srv/integrations/llm/
COPY --chown=app:app integrations/git/ /srv/integrations/git/
COPY --chown=app:app packages/application-dsl/ /srv/packages/application-dsl/
COPY --chown=app:app apps/generator/code/ /srv/apps/generator/code/
COPY --chown=app:app apps/runtime/ /srv/apps/runtime/
COPY --chown=app:app apps/agent-engine/ /srv/apps/agent-engine/
COPY --chown=app:app apps/worker/ /srv/apps/worker/
# seed 的示範自動化流程（#63）讀這裡的 JSON
COPY --chown=app:app integrations/n8n/workflows/ /srv/integrations/n8n/workflows/

USER app
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=2).status == 200 else 1)"]

# 啟動只跑 API，不執行 migration（migration 用 `make migrate` 另外執行）
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--no-server-header"]
