# 常用指令。docker 相關 target 需要先 `cp .env.example .env` 並修改密碼。
# 後端本機指令（*-local、test、lint）需要安裝 uv。

COMPOSE ?= docker compose
API_DIR := apps/api
ALEMBIC_INI_CONTAINER := /srv/database/alembic.ini
UV_RUN := cd $(API_DIR) && uv run --frozen

.DEFAULT_GOAL := help
.PHONY: help up down logs ps migrate seed migrate-local seed-local seed-verify \
        install test test-unit lint format config \
        monitoring-up monitoring-down monitoring-check \
        loadtest-up loadtest loadtest-down security-recheck

help: ## 列出所有指令
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-16s %s\n", $$1, $$2}'

# ---- Docker Compose（開發） ----
up: ## 啟動 PostgreSQL、Redis、API、worker、Web（開發模式，背景執行；Web 在 http://127.0.0.1:3000）；.env 的 COMPOSE_PROFILES=monitoring 時連監控一起
	ENGINE_VERSION=$$(git rev-parse HEAD 2>/dev/null || echo dev) $(COMPOSE) up -d --build

down: ## 停止並移除 container（保留資料 volume）
	$(COMPOSE) down

logs: ## 追蹤所有服務日誌
	$(COMPOSE) logs -f

ps: ## 查看服務與 healthcheck 狀態
	$(COMPOSE) ps

config: ## 驗證三份 compose 檔（開發與正式組合）
	$(COMPOSE) config --quiet
	$(COMPOSE) -f docker-compose.yml -f docker-compose.prod.yml config --quiet

migrate: ## 在 api container 執行 alembic upgrade head（應用啟動不會自動 migrate）
	$(COMPOSE) run --rm api alembic -c $(ALEMBIC_INI_CONTAINER) upgrade head

seed: ## 在 api container 執行冪等 seed（可重複執行）
	$(COMPOSE) run --rm api python /srv/database/seeds/seed.py

# ---- 監控（#45；profile monitoring，說明見 infrastructure/monitoring/README.md） ----
MONITORING_SERVICES := prometheus alertmanager grafana loki promtail postgres-exporter redis-exporter node-exporter

monitoring-up: ## 只啟動／更新監控元件（Grafana 在 http://127.0.0.1:3001）
	$(COMPOSE) --profile monitoring up -d $(MONITORING_SERVICES)

monitoring-down: ## 只停止監控元件（平台照常運作）
	$(COMPOSE) --profile monitoring stop $(MONITORING_SERVICES)

monitoring-check: ## promtool／amtool／loki 驗證監控設定、儀表板 JSON 格式（需要 docker）
	./scripts/check-monitoring.sh

# ---- 壓力測試與上線前資安複檢（#50；說明見 docs/OPERATIONS.md） ----
LOADTEST_PROJECT ?= jb-one-loadtest
LOADTEST_PROFILES ?=
LOADTEST_ADMIN_IDENTIFIER ?= admin
LOADTEST_ADMIN_PASSWORD ?= LoadTest-Admin-Passw0rd!
LOADTEST_ADMIN_EMAIL ?= loadtest-admin@example.com
LOADTEST_COMPOSE = COMPOSE_PROFILES=$(LOADTEST_PROFILES) $(COMPOSE) -p $(LOADTEST_PROJECT) \
	-f docker-compose.yml -f docker-compose.override.yml -f scripts/loadtest/docker-compose.loadtest.yml

loadtest-up: ## 啟動拋棄式壓測環境（專案 jb-one-loadtest：假 Provider、無 hot reload），migrate 並建立壓測管理員
	ENGINE_VERSION=$$(git rev-parse HEAD 2>/dev/null || echo dev) $(LOADTEST_COMPOSE) up -d --build --wait
	$(LOADTEST_COMPOSE) run --rm api alembic -c $(ALEMBIC_INI_CONTAINER) upgrade head
	$(LOADTEST_COMPOSE) run --rm -e SEED_ADMIN_EMAIL=$(LOADTEST_ADMIN_EMAIL) \
		-e SEED_ADMIN_PASSWORD='$(LOADTEST_ADMIN_PASSWORD)' api python /srv/database/seeds/seed.py

loadtest: ## 壓力測試（k6）：LOADTEST_VUS、LOADTEST_DURATION 等參數見 docs/OPERATIONS.md；報告在 loadtest-results/
	LOADTEST_ADMIN_IDENTIFIER='$(LOADTEST_ADMIN_IDENTIFIER)' LOADTEST_ADMIN_PASSWORD='$(LOADTEST_ADMIN_PASSWORD)' \
	LOADTEST_COMPOSE_PROJECT=$(LOADTEST_PROJECT) ./scripts/loadtest/run.sh

loadtest-down: ## 移除壓測環境的容器與資料 volume（-v）
	$(LOADTEST_COMPOSE) down -v --remove-orphans

security-recheck: ## 正式上線前資安複檢：權限矩陣、gitleaks、pip-audit、pnpm audit、端點暴露設定（清單見 docs/OPERATIONS.md）
	./scripts/security-recheck.sh

# ---- 不用 docker，直接在主機執行（需要 DATABASE_URL 等環境變數） ----
install: ## 安裝後端相依套件（依 uv.lock）
	cd $(API_DIR) && uv sync --frozen

migrate-local: ## 在主機執行 alembic upgrade head
	$(UV_RUN) alembic -c ../../database/alembic.ini upgrade head

seed-local: ## 在主機執行 seed
	$(UV_RUN) python ../../database/seeds/seed.py

seed-verify: ## 執行 seed 兩次並比對結果（驗證冪等，需要 psql）
	./scripts/verify-seed-idempotent.sh

# ---- 品質檢查 ----
test: ## 執行後端 pytest（含 agent-engine、worker；沒有 PostgreSQL／Redis 時整合測試會 skip）
	$(UV_RUN) pytest -q -rs

PY_PATHS := . ../../database ../../integrations/llm ../agent-engine ../worker

lint: ## ruff check、ruff format --check、mypy（api、database、integrations/llm、agent-engine、worker）
	$(UV_RUN) ruff check $(PY_PATHS)
	$(UV_RUN) ruff format --check $(PY_PATHS)
	$(UV_RUN) mypy .
	$(UV_RUN) mypy ../../database/seeds ../../database/migrations/env.py ../../database/migrations/versions
	$(UV_RUN) mypy ../../integrations/llm ../agent-engine ../worker

format: ## 自動排版
	$(UV_RUN) ruff format $(PY_PATHS)
	$(UV_RUN) ruff check --fix $(PY_PATHS)
