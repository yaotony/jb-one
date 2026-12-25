#!/usr/bin/env bash
# 用 Trivy 掃平台用到的 container image（P5-g #71）：
#   - Dockerfile 的 ARG *_IMAGE 基底 image（python、node、uv）
#   - docker-compose.yml 直接指定的 image（postgres、redis）
# CRITICAL（且上游已有修正版）→ 失敗；HIGH 只列出，因為上游 debian／alpine 基底 image 幾乎永遠有
# HIGH 等級的未修補套件，擋下來只會讓 CI 長期紅燈。忽略清單在 .trivyignore.yaml（每筆要寫理由與到期日）。
# 需要：trivy 在 PATH（CI 由 ci.yml 下載並驗 checksum）。
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

images=()
while IFS= read -r line; do
  images+=("${line#*=}")
done < <(grep -hE '^ARG [A-Z_]*_IMAGE=' apps/api/Dockerfile apps/web/Dockerfile)
while IFS= read -r line; do
  images+=("$(echo "$line" | sed -E 's/^[[:space:]]*image:[[:space:]]*//')")
done < <(grep -E '^[[:space:]]+image: [a-z]' docker-compose.yml)

status=0
for image in "${images[@]}"; do
  echo "::group::trivy image ${image}"
  trivy image --scanners vuln --severity HIGH --ignore-unfixed --exit-code 0 --quiet \
    --ignorefile .trivyignore.yaml --format table "$image" || true
  if ! trivy image --scanners vuln --severity CRITICAL --ignore-unfixed --exit-code 1 --quiet \
    --ignorefile .trivyignore.yaml --format table "$image"; then
    echo "::error::${image} 有 CRITICAL 弱點（上游已有修正版）"
    status=1
  fi
  echo "::endgroup::"
done
exit "$status"
