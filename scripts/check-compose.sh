#!/usr/bin/env bash
# 驗證 compose 檔：
#   1. 基底＋開發 override、基底＋prod 兩種組合都能通過 `docker compose config`
#   2. 基底與 prod 組合中，postgres／redis 沒有對主機發布任何 port
#   3. prod 組合的每個 image 都有明確 tag，且不是 latest
#   4. 開發 override 發布的 port 只綁 127.0.0.1
#   5. 沒有任何服務掛載 Docker socket 或使用 privileged
#   6. 監控服務（#45）在開發與 prod 組合都存在（.env 的 COMPOSE_PROFILES=monitoring）；
#      api、worker 不依賴任何監控服務；prod 組合中監控服務只有 grafana 發布 port 且只綁 127.0.0.1
# 需要：docker compose v2、jq、repo 根目錄的 .env（CI 由 .env.example 複製）
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

fail() {
  echo "compose 檢查失敗：$*" >&2
  exit 1
}

render() {
  docker compose "$@" config --format json
}

dev_json="$(render)"
base_json="$(render -f docker-compose.yml)"
prod_json="$(render -f docker-compose.yml -f docker-compose.prod.yml)"
echo "docker compose config：開發、基底、prod 三種組合皆通過"

for label in base prod; do
  json_var="${label}_json"
  published="$(jq -r '[.services | to_entries[] | select(.key == "postgres" or .key == "redis") | select((.value.ports // []) | length > 0) | .key] | join(",")' <<<"${!json_var}")"
  [[ -z "$published" ]] || fail "$label 組合中 $published 對主機發布了 port"
done
echo "postgres／redis 在基底與 prod 組合都沒有對主機開 port"

bad_images="$(jq -r '.services | to_entries[] | (.value.image // "") as $img | select($img == "" or ($img | test(":latest$")) or ($img | test(":") | not)) | "\(.key)=\($img)"' <<<"$prod_json")"
[[ -z "$bad_images" ]] || fail "prod 組合有未固定版本的 image：$bad_images"
echo "prod 組合所有 image 都是固定版本 tag"

non_loopback="$(jq -r '[.services | to_entries[] | (.value.ports // [])[] | select((.host_ip // "") != "127.0.0.1") | .published] | join(",")' <<<"$dev_json")"
[[ -z "$non_loopback" ]] || fail "開發 override 有未綁 127.0.0.1 的 port：$non_loopback"
echo "開發 override 的 port 都只綁 127.0.0.1"

for label in dev prod; do
  json_var="${label}_json"
  risky="$(jq -r '[.services | to_entries[] | select((.value.privileged // false) or ([(.value.volumes // [])[] | .source // ""] | any(test("docker\\.sock")))) | .key] | join(",")' <<<"${!json_var}")"
  [[ -z "$risky" ]] || fail "$label 組合中 $risky 使用 privileged 或掛載 Docker socket"
done
echo "沒有服務使用 privileged 或掛載 Docker socket"

monitoring_services=(prometheus alertmanager grafana loki promtail postgres-exporter redis-exporter node-exporter)
for label in dev prod; do
  json_var="${label}_json"
  for service in "${monitoring_services[@]}"; do
    jq -e --arg s "$service" '.services | has($s)' <<<"${!json_var}" >/dev/null \
      || fail "$label 組合缺少監控服務 ${service}（.env 要有 COMPOSE_PROFILES=monitoring）"
  done
done
echo "監控服務（${monitoring_services[*]}）在開發與 prod 組合都存在"

monitoring_json="$(printf '%s\n' "${monitoring_services[@]}" | jq -R . | jq -s .)"
for label in dev prod; do
  json_var="${label}_json"
  coupled="$(jq -r --argjson m "$monitoring_json" '[.services | to_entries[] | select(.key == "api" or .key == "worker") | select(((.value.depends_on // {}) | keys) - ((.value.depends_on // {}) | keys - $m) | length > 0) | .key] | join(",")' <<<"${!json_var}")"
  [[ -z "$coupled" ]] || fail "$label 組合中 $coupled 依賴監控服務（監控停掉時平台必須照常運作）"
done
echo "api、worker 不依賴任何監控服務"

exposed="$(jq -r --argjson m "$monitoring_json" '[.services | to_entries[] | select(.key as $k | $m | index($k)) | select(.key != "grafana") | select((.value.ports // []) | length > 0) | .key] | join(",")' <<<"$prod_json")"
[[ -z "$exposed" ]] || fail "prod 組合中 $exposed 對主機發布了 port（只有 grafana 可以）"
grafana_hosts="$(jq -r '[(.services.grafana.ports // [])[] | select((.host_ip // "") != "127.0.0.1") | .published] | join(",")' <<<"$prod_json")"
[[ -z "$grafana_hosts" ]] || fail "prod 組合中 grafana 的 port 沒有只綁 127.0.0.1：$grafana_hosts"
echo "prod 組合中監控服務只有 grafana 綁 127.0.0.1"
