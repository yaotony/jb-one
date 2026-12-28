#!/bin/sh
# compose 的一次性服務 `n8n-db-init` 執行（n8n 啟動前，用 postgres image 的 psql）：
# 建立 n8n 專用的受限 DB Role 與它擁有的 n8n schema。冪等，每次 up 都會重跑（也會同步密碼）。
#
# - n8n 只拿到這個 Role（N8N_DB_USER／N8N_DB_PASSWORD），不是平台的超級使用者：
#   不能建 Role、不能建資料庫、public schema 的平台資料表沒有任何權限。
# - 資料庫層級要給 CREATE：n8n 啟動時會執行 CREATE SCHEMA IF NOT EXISTS，即使 schema 已存在，
#   PostgreSQL 仍先檢查這個權限（沒有就 permission denied，#163）。
# - 平台的超級使用者帳密只在這個一次性容器裡用，n8n 容器看不到。
set -eu

: "${N8N_DB_USER:?缺少 N8N_DB_USER}"
: "${N8N_DB_PASSWORD:?缺少 N8N_DB_PASSWORD}"

psql -v ON_ERROR_STOP=1 -v role="$N8N_DB_USER" -v pw="$N8N_DB_PASSWORD" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN', :'role')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'role') \gexec
SELECT format(
    'ALTER ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L',
    :'role', :'pw'
) \gexec
SELECT format('CREATE SCHEMA IF NOT EXISTS n8n AUTHORIZATION %I', :'role') \gexec
SELECT format('ALTER SCHEMA n8n OWNER TO %I', :'role') \gexec
SELECT format('ALTER ROLE %I SET search_path = n8n', :'role') \gexec
SELECT format('GRANT CONNECT, CREATE ON DATABASE %I TO %I', current_database(), :'role') \gexec
SELECT format('REVOKE ALL ON SCHEMA public FROM %I', :'role') \gexec
SELECT format('REVOKE ALL ON ALL TABLES IN SCHEMA public FROM %I', :'role') \gexec
SELECT format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM %I', :'role') \gexec
SQL
echo "n8n 的 DB Role 與 schema 已就緒"
