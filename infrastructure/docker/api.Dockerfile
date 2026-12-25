# build context 是 repo 根目錄，image 內保留 apps/api 與 database 的相對位置，
# 讓 Alembic 與 seed 在容器內外使用同一份設定。
FROM ghcr.io/astral-sh/uv:0.13.17 AS uv

FROM python:3.13.17-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

RUN useradd --system --uid 10001 --no-create-home app

WORKDIR /srv/apps/api

COPY --from=uv /uv /usr/local/bin/uv
COPY apps/api/pyproject.toml apps/api/uv.lock ./
RUN uv sync --frozen --no-dev --no-cache

COPY apps/api/alembic.ini ./
COPY apps/api/app ./app
COPY database /srv/database

ENV PATH="/srv/apps/api/.venv/bin:$PATH"

USER app
EXPOSE 8000

# 只啟動 API，不執行 migration
CMD ["uvicorn", "--factory", "app.main:create_app", "--host", "0.0.0.0", "--port", "8000"]
