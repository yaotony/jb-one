# infrastructure

- `docker/`：Docker Sandbox 的 base image（`sandbox-python.Dockerfile`、`sandbox-node.Dockerfile`，`make sandbox-images`；P4-c #51）；compose 檔放在 repo 根目錄
- `nginx/`：反向代理設定（之後的票）
- `monitoring/`：Prometheus、Alertmanager、Grafana、Loki、promtail 設定與預置儀表板（#45，compose profile `monitoring`）
- `ci-cd/`：CI/CD 說明（workflow 實際檔案在 `.github/workflows/`）
- `deployment/`：正式環境部署腳本與說明（之後的票）
