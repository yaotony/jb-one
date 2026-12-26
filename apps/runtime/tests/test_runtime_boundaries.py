"""模組邊界（#82）：`jb_one_runtime` 不可以 import 平台的 `app` 套件。

runtime 是獨立服務，只信任 token 與自己的資料庫角色；需要的設定、日誌、錯誤格式各自複製最小一份。
用 ast 掃原始碼（含 `from app import x`、`import app.core`、`from app.core import x`）。
"""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "jb_one_runtime"


def imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.append(node.module)
    return modules


def test_package_is_found_and_has_modules() -> None:
    files = sorted(PACKAGE.rglob("*.py"))
    assert len(files) >= 20, "找不到 jb_one_runtime 的原始碼，邊界測試會變成空測試"
    assert PACKAGE / "ddl" / "planner.py" in files


def test_runtime_never_imports_the_platform_app_package() -> None:
    offenders: list[str] = []
    for path in sorted(PACKAGE.rglob("*.py")):
        for module in imported_modules(path):
            if module == "app" or module.startswith("app."):
                offenders.append(f"{path.relative_to(PACKAGE.parent)}: {module}")

    assert offenders == [], "jb_one_runtime 不可以 import app：\n" + "\n".join(offenders)


def test_runtime_does_not_import_worker_or_other_platform_packages() -> None:
    forbidden = ("jb_one_worker", "jb_one_agents", "jb_one_llm", "jb_one_sandbox", "jb_one_git")
    offenders = [
        f"{path.name}: {module}"
        for path in sorted(PACKAGE.rglob("*.py"))
        for module in imported_modules(path)
        if module.split(".")[0] in forbidden
    ]
    assert offenders == []
