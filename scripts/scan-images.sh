#!/usr/bin/env bash
# 用 Trivy 掃平台用到的 container image（P5-g #71）：
#   - Dockerfile 的 ARG *_IMAGE 基底 image（python、node、uv）
#   - docker-compose.yml 與 docker-compose.prod.yml 直接指定的 image（postgres、redis、只在 prod 的 nginx 等；去重）
# CRITICAL（且上游已有修正版）→ 失敗；HIGH 只列出，因為上游 debian／alpine 基底 image 幾乎永遠有
# HIGH 等級的未修補套件，擋下來只會讓 CI 長期紅燈。忽略清單在 .trivyignore.yaml（每筆要寫理由與到期日）。
# 需要：trivy 在 PATH（CI 由 ci.yml 下載並驗 checksum）。
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

images=()
while IFS= read -r line; do
  images+=("${line#*=}")
done < <(grep -hE '^ARG [A-Z_]*_IMAGE=' apps/api/Dockerfile apps/web/Dockerfile)
while IFS= read -r image; do
  images+=("$image")
done < <(grep -hE '^[[:space:]]+image: [a-z]' docker-compose.yml docker-compose.prod.yml \
  | sed -E 's/^[[:space:]]*image:[[:space:]]*//' | sort -u)

# 只回報、不失敗的 image（格式 image=到期日）：上游 1.x 維護線已無修正版、要等大版本升級的 image。
# 到期後恢復失敗，逼著處理。每筆要在 docs/SECURITY.md 風險表寫理由。
#   n8nio/n8n:1.123.112：CRITICAL 都要 n8n 2.x 才修（CVE-2025-68668、CVE-2026-25115 Python Code 節點、
#   alpine 的 brotli／openssh、node-tar 等，每次 DB 更新都會多），升級見 #144；平台白名單已拒絕 Python Code 節點。
report_only=(
  "n8nio/n8n:1.123.112=2027-03-31"
)
today=$(date -u +%Y-%m-%d)

status=0
for image in "${images[@]}"; do
  echo "::group::trivy image ${image}"
  trivy image --scanners vuln --severity HIGH --ignore-unfixed --exit-code 0 --quiet \
    --ignorefile .trivyignore.yaml --format table "$image" || true
  critical_exit=1
  for entry in "${report_only[@]}"; do
    if [[ "${entry%%=*}" == "$image" && ! "$today" > "${entry#*=}" ]]; then
      critical_exit=0
      echo "::warning::${image} 的 CRITICAL 只回報不失敗（到 ${entry#*=}，見 scripts/scan-images.sh 與 #144）"
    fi
  done
  if ! trivy image --scanners vuln --severity CRITICAL --ignore-unfixed --exit-code "$critical_exit" --quiet \
    --ignorefile .trivyignore.yaml --format table "$image"; then
    echo "::error::${image} 有 CRITICAL 弱點（上游已有修正版）"
    status=1
  fi
  echo "::endgroup::"
done
exit "$status"
