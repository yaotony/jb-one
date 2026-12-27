#!/usr/bin/env bash
# 驗證 compose 檔：
#   1. 基底＋開發 override、基底＋prod 兩種組合都能通過 `docker compose config`
#   2. 基底與 prod 組合中，postgres／redis／n8n／event-dispatcher 沒有對主機發布任何 port
#   3. prod 組合的每個 image 都有明確 tag，且不是 latest
#   4. 開發 override 發布的 port 只綁 127.0.0.1
#   5. 沒有服務使用 privileged；只有 sandbox-worker 可以掛 Docker socket（P4-c #51）
#   6. sandbox-worker：不帶 Gitea 管理 token 等平台秘密、不對外開 port、read_only、cap_drop ALL、
#      no-new-privileges、只聽 sandbox 佇列
#   7. 監控服務（#45）在開發與 prod 組合都存在（.env 的 COMPOSE_PROFILES=monitoring）；
#      api、worker 不依賴任何監控服務；prod 組合中監控服務只有 grafana 發布 port 且只綁 127.0.0.1
#   8. 開發與 prod 組合中，不同服務不會發布同一個主機 port
#   9. runtime（Metadata Runtime，#82）：存在且 read_only、cap_drop ALL、no-new-privileges；
#      環境變數沒有平台資料庫帳號與其他平台秘密（DATABASE_URL、POSTGRES_PASSWORD、SECRETS_ENCRYPTION_KEY、
#      SERVICE_SIGNING_SECRET、GITEA_ADMIN_TOKEN、ANTHROPIC_API_KEY、ENTRA_CLIENT_SECRET）；
#      api、worker 的環境變數沒有 runtime 資料庫角色的密碼或連線字串
#      （RUNTIME_DB_PASSWORD、RUNTIME_ADMIN_DB_PASSWORD、RUNTIME_DATABASE_URL、RUNTIME_ADMIN_DATABASE_URL）
#  10. code-services 網路（P4-f #54，程式碼服務 container 唯一連接的網路）：internal（沒有對外路由），
#      而且只有 api（代理）、postgres（應用資料庫）、sandbox-worker（健康檢查）接在上面
#  11. 弱點資料庫 volume `trivy-db`（P5-c #74）：名稱固定 jb-one-trivy-db；只有 ops-worker 可寫，
#      sandbox-worker 一定要以唯讀掛載，其他服務都不能掛
#  13. 備份服務的掛載限制（P7-h #60、#159）：gitea-backup-worker、registry-backup-worker 對來源 volume
#      只能唯讀、只消費自己的佇列、不對外開 port、read_only、cap_drop ALL 且不加回、no-new-privileges；
#      registry-data 只有 registry 可寫、只有 registry-backup-worker 唯讀掛載；還原演練對備份 volume
#      唯讀，臨時服務不掛任何正式 volume
#  12. Nginx 反向代理（P5-e1 #139，只在 prod 組合）：固定 tag、read_only、cap_drop ALL 且只加回
#      NET_BIND_SERVICE、no-new-privileges、設定檔唯讀掛載、TLS 憑證唯讀掛載；**只有 nginx 發布 80／443**，
#      其他服務發布的 port 一律只綁 127.0.0.1；api 與 runtime 的 FORWARDED_ALLOW_IPS 等於 nginx 在 edge 網路
#      的固定位址（不可以是 *）
# 需要：docker compose v2、jq、repo 根目錄的 .env（CI 由 .env.example 複製）
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# prod 組合強制 INTEGRATIONS_ENCRYPTION_KEY 非空（#61），而 .env.example 刻意留空（不放可用的金鑰）。
# 只為了讓 `docker compose config` 能渲染而給一個佔位值；這支腳本不會啟動任何容器。
export INTEGRATIONS_ENCRYPTION_KEY="${INTEGRATIONS_ENCRYPTION_KEY:-compose-check-placeholder}"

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
  published="$(jq -r '[.services | to_entries[] | select(.key == "postgres" or .key == "redis" or .key == "n8n" or .key == "n8n-import" or .key == "n8n-db-init" or .key == "event-dispatcher") | select((.value.ports // []) | length > 0) | .key] | join(",")' <<<"${!json_var}")"
  [[ -z "$published" ]] || fail "$label 組合中 $published 對主機發布了 port"
done
echo "postgres／redis／n8n／event-dispatcher 在基底與 prod 組合都沒有對主機開 port"

bad_images="$(jq -r '.services | to_entries[] | (.value.image // "") as $img | select($img == "" or ($img | test(":latest$")) or ($img | test(":") | not)) | "\(.key)=\($img)"' <<<"$prod_json")"
[[ -z "$bad_images" ]] || fail "prod 組合有未固定版本的 image：$bad_images"
echo "prod 組合所有 image 都是固定版本 tag"

