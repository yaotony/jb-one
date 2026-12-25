-- 只在 PostgreSQL volume 第一次建立時由官方 entrypoint 執行。
-- 建立 extension 需要 superuser，所以不放在 Alembic migration。
CREATE EXTENSION IF NOT EXISTS vector;
