-- PostgreSQL container 第一次初始化資料目錄時執行（docker-entrypoint-initdb.d）。
-- 只建立擴充套件；資料表一律由 Alembic migration 建立。
CREATE EXTENSION IF NOT EXISTS vector;
