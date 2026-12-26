#!/usr/bin/env bash
# 驗證 compose 檔：
#   1. 基底＋開發 override、基底＋prod 兩種組合都能通過 `docker compose config`
#   2. 基底與 prod 組合中，postgres／redis 沒有對主機發布任何 port
#   3. prod 組合的每個 image 都有明確 tag，且不是 latest
#   4. 開發 override 發布的 port 只綁 127.0.0.1
#   5. 沒有服務使用 privileged；只有 sandbox-worker 可以掛 Docker socket（P4-c #51）
#   6. sandbox-worker：不帶 Gitea 管理 token 等平台秘密、不對外開 port、read_only、cap_drop ALL、
#      no-new-privileges、只聽 sandbox 佇列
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
