.DEFAULT_GOAL := help
.PHONY: help env up down logs migrate seed psql api-install api-check api-test api-audit

help: ## 列出所有指令
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "%-12s %s\n", $$1, $$2}'

env: ## 建立本機 .env（已存在時不覆蓋）
	@test -f .env || cp .env.example .env

up: env ## 啟動所有服務
	docker compose up --build

down: ## 停止服務，保留資料
	docker compose down

logs: ## 追蹤 API 日誌
	docker compose logs -f api

migrate: ## 執行資料庫 migration
	docker compose run --rm migrate

seed: ## 寫入平台基本資料（可重複執行）
	docker compose run --rm seed

psql: ## 進入 PostgreSQL
	docker compose exec postgres sh -c 'psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'

api-install: ## 安裝後端相依套件
	cd apps/api && uv sync --frozen

api-check: ## 後端 lint 與型別檢查
	cd apps/api && uv run ruff check . ../../database --config pyproject.toml && uv run mypy .

api-test: ## 後端測試（沒設定 TEST_* 時略過整合測試）
	cd apps/api && uv run pytest -q

api-audit: ## 掃描後端相依套件的已知弱點
	cd apps/api && uv run --group audit pip-audit
