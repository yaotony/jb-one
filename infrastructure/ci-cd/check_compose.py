"""檢查展開後的 Compose 設定是否符合平台的安全規範。

用法：python3 check_compose.py <docker compose config --format json 的輸出檔>...
"""

import json
import sys
from pathlib import Path
from typing import Any

INTERNAL_ONLY = ("postgres", "redis")


def find_problems(config: dict[str, Any]) -> list[str]:
    services: dict[str, dict[str, Any]] = config["services"]
    problems = [f"缺少服務 {name}" for name in INTERNAL_ONLY if name not in services]
    for name, service in services.items():
        image = service.get("image", "")
        tag = image.rpartition("/")[2].partition(":")[2]
        if not tag or tag == "latest":
            problems.append(f"{name}：image 沒有固定版本（{image or '未指定'}）")
        if name in INTERNAL_ONLY and service.get("ports"):
            problems.append(f"{name}：不可發布 port 到主機")
        if service.get("privileged"):
            problems.append(f"{name}：不可使用 privileged")
        if any("docker.sock" in str(volume) for volume in service.get("volumes", [])):
            problems.append(f"{name}：不可掛載 Docker socket")
    return problems


def main(paths: list[str]) -> int:
    failed = not paths
    for path in paths:
        for problem in find_problems(json.loads(Path(path).read_text(encoding="utf-8"))):
            print(f"{path}: {problem}")
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
