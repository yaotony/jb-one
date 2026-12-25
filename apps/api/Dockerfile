# syntax=docker/dockerfile:1
# 平台後端 image（api、worker、ops-worker 共用，worker 只換 command）。
# build context 是 repo 根目錄（需要 apps/api、apps/agent-engine、apps/worker、integrations/llm 與 database/）：
#   docker build -f apps/api/Dockerfile .
# 以非 root 使用者執行；不需要也不應掛載 Docker socket。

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
# AI Gateway（integrations/llm）、Agent 引擎（apps/agent-engine）、worker（apps/worker）都是
# path dependency（editable），要先放進來。
COPY integrations/llm/pyproject.toml /srv/integrations/llm/pyproject.toml
COPY integrations/llm/jb_one_llm /srv/integrations/llm/jb_one_llm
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

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /srv --shell /usr/sbin/nologin app \
    # 附件目錄（compose volume `attachments` 掛在這裡）；先建好並交給 app，新 volume 會沿用這個擁有者
    # 備份目錄（compose volume `backups`，只有 ops-worker 掛載，#46）同理
    # 告警規則檔目錄（compose volume `prometheus-rules`，ops-worker 寫、Prometheus 讀，#48）同理
    && mkdir -p /data/attachments /data/backups /data/prometheus-rules \
    && chown app:app /data/attachments /data/backups /data/prometheus-rules

WORKDIR /srv/apps/api
COPY --from=builder --chown=app:app /opt/venv /opt/venv
COPY --chown=app:app apps/api/ /srv/apps/api/
COPY --chown=app:app database/ /srv/database/
# editable 安裝的 jb-one-llm、jb-one-agents、jb-one-worker 指向這些路徑
COPY --chown=app:app integrations/llm/ /srv/integrations/llm/
COPY --chown=app:app apps/agent-engine/ /srv/apps/agent-engine/
COPY --chown=app:app apps/worker/ /srv/apps/worker/

USER app
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=2).status == 200 else 1)"]

# 啟動只跑 API，不執行 migration（migration 用 `make migrate` 另外執行）
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--no-server-header"]