non_loopback="$(jq -r '[.services | to_entries[] | (.value.ports // [])[] | select((.host_ip // "") != "127.0.0.1") | .published] | join(",")' <<<"$dev_json")"
[[ -z "$non_loopback" ]] || fail "開發 override 有未綁 127.0.0.1 的 port：$non_loopback"
echo "開發 override 的 port 都只綁 127.0.0.1"

for label in dev prod; do
  json_var="${label}_json"
  privileged="$(jq -r '[.services | to_entries[] | select(.value.privileged // false) | .key] | join(",")' <<<"${!json_var}")"
  [[ -z "$privileged" ]] || fail "$label 組合中 $privileged 使用 privileged"
  socket="$(jq -r '[.services | to_entries[] | select(.key != "sandbox-worker") | select([(.value.volumes // [])[] | .source // ""] | any(test("docker\\.sock"))) | .key] | join(",")' <<<"${!json_var}")"
  [[ -z "$socket" ]] || fail "$label 組合中 $socket 掛載 Docker socket（只有 sandbox-worker 可以）"

  sandbox="$(jq -c '.services["sandbox-worker"] // empty' <<<"${!json_var}")"
  [[ -n "$sandbox" ]] || fail "$label 組合缺少 sandbox-worker"
  leaked="$(jq -r '[(.environment // {}) | keys[] | select(test("^(GITEA_ADMIN_TOKEN|JWT_SECRET|SERVICE_SIGNING_SECRET|ANTHROPIC_API_KEY|ENTRA_CLIENT_SECRET|POSTGRES_PASSWORD|SEED_ADMIN_PASSWORD)$"))] | join(",")' <<<"$sandbox")"
  [[ -z "$leaked" ]] || fail "$label 組合的 sandbox-worker 帶了不該有的憑證：$leaked"
  jq -e '((.ports // []) | length == 0)
    and (.read_only == true)
    and ((.cap_drop // []) | index("ALL") != null)
    and ((.security_opt // []) | any(. == "no-new-privileges:true"))
    and ([(.command // []) | if type == "array" then .[] else . end | tostring] | any(test("--queues=sandbox")))' \
    <<<"$sandbox" > /dev/null || fail "$label 組合的 sandbox-worker 缺少加固設定（無 port、read_only、cap_drop ALL、no-new-privileges、--queues=sandbox）"
done
echo "沒有服務使用 privileged；只有 sandbox-worker 掛 Docker socket，且它不帶平台秘密並已加固"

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

# 不同服務不能發布同一個主機 port（例如 Gitea 與 Grafana 都用 3001 時，compose config 不會報錯但啟動失敗）
for label in dev prod; do
  json_var="${label}_json"
  dup="$(jq -r '[.services | to_entries[] | (.value.ports // [])[] | "\(.host_ip // ""):\(.published)"] | group_by(.) | map(select(length > 1) | .[0]) | join(",")' <<<"${!json_var}")"
  [[ -z "$dup" ]] || fail "$label 組合中有多個服務發布同一個主機 port：$dup"
done
echo "開發與 prod 組合沒有重複的主機 port"

# runtime 只用 runtime／runtime_admin 兩個受限的資料庫角色，不能拿到平台的資料庫帳號與秘密；
# 反過來，api、worker 也不能拿到 runtime 角色的密碼（否則平台程式碼被攻破就能直接讀應用資料）
for label in dev prod; do
  json_var="${label}_json"
  runtime="$(jq -c '.services.runtime // empty' <<<"${!json_var}")"
  [[ -n "$runtime" ]] || fail "$label 組合缺少 runtime 服務"
  jq -e '(.read_only == true)
    and ((.cap_drop // []) | index("ALL") != null)
    and ((.security_opt // []) | any(. == "no-new-privileges:true"))' \
    <<<"$runtime" > /dev/null || fail "$label 組合的 runtime 缺少加固設定（read_only、cap_drop ALL、no-new-privileges）"
  leaked="$(jq -r '[(.environment // {}) | keys[] | select(test("^(DATABASE_URL|POSTGRES_PASSWORD|SECRETS_ENCRYPTION_KEY|SERVICE_SIGNING_SECRET|GITEA_ADMIN_TOKEN|ANTHROPIC_API_KEY|ENTRA_CLIENT_SECRET)$"))] | join(",")' <<<"$runtime")"
  [[ -z "$leaked" ]] || fail "$label 組合的 runtime 帶了平台的資料庫帳號或秘密：$leaked"
  for service in api worker; do
    leaked="$(jq -r --arg s "$service" '[(.services[$s].environment // {}) | keys[] | select(test("^(RUNTIME_DB_PASSWORD|RUNTIME_ADMIN_DB_PASSWORD|RUNTIME_DATABASE_URL|RUNTIME_ADMIN_DATABASE_URL)$"))] | join(",")' <<<"${!json_var}")"
    [[ -z "$leaked" ]] || fail "$label 組合的 $service 帶了 runtime 資料庫角色的密碼或連線字串：$leaked"
  done
done
echo "runtime 已加固且不帶平台的資料庫帳號與秘密；api、worker 沒有 runtime 資料庫角色的密碼"

# 程式碼服務 container 的網路：沒有對外路由，平台這邊只放代理、資料庫與做健康檢查的 sandbox-worker
for label in dev prod; do
  json_var="${label}_json"
  jq -e '.networks["code-services"].internal == true' <<<"${!json_var}" > /dev/null \
    || fail "$label 組合的 code-services 網路不是 internal"
  members="$(jq -r '[.services | to_entries[] | select((.value.networks // {}) | has("code-services")) | .key] | sort | join(",")' <<<"${!json_var}")"
  [[ "$members" == "api,postgres,sandbox-worker" ]] \
    || fail "$label 組合接上 code-services 網路的服務應該只有 api、postgres、sandbox-worker，實際是：$members"
done
echo "code-services 網路是 internal，只有 api、postgres、sandbox-worker 接在上面"

# 弱點資料庫（Trivy DB）：ops-worker 每日下載、是唯一可寫的服務；sandbox-worker 唯讀（掃描容器也是唯讀掛載）
for label in dev prod; do
  json_var="${label}_json"
  jq -e '.volumes["trivy-db"].name == "jb-one-trivy-db"' <<<"${!json_var}" > /dev/null \
    || fail "$label 組合的 trivy-db volume 名稱必須固定為 jb-one-trivy-db（sandbox-worker 以這個名稱掛進掃描容器）"
  writers="$(jq -r '[.services | to_entries[] | select([(.value.volumes // [])[] | select(.source == "trivy-db") | select((.read_only // false) | not)] | length > 0) | .key] | sort | join(",")' <<<"${!json_var}")"
  [[ "$writers" == "ops-worker" ]] \
    || fail "$label 組合可寫 trivy-db 的服務應該只有 ops-worker，實際是：${writers:-（沒有）}"
  readers="$(jq -r '[.services | to_entries[] | select([(.value.volumes // [])[] | select(.source == "trivy-db") | select(.read_only == true)] | length > 0) | .key] | sort | join(",")' <<<"${!json_var}")"
  [[ "$readers" == "sandbox-worker" ]] \
    || fail "$label 組合唯讀掛載 trivy-db 的服務應該只有 sandbox-worker，實際是：${readers:-（沒有）}"
done
echo "trivy-db 只有 ops-worker 可寫，sandbox-worker 唯讀掛載"

# 備份服務：來源 volume 唯讀、已加固、只消費自己的佇列
drill_dev_json="$(render --profile restore-drill)"
drill_prod_json="$(render -f docker-compose.yml -f docker-compose.prod.yml --profile restore-drill)"

# mounts <json> <服務> → 排序後的 `volume:ro|rw` 清單
mounts() {
  jq -r --arg s "$2" '[(.services[$s].volumes // [])[] | "\(.source):\(if .read_only then "ro" else "rw" end)"] | sort | join(",")' <<<"$1"
}

for label in dev prod; do
  json_var="${label}_json"
  for entry in \
    "gitea-backup-worker|gitea-backup|backups:rw,gitea-config:ro,gitea-data:ro" \
    "registry-backup-worker|registry-backup|backups:rw,registry-data:ro"; do
    IFS='|' read -r service queue expected <<<"$entry"
    worker="$(jq -c --arg s "$service" '.services[$s] // empty' <<<"${!json_var}")"
    [[ -n "$worker" ]] || fail "$label 組合缺少 $service"
    actual="$(mounts "${!json_var}" "$service")"
    [[ "$actual" == "$expected" ]] || fail "$label 組合的 $service 掛載應該是 ${expected}，實際是：$actual"
    jq -e --arg q "--queues=$queue" '((.ports // []) | length == 0)
      and (.read_only == true)
      and ((.cap_drop // []) | index("ALL") != null)
      and ((.cap_add // []) | length == 0)
      and ((.security_opt // []) | any(. == "no-new-privileges:true"))
      and ([(.command // [])[] | tostring] | any(. == $q))' \
      <<<"$worker" > /dev/null || fail "$label 組合的 $service 缺少加固設定（無 port、read_only、cap_drop ALL、no-new-privileges、只聽 ${queue} 佇列）"
    leaked="$(jq -r '[(.environment // {}) | keys[] | select(test("^(GITEA_ADMIN_TOKEN|JWT_SECRET|SERVICE_SIGNING_SECRET|SECRETS_ENCRYPTION_KEY|ANTHROPIC_API_KEY|ENTRA_CLIENT_SECRET)$"))] | join(",")' <<<"$worker")"
    [[ -z "$leaked" ]] || fail "$label 組合的 $service 帶了不該有的憑證：$leaked"
  done

  drill_var="drill_${label}_json"
  writers="$(jq -r '[.services | to_entries[] | select([(.value.volumes // [])[] | select(.source == "registry-data") | select((.read_only // false) | not)] | length > 0) | .key] | sort | join(",")' <<<"${!drill_var}")"
  [[ "$writers" == "registry" ]] || fail "$label 組合可寫 registry-data 的服務應該只有 registry，實際是：${writers:-（沒有）}"
  readers="$(jq -r '[.services | to_entries[] | select([(.value.volumes // [])[] | select(.source == "registry-data") | select(.read_only == true)] | length > 0) | .key] | sort | join(",")' <<<"${!drill_var}")"
  [[ "$readers" == "registry-backup-worker" ]] \
    || fail "$label 組合唯讀掛載 registry-data 的服務應該只有 registry-backup-worker，實際是：${readers:-（沒有）}"

  for entry in \
    "restore-drill|backups:ro" \
    "restore-gitea-drill|backups:ro,restore-gitea-config:rw,restore-gitea-data:rw" \
    "restore-registry-drill|backups:ro,restore-registry-data:rw" \
    "restore-registry|restore-registry-data:rw"; do
    IFS='|' read -r service expected <<<"$entry"
    actual="$(mounts "${!drill_var}" "$service")"
    [[ "$actual" == "$expected" ]] || fail "$label 組合的 $service 掛載應該是 ${expected}，實際是：${actual:-（沒有）}"
    jq -e --arg s "$service" '.services[$s] | ((.ports // []) | length == 0) and ((.cap_add // []) | length == 0)' \
      <<<"${!drill_var}" > /dev/null || fail "$label 組合的 $service 不可發布 port 或加 capability"
  done
done
echo "備份服務對來源 volume 唯讀且已加固；registry-data 只有 registry 可寫；還原演練對備份唯讀、不掛正式 volume"

# Nginx（P5-e1 #139）：唯一的對外入口，而且已加固；uvicorn 只信任它的 X-Forwarded-For
nginx="$(jq -c '.services.nginx // empty' <<<"$prod_json")"
[[ -n "$nginx" ]] || fail "prod 組合缺少 nginx 服務"
jq -e '(.read_only == true)
  and ((.cap_drop // []) | index("ALL") != null)
  and ((.cap_add // []) == ["NET_BIND_SERVICE"])
  and ((.security_opt // []) | any(. == "no-new-privileges:true"))
  and ([(.volumes // [])[] | select(.target == "/etc/nginx/nginx.conf") | .read_only] == [true])
  and ([(.volumes // [])[] | select(.target | startswith("/etc/nginx/tls/")) | .read_only] == [true, true])
  and ([(.ports // [])[] | .target] | sort == [80, 443])' \
  <<<"$nginx" > /dev/null \
  || fail "prod 組合的 nginx 缺少加固設定（read_only、cap_drop ALL＋只有 NET_BIND_SERVICE、no-new-privileges、設定與憑證唯讀掛載、只開 80／443）"
others="$(jq -r '[.services | to_entries[] | select(.key != "nginx") | (.value.ports // [])[] | select((.host_ip // "") != "127.0.0.1" or .target == 80 or .target == 443 or .published == "80" or .published == "443") | .published] | join(",")' <<<"$prod_json")"
[[ -z "$others" ]] || fail "prod 組合中 nginx 以外的服務對外發布了 port（或用了 80／443）：$others"
nginx_ip="$(jq -r '.services.nginx.networks.edge.ipv4_address // empty' <<<"$prod_json")"
[[ -n "$nginx_ip" ]] || fail "prod 組合的 nginx 在 edge 網路沒有固定位址"
for service in api runtime; do
  allowed="$(jq -r --arg s "$service" '.services[$s].environment.FORWARDED_ALLOW_IPS // empty' <<<"$prod_json")"
  [[ "$allowed" == "$nginx_ip" ]] \
    || fail "prod 組合的 $service 的 FORWARDED_ALLOW_IPS（${allowed:-未設定}）必須等於 nginx 的位址 ${nginx_ip}"
done
for label in dev base; do
  json_var="${label}_json"
  jq -e '.services | has("nginx") | not' <<<"${!json_var}" > /dev/null || fail "$label 組合不應該有 nginx（只在 prod）"
done
echo "prod 組合只有 nginx 發布 80／443 且已加固；api、runtime 只信任 nginx（${nginx_ip}）的 X-Forwarded-For"
