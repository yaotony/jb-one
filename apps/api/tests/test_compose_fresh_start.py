"""全新主機啟動需要的 compose 設定（#163）：靜態檢查，不啟動容器。"""

from __future__ import annotations

import re
from typing import Any

import yaml

from tests.conftest import REPO_ROOT

SEED_VARIABLES = {
    "SEED_ADMIN_EMAIL",
    "SEED_ADMIN_PASSWORD",
    "SEED_ADMIN_EMPLOYEE_NO",
    "SEED_ADMIN_USERNAME",
    "SEED_DEMO_FLOW_PROJECT_ID",
    "SEED_DEMO_FLOW_SMTP_CONNECTION_ID",
}


def _read(path: str) -> str:
    return (REPO_ROOT / path).read_text(encoding="utf-8")


def _services(path: str) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(_read(path))["services"]
    return data


def test_n8n_nodes_build_installs_dev_dependencies() -> None:
    """n8n image 是 NODE_ENV=production，不明講的話 npm ci 不裝 typescript。"""
    assert re.search(r"^npm ci .*--include=dev", _read("integrations/n8n/build-nodes.sh"), re.M)


def test_n8n_role_can_create_schema_but_gets_nothing_in_public() -> None:
    script = _read("integrations/n8n/db-init.sh")
    assert "GRANT CONNECT, CREATE ON DATABASE %I TO %I" in script
    assert "REVOKE ALL ON SCHEMA public FROM %I" in script
    assert "REVOKE ALL ON ALL TABLES IN SCHEMA public FROM %I" in script


def test_api_image_owns_every_writable_data_volume() -> None:
    """新的 named volume 沿用 image 目錄的擁有者；沒先建好就是 root，uid 10001 寫不進去。"""
    dockerfile = _read("apps/api/Dockerfile").replace("\\\n", " ")
    chown = re.search(r"chown app:app ([^&\n]+)", dockerfile)
    assert chown is not None
    owned = set(chown.group(1).split())

    writable: set[str] = set()
    for service in _services("docker-compose.yml").values():
        if not str(service.get("image", "")).startswith("${API_IMAGE"):
            continue
        for volume in service.get("volumes", []):
            source, target, *mode = volume.split(":")
            if "ro" in mode or source.startswith("restore-"):
                continue
            if target.startswith("/data/"):
                writable.add(target)

    assert "/data/knowledge" in writable
    assert writable <= owned, sorted(writable - owned)


def test_make_seed_passes_seed_variables_only_to_one_off_service() -> None:
    assert "run --rm migrate python /srv/database/seeds/seed.py" in _read("Makefile")

    services = _services("docker-compose.yml")
    migrate = services["migrate"]
    assert migrate["profiles"] == ["tools"]
    for name in SEED_VARIABLES:
        assert migrate["environment"][name] == f"${{{name}:-}}", name

    # 管理員密碼不進常駐服務
    for name, service in services.items():
        if name != "migrate":
            assert not SEED_VARIABLES & set(service.get("environment", {})), name
