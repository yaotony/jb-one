#!/usr/bin/env bash
# 用各元件自己的檢查工具驗證 infrastructure/monitoring 的設定（#45），image 版本與 compose 相同：
#   1. promtool check config／rules（Prometheus 設定、固定規則、平台預設值產生的規則 #48）
#   2. amtool check-config（Alertmanager）
#   3. loki -verify-config
#   4. Grafana 儀表板 JSON 格式（jq）
# 需要：docker、jq。不會啟動任何長駐服務。
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

PROMETHEUS_IMAGE="prom/prometheus:v3.17.0"
ALERTMANAGER_IMAGE="prom/alertmanager:v0.35.1"
LOKI_IMAGE="grafana/loki:3.7.11"
dir="$PWD/infrastructure/monitoring"

token_dir="$(mktemp -d)"
trap 'rm -rf "$token_dir"' EXIT
printf 'check-only-token-not-secret' >"$token_dir/metrics_token"
chmod 0644 "$token_dir/metrics_token"
chmod 0755 "$token_dir"

docker run --rm --entrypoint promtool \
  -v "$dir/prometheus:/etc/prometheus:ro" \
  -v "$dir/prometheus/generated-default:/etc/prometheus-generated:ro" \
  -v "$token_dir:/etc/prometheus-auth:ro" \
  "$PROMETHEUS_IMAGE" check config /etc/prometheus/prometheus.yml
# generated-default/ 是 alert_rules 全部用預設值時產生的規則檔（pytest 確認與產生器輸出一致）
docker run --rm --entrypoint promtool \
  -v "$dir/prometheus:/etc/prometheus:ro" \
  "$PROMETHEUS_IMAGE" check rules /etc/prometheus/rules/platform.yml \
  /etc/prometheus/generated-default/jb-one-alert-rules.yml
echo "Prometheus 設定與告警規則通過 promtool"

printf 'check-only-token-not-secret' >"$token_dir/webhook_token"
chmod 0644 "$token_dir/webhook_token"
docker run --rm --entrypoint amtool \
  -v "$dir/alertmanager:/etc/alertmanager:ro" \
  -v "$token_dir:/etc/alertmanager-auth:ro" \
  "$ALERTMANAGER_IMAGE" check-config /etc/alertmanager/alertmanager.yml
echo "Alertmanager 設定通過 amtool"

docker run --rm -v "$dir/loki:/etc/loki:ro" \
  "$LOKI_IMAGE" -config.file=/etc/loki/loki.yml -config.expand-env=true -verify-config
echo "Loki 設定通過 -verify-config"

for file in "$dir"/grafana/dashboards/*.json; do
  jq -e '.uid and .title and (.panels | length > 0)' "$file" >/dev/null \
    || { echo "儀表板格式錯誤：$file" >&2; exit 1; }
done
echo "Grafana 儀表板 JSON 格式正確"
