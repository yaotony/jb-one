# syntax=docker/dockerfile:1
# Docker Sandbox 的 Python base image（P4-c #51）：api 程式碼服務的建置與檢查都用它。
#   make sandbox-images        # tag：jb-one/sandbox-python:3.13.18-1（與 SANDBOX_PYTHON_IMAGE 一致）
#
# - 版本全部鎖死（Python、uv、預熱套件的版本範圍跟 apps/generator/code 的 api 模板一致）。
# - 建置與檢查都在 --network none 跑，所以這裡先把常用套件下載進 uv 快取（/opt/uv-cache），
#   並設 UV_OFFLINE=1：服務只能用快取裡有的套件，要加新套件就改 sandbox-python/pyproject.toml、
#   改 tag（-2、-3…）重建，並同步 .env 的 SANDBOX_PYTHON_IMAGE。
# - 模板 Dockerfile 以 build arg 把 PYTHON_IMAGE 與 UV_IMAGE 都換成這個 image，所以根目錄要有 /uv。
# - 不建立使用者：模板的 runtime stage 會自己建 uid 10001 的 app；檢查容器以 --user 10001:10001 執行。

ARG PYTHON_IMAGE=python:3.13.18-slim-trixie
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.14.0

FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE}
COPY --from=uv /uv /uvx /usr/local/bin/
COPY --from=uv /uv /uv
ENV UV_CACHE_DIR=/opt/uv-cache \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_PROGRESS=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /opt/sandbox-warmup
COPY sandbox-python/pyproject.toml ./
# 解析並下載全部套件（含 dev 群組：ruff、mypy、pytest）到快取，再丟掉 venv 只留快取；
# 快取開放給 uid 10001 讀寫（每個容器各自一層 copy-on-write，不會互相影響）
RUN uv lock \
    && uv sync --all-groups --no-install-project \
    && rm -rf .venv \
    && chmod -R a+rwX /opt/uv-cache /opt/sandbox-warmup

ENV UV_OFFLINE=1
WORKDIR /
