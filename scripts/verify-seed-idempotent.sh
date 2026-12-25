#!/usr/bin/env bash
# 驗證 seed 冪等：執行兩次 seed，比對兩次之後的資料快照必須完全相同。
#
# 需要環境變數：
#   DATABASE_URL  postgresql+asyncpg://user:pass@host:port/db（seed 使用）
#   PSQL_URL      postgresql://user:pass@host:port/db（psql 使用；省略時由 DATABASE_URL 轉換）
# 需要已執行過 alembic upgrade head，並在 apps/api 的 uv 環境可用。
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
: "${DATABASE_URL:?缺少必要環境變數：DATABASE_URL}"
psql_url="${PSQL_URL:-${DATABASE_URL/postgresql+asyncpg:/postgresql:}}"
workdir="$(mktemp -d)"
trap 'rm -rf "$workdir"' EXIT

snapshot() {
  psql "$psql_url" -X -A -t -v ON_ERROR_STOP=1 -f "$repo_root/database/seeds/snapshot.sql"
}

run_seed() {
  (cd "$repo_root/apps/api" && uv run --frozen python "$repo_root/database/seeds/seed.py")
}

run_seed
snapshot > "$workdir/first.txt"
run_seed
snapshot > "$workdir/second.txt"

if ! diff -u "$workdir/first.txt" "$workdir/second.txt"; then
  echo "seed 不是冪等：第二次執行後資料不同" >&2
  exit 1
fi

lines="$(wc -l < "$workdir/first.txt" | tr -d ' ')"
echo "seed 冪等驗證通過（快照 ${lines} 行，兩次結果相同）"
cat "$workdir/first.txt"
