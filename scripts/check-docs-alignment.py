#!/usr/bin/env python3
"""文件與程式碼的對照抽查（P3-g #85）。

從文件抽出「可以在程式碼找到對應」的名稱，逐一確認程式碼裡真的有；列出找不到的。

| 文件 | 抽出的東西 | 對照的程式碼 |
|---|---|---|
| docs/API_SPEC.md | 端點路徑（含方法）、錯誤碼、事件名稱 | FastAPI 實際註冊的路由（api 與 runtime 兩個 app）、原始碼裡的常數 |
| docs/ERD.md | 資料表名稱 | ORM `__tablename__`、Alembic migration、應用 schema 固定表 DDL |
| docs/SECURITY.md | 權限碼、錯誤碼與常數、資料庫角色 | `core/permissions.py`、原始碼、DB 角色 migration |
| docs/DEVELOPMENT.md | 環境變數 | `.env.example`、compose、Settings 類別、腳本 |

| Phase 5（P5-h #79） | 路由、資料表與欄位、權限碼、錯誤碼、SSE 與平台事件、稽核 action、Agent、文件段落 | 程式碼，與 API_SPEC、ERD、SECURITY、AGENTS_CATALOG、OPERATIONS、GLOSSARY、README 等 |
| 數字與版本 | ERD 與 ARCHITECTURE 的資料表總數、migration 最新編號、任務樹階段數 | migration 檔、ORM、`STAGES` |

另外反向列出「程式碼有、文件沒有」的路由與資料表（只提示，不算失敗）。

用法：
    python3 scripts/check-docs-alignment.py            # 摘要與找不到的項目
    python3 scripts/check-docs-alignment.py --verbose  # 同時列出每一項的對照結果
結束碼：有找不到的項目為 1，否則 0。

取得路由需要 `uv`（在 apps/api 的環境載入兩個 FastAPI app，不連資料庫、不需要 .env）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"

SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    ".next",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "__pycache__",
    "dist",
    "build",
    "coverage",
    ".turbo",
}
CODE_SUFFIXES = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".mjs",
    ".sql",
    ".yml",
    ".yaml",
    ".sh",
    ".toml",
    ".json",
    ".tmpl",
}
CODE_NAMES = {".env.example", "Makefile"}
IGNORED_FILES = {"pnpm-lock.yaml", "uv.lock", "package-lock.json"}
MAX_FILE_BYTES = 1_500_000


# ---------------------------------------------------------------- 程式碼索引


def iter_code_files():
    for dirpath, dirnames, filenames in os.walk(ROOT):
        rel = Path(dirpath).relative_to(ROOT)
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        if rel.parts[:1] == ("docs",):
            dirnames[:] = []
            continue
        for name in filenames:
            path = Path(dirpath) / name
            if name in IGNORED_FILES:
                continue
            if path.suffix in CODE_SUFFIXES or name in CODE_NAMES or name.startswith("Dockerfile"):
                if path.stat().st_size <= MAX_FILE_BYTES:
                    yield path


class CodeIndex:
    def __init__(self) -> None:
        self.files: dict[Path, str] = {}
        for path in iter_code_files():
            try:
                self.files[path] = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
        self.blob = "\n".join(self.files.values())

    def word(self, name: str, *, ignore_case: bool = False) -> bool:
        flags = re.IGNORECASE if ignore_case else 0
        return (
            re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", self.blob, flags)
            is not None
        )

    def env(self, name: str) -> bool:
        """環境變數：可能是 `.env.example`／compose 的大寫、pydantic 欄位的小寫，或 `GITEA__security__NAME` 這類前綴。"""
        return (
            re.search(
                rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", self.blob, re.IGNORECASE
            )
            is not None
        )

    def contains(self, needle: str) -> bool:
        return needle in self.blob

    def read(self, rel: str) -> str:
        path = ROOT / rel
        return path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""


# ---------------------------------------------------------------- 路由


ROUTE_PROBE = r"""
import json, os, re
from pathlib import Path
for k, v in {
    "DATABASE_URL": "postgresql+asyncpg://u:p@localhost/x",
    "REDIS_URL": "redis://localhost:6379/0",
    "RUNTIME_DATABASE_URL": "postgresql+asyncpg://u:p@localhost/x",
    "RUNTIME_ADMIN_DATABASE_URL": "postgresql+asyncpg://u:p@localhost/x",
    "JWT_SECRET": "x" * 40,
}.items():
    os.environ.setdefault(k, v)
out = {"api": [], "runtime": []}
from app.main import create_app as create_api
for path, item in create_api().openapi()["paths"].items():
    for method in item:
        out["api"].append([method.upper(), path])
from jb_one_runtime.main import create_app as create_runtime
for path, item in create_runtime().openapi()["paths"].items():
    for method in item:
        out["runtime"].append([method.upper(), path])
# include_in_schema=False 的路由不在 OpenAPI，從原始碼的裝飾器補上
root = Path(os.environ["JB_ONE_ROOT"])
for py in (root / "apps/api/app/api").rglob("*.py"):
    text = py.read_text(encoding="utf-8")
    if "include_in_schema=False" not in text:
        continue
    prefix = "/api/v1" if "v1" in py.parts else ""
    for m in re.finditer(r"@router\.(get|post|put|patch|delete)\(\s*\"([^\"]+)\"", text):
        out["api"].append([m.group(1).upper(), prefix + m.group(2).replace("{path:path}", "{path}")])
    # `methods=` 可以是串列字面值，也可以是同一個檔案裡的常數（例如 n8n 代理的 `_PROXY_METHODS`）
    route_re = r"api_route\(\s*\"([^\"]+)\"[^)]*?methods=(\[[^\]]*\]|[A-Za-z_]\w*)"
    for m in re.finditer(route_re, text, re.S):
        spec = m.group(2)
        if not spec.startswith("["):
            const = re.search(rf"^{spec}\s*(?::[^=]+)?=\s*([\[({{][^\])}}]*[\])}}])", text, re.M)
            spec = const.group(1) if const else ""
        for method in re.findall(r"\"([A-Z]+)\"", spec):
            out["api"].append([method, prefix + m.group(1).replace("{path:path}", "{path}")])
from jb_one_llm.agents_catalog import AGENTS

out["agents"] = [
    {
        "code": a.code,
        "name": a.name,
        "implemented": a.implemented,
        "model": a.model_name,
        "budget": a.token_budget,
        "timeout": a.timeout_seconds,
        "retries": a.max_retries,
        "platform_logic": a.platform_logic,
    }
    for a in AGENTS
]
from jb_one_agents.orchestrator.stages import STAGES

out["stages"] = [st.key for st in STAGES]
print("ROUTES_JSON=" + json.dumps(out))
"""


def load_routes() -> dict[str, Any]:
    env = dict(os.environ, JB_ONE_ROOT=str(ROOT))
    proc = subprocess.run(
        ["uv", "run", "--frozen", "python", "-c", ROUTE_PROBE],
        cwd=ROOT / "apps/api",
        env=env,
        capture_output=True,
        text=True,
    )
    for line in proc.stdout.splitlines():
        if line.startswith("ROUTES_JSON="):
            data = json.loads(line[len("ROUTES_JSON=") :])
            for key in ("api", "runtime"):
                data[key] = [(m, p) for m, p in data[key]]
            return data
    sys.exit(f"無法載入 FastAPI 路由（需要 uv 與 apps/api 的相依套件）：\n{proc.stderr[-2000:]}")


def norm_path(path: str) -> str:
    return re.sub(r"\{[^}]*\}", "{}", path).rstrip("/") or "/"


# ---------------------------------------------------------------- 文件抽取


SPAN = re.compile(r"`([^`\n]+)`")
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
METHOD_ALT = "|".join(METHODS)
PATH_BODY = re.compile(r"(\.\.\.)?/[A-Za-z0-9_{}\-./*:]*")
# 不是 API 端點的路徑（只用在沒寫方法的 inline code；寫了方法的一律檢查）：
# 檔案系統、前端頁面、Gitea、registry、外部供應商
NON_API_PREFIXES = (
    "/srv/",
    "/var/",
    "/etc/",
    "/tmp/",
    "/usr/",
    "/opt/",
    "/dev/",
    "/app/",
    "/data/",
    "/home/",
    "/login",
    "/apps/",
    "/docs",
    "/openapi.json",
    "/api/v1/repos",  # Gitea API
    "/api/v1/user",  # Gitea API
    "/v2/",  # registry
    "/v1/",  # 外部供應商 API
)


def spans_with_line(text: str):
    """逐行產出 (行號, 整行, inline code)；略過 fenced code block。"""
    in_fence = False
    for lineno, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for m in SPAN.finditer(line):
            yield lineno, line, m.group(1).strip()


def extract_endpoints(text: str) -> list[tuple[int, str | None, str]]:
    """回傳 (行號, 方法或 None, 路徑)。只收「整段就是路徑」的 inline code。"""
    found: list[tuple[int, str | None, str]] = []
    text = text.split(STOP_HEADING, 1)[0]
    for lineno, line, span in spans_with_line(text):
        # 「沒有 `POST /agents`」這種明講不存在的端點不檢查
        before = line[: line.find(f"`{span}`")]
        if before.rstrip(" *").endswith(("沒有", "不做", "沒做", "例如")):
            continue
        method = None
        body = span
        m = re.match(rf"^({METHOD_ALT})\s+(.+)$", span)
        if m:
            method, body = m.group(1), m.group(2).strip()
        body = body.split("?", 1)[0].replace("{path:path}", "{path}")
        if body.endswith("/..."):  # `/apps/{app_code}/svc/...`：只看前綴
            body = body[:-3] + "*"
        if not PATH_BODY.fullmatch(body):
            continue
        if method is None:
            row = re.match(rf"^\|\s*({METHOD_ALT})\s*\|", line)  # 表格第一欄是單一方法
            if row and line.find(span) > row.end() - 1:
                method = row.group(1)
        found.append((lineno, method, body))
    return found


# 路由用一個 `{decision}` 參數涵蓋的兩條文件路徑
ALIASES = {
    "/approval/approve": "/approval/{decision}",
    "/approval/reject": "/approval/{decision}",
}
# 這個標題之後的章節描述「還沒有」的端點，不檢查
STOP_HEADING = "## 之後的端點"


def is_non_api(method: str | None, path: str) -> bool:
    if path == "/" or path.startswith("..."):
        return path == "/"
    return method is None and path.startswith(NON_API_PREFIXES)


# ---------------------------------------------------------------- 對照


class Result:
    def __init__(self, title: str) -> None:
        self.title = title
        self.checked: list[tuple[str, str]] = []
        self.missing: list[tuple[str, str]] = []
        self.skipped: list[tuple[str, str]] = []

    def ok(self, item: str, where: str = "") -> None:
        self.checked.append((item, where))

    def miss(self, item: str, where: str = "") -> None:
        self.missing.append((item, where))

    def skip(self, item: str, why: str) -> None:
        self.skipped.append((item, why))


def check_endpoints(routes: dict[str, Any]) -> tuple[Result, list[str]]:
    res = Result("API_SPEC 端點")
    text = (DOCS / "API_SPEC.md").read_text(encoding="utf-8")
    by_path: dict[str, set[str]] = defaultdict(set)
    for method, path in routes["api"] + routes["runtime"]:
        by_path[norm_path(path)].add(method)

    def candidates(method: str | None, doc_path: str) -> list[str]:
        doc = norm_path(doc_path)
        for short, full in ALIASES.items():
            if doc.endswith(short):
                doc = doc[: -len(short)] + norm_path(full)
        if doc.endswith("*"):
            prefix = doc[:-1].rstrip("/")
            return [p for p in by_path if p.startswith(prefix) or p.startswith(f"/api/v1{prefix}")]
        if doc.startswith("..."):
            return [p for p in by_path if p.endswith(doc[3:])]
        exact = [p for p in by_path if p in {doc, f"/api/v1{doc}"}]
        if exact:
            return exact
        # 章節已經寫了前綴的簡寫：`/records/{id}/history`、`/directory/users`
        short = [p for p in by_path if p.endswith(doc) and p.count("/") > doc.count("/")]
        if short or method is not None:
            return short
        # 沒寫方法的分組前綴：`/api/v1/auth`、`/ops/backups`、`/api/v1`
        return (
            [p for p in by_path if p.startswith((doc + "/", f"/api/v1{doc}/"))]
            if doc != "/"
            else []
        )

    def matches(method: str | None, doc_path: str) -> bool:
        cands = candidates(method, doc_path)
        if not cands:
            return False
        if method is None or "*" in doc_path:
            return True
        return any(method in by_path[p] for p in cands)

    seen: set[tuple[str | None, str]] = set()
    doc_specs = extract_endpoints(text)
    for lineno, method, path in doc_specs:
        if is_non_api(method, path):
            res.skip(path, "非 API 路徑（檔案、前端頁面、外部服務）")
            continue
        if (method, path) in seen:
            continue
        seen.add((method, path))
        label = f"{method + ' ' if method else ''}{path}"
        (res.ok if matches(method, path) else res.miss)(label, f"API_SPEC.md:{lineno}")

    # 反向：程式碼有、文件沒有的路由（用「某個文件路徑能解析到這條路由」判斷）
    covered: set[str] = set()
    for _l, _m, path in doc_specs:
        if not is_non_api(_m, path):
            covered.update(candidates(_m or "ANY", path))  # 有方法的寫法不走「分組前綴」的寬鬆比對
    undocumented = sorted(f"{m} {p}" for p, ms in by_path.items() if p not in covered for m in ms)
    return res, undocumented


def check_tables(idx: CodeIndex) -> tuple[Result, list[str]]:
    res = Result("ERD 資料表")
    text = (DOCS / "ERD.md").read_text(encoding="utf-8")

    def non_test_blob(*prefixes: str) -> str:
        return "\n".join(
            c
            for p, c in idx.files.items()
            if "tests" not in p.parts and str(p.relative_to(ROOT)).startswith(prefixes)
        )

    orm_tables = set(
        re.findall(
            r"__tablename__\s*=\s*[\"']([a-z0-9_]+)[\"']", non_test_blob("apps/", "database/")
        )
    )
    migration_tables = set(
        re.findall(r"create_table\(\s*[\"']([a-z0-9_]+)[\"']", non_test_blob("database/"))
    )
    fixed_src = idx.read("apps/runtime/jb_one_runtime/ddl/fixed_tables.py")
    # _FIXED_TABLES 的每一項是 ("表名", """欄位定義""", 索引)
    fixed_tables = set(re.findall(r"\(\s*\"([a-z_]+)\",\s*\"\"\"", fixed_src))
    known = orm_tables | migration_tables | fixed_tables

    documented: set[str] = set()
    for lineno, line in enumerate(text.splitlines(), 1):
        # 章節標題：`## departments`、`## refresh_tokens（0002）`、`### approval_instances`
        m = re.match(r"^#{2,4}\s+`?([a-z][a-z0-9_]*)`?\s*(?:[（(].*)?$", line)
        if m:
            name = m.group(1)
            documented.add(name)
            (res.ok if name in known else res.miss)(name, f"ERD.md:{lineno}")
    # 表格第一欄的表名（固定表清單等）
    for lineno, line in enumerate(text.splitlines(), 1):
        m = re.match(r"^\|\s*`([a-z][a-z0-9_]*)`\s*\|", line)
        if m and m.group(1) in known and m.group(1) not in documented:
            documented.add(m.group(1))
            res.ok(m.group(1), f"ERD.md:{lineno}（表格）")
    # 應用 schema 的固定表（不在 Alembic）：「**固定表**」到「**`physical`」之間的表格第一欄
    block = (
        text.split("**固定表**", 1)[-1].split("**`physical`", 1)[0] if "**固定表**" in text else ""
    )
    for lineno, line in enumerate(text.splitlines(), 1):
        m = re.match(r"^\|\s*`([a-z][a-z0-9_]*)`\s*\|", line)
        if m and f"`{m.group(1)}`" in block and line in block and m.group(1) not in {"表"}:
            name = m.group(1)
            if name in fixed_tables:
                res.ok(f"{name}（應用 schema 固定表）", f"ERD.md:{lineno}")
            else:
                res.miss(
                    f"{name}（應用 schema 固定表）", f"ERD.md:{lineno}（fixed_tables.py 沒有）"
                )
            documented.add(name)
    # mermaid 圖與內文反引號提到的表名
    for _l, _line, span in spans_with_line(text):
        if span in known:
            documented.add(span)
    for name in re.findall(r"^\s+([a-z][a-z0-9_]*)\s*\{", text, re.M):  # mermaid erDiagram 的實體
        documented.add(name)
        if name not in known and name not in {r for r in re.findall(r"\b[a-z_]+\b", fixed_src)}:
            res.miss(name, "ERD.md（erDiagram）")
    undocumented = sorted((orm_tables | migration_tables) - documented - {"alembic_version"})
    return res, undocumented


def check_security(idx: CodeIndex) -> Result:
    res = Result("SECURITY 權限碼、錯誤碼與常數、資料庫角色")
    text = (DOCS / "SECURITY.md").read_text(encoding="utf-8")
    perms_src = idx.read("apps/api/app/core/permissions.py")
    codes = set(re.findall(r"[\"']([a-z_]+\.[a-z_]+)[\"']", perms_src))
    domains = {c.split(".")[0] for c in codes}
    seen: set[str] = set()
    for lineno, _line, span in spans_with_line(text):
        if span in seen:
            continue
        if (
            re.fullmatch(r"[a-z_]+\.[a-z_]+", span)
            and span.split(".")[0] in domains
            and not span.endswith((".py", ".ts", ".md", ".sh", ".yml"))
        ):
            seen.add(span)
            if span in codes:
                res.ok(span, f"SECURITY.md:{lineno}（權限碼）")
            else:
                res.miss(span, f"SECURITY.md:{lineno}（權限碼，permissions.py 沒有）")
        elif re.fullmatch(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+", span):
            seen.add(span)
            (res.ok if idx.env(span) else res.miss)(
                span, f"SECURITY.md:{lineno}（錯誤碼、環境變數或常數）"
            )
    # 資料庫角色矩陣：表格第一欄的角色名
    roles_migration = ""
    for path, content in idx.files.items():
        if "database" in path.parts and "versions" in path.parts and "CREATE ROLE" in content:
            roles_migration += content
    for lineno, line in enumerate(text.splitlines(), 1):
        m = re.match(r"^\|\s*`([a-z_<>]+)`\s*\|", line)
        if m and m.group(1) in {"api", "worker", "runtime", "runtime_admin", "migrator"}:
            role = m.group(1)
            (res.ok if re.search(rf"\b{role}\b", roles_migration) else res.miss)(
                f"DB 角色 {role}", f"SECURITY.md:{lineno}"
            )
    return res


def undocumented_error_codes(idx: CodeIndex) -> list[str]:
    """`class ErrorCode` 裡宣告、但 API_SPEC.md 完全沒提到的錯誤碼（只提示，不算失敗）。"""
    spec = (DOCS / "API_SPEC.md").read_text(encoding="utf-8")
    found: set[str] = set()
    for path, content in idx.files.items():
        if path.suffix != ".py" or "tests" in path.parts:
            continue
        for block in re.findall(r"^class ErrorCode\b[^\n]*:\n((?:[ \t]+.*\n|\n)+)", content, re.M):
            found.update(re.findall(r"^\s+[A-Z_]+\s*=\s*\"([A-Z][A-Z0-9_]+)\"", block, re.M))
    return sorted(code for code in found if code not in spec)


def check_api_spec_names(idx: CodeIndex) -> Result:
    res = Result("API_SPEC 錯誤碼與事件名稱")
    text = (DOCS / "API_SPEC.md").read_text(encoding="utf-8")
    event_domains = {
        "task",
        "document",
        "approval",
        "application",
        "deployment",
        "service",
        "build",
        "notification",
        "incident",
        "release",
        "qa",
        "rollback",
    }
    seen: set[str] = set()
    for lineno, _line, span in spans_with_line(text):
        if span in seen:
            continue
        if re.fullmatch(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+", span):
            seen.add(span)
            (res.ok if idx.env(span) else res.miss)(span, f"API_SPEC.md:{lineno}")
        elif (
            re.fullmatch(r"[a-z][a-z_]*(?:\.[a-z_]+)+", span)
            and span.split(".")[0] in event_domains
        ):
            seen.add(span)
            (res.ok if idx.contains(span) else res.miss)(span, f"API_SPEC.md:{lineno}")
    return res


def check_agents(agents: list[dict[str, Any]]) -> Result:
    res = Result("AGENTS_CATALOG 清單表（代碼、名稱、implemented、模型、預算、逾時、重試）")
    text = (DOCS / "AGENTS_CATALOG.md").read_text(encoding="utf-8")
    by_code = {a["code"]: a for a in agents}
    seen: set[str] = set()
    for lineno, line in enumerate(text.splitlines(), 1):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 9 or not re.fullmatch(r"A\d\d", cells[0]):
            continue
        code = cells[0]
        seen.add(code)
        agent = by_code.get(code)
        if agent is None:
            res.miss(code, f"AGENTS_CATALOG.md:{lineno}（agents_catalog.py 沒有）")
            continue
        problems = []
        if cells[1] != agent["name"]:
            problems.append(f"名稱 {cells[1]!r}≠{agent['name']!r}")
        if cells[3].lstrip("*").startswith("是") != agent["implemented"]:
            problems.append(f"implemented 文件寫 {cells[3]!r}，程式碼 {agent['implemented']}")
        if cells[4].strip("`") != agent["model"]:
            problems.append(f"模型 {cells[4]}≠{agent['model']}")
        for label, cell, key in (
            ("預算", cells[5], "budget"),
            ("逾時", cells[6], "timeout"),
            ("重試", cells[7], "retries"),
        ):
            if cell.replace(",", "") != str(agent[key]):
                problems.append(f"{label} {cell}≠{agent[key]}")
        if problems:
            res.miss(code, f"AGENTS_CATALOG.md:{lineno}：" + "；".join(problems))
        else:
            res.ok(code, f"AGENTS_CATALOG.md:{lineno}")
    for code in sorted(set(by_code) - seen):
        res.miss(code, "agents_catalog.py 有、AGENTS_CATALOG.md 清單表沒有")
    return res


def check_env(idx: CodeIndex) -> Result:
    res = Result("DEVELOPMENT 環境變數")
    text = (DOCS / "DEVELOPMENT.md").read_text(encoding="utf-8")
    names: dict[str, int] = {}
    for lineno, line in enumerate(text.splitlines(), 1):
        for m in re.finditer(r"(?:^|[\s;(])(?:export\s+)?([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)=", line):
            names.setdefault(m.group(1), lineno)
        for m in SPAN.finditer(line):
            span = m.group(1).strip()
            if re.fullmatch(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+(?:=.*)?", span):
                names.setdefault(span.split("=", 1)[0], lineno)
    for name, lineno in sorted(names.items()):
        # 環境變數常以 pydantic 欄位（小寫）宣告
        found = idx.env(name)
        (res.ok if found else res.miss)(name, f"DEVELOPMENT.md:{lineno}")
    return res



# ---------------------------------------------------------------- Phase 5（P5-h #79）

# 每一項都要同時在程式碼與指定的文件裡找得到。清單是 Phase 5 五張子票（#74、#139、#77、#75、#78）
# 實際新增的對外介面；之後改名或移除時這裡會失敗，提醒同步改文件。
PHASE5_ROUTES: tuple[tuple[str, str], ...] = (
    ("GET", "/api/v1/builds/{build_id}/findings"),
    ("GET", "/api/v1/security/findings"),
    ("GET", "/api/v1/security/scans"),
    ("GET", "/api/v1/security/settings"),
    ("PUT", "/api/v1/security/settings"),
    ("GET", "/api/v1/security/exceptions"),
    ("POST", "/api/v1/security/exceptions"),
    ("DELETE", "/api/v1/security/exceptions/{exception_id}"),
    ("GET", "/api/v1/applications/{application_id}/releases/preview"),
    ("GET", "/api/v1/applications/{application_id}/releases"),
    ("POST", "/api/v1/applications/{application_id}/releases"),
    ("GET", "/api/v1/releases"),
    ("GET", "/api/v1/releases/{release_id}"),
    ("POST", "/api/v1/releases/{release_id}/approve"),
    ("POST", "/api/v1/releases/{release_id}/reject"),
    ("POST", "/api/v1/releases/{release_id}/cancel"),
    ("GET", "/api/v1/applications/{application_id}/environments/production/rollback-preview"),
    ("POST", "/api/v1/applications/{application_id}/environments/production/rollback"),
    ("POST", "/api/v1/applications/{application_id}/environments/test/rollback"),
    ("POST", "/api/v1/applications/{application_id}/qa/runs"),
    ("GET", "/api/v1/applications/{application_id}/qa/runs"),
    ("GET", "/api/v1/qa/runs"),
    ("GET", "/api/v1/qa/runs/{run_id}"),
    ("POST", "/api/v1/qa/runs/{run_id}/cancel"),
    ("GET", "/api/v1/qa/runs/{run_id}/logs"),
    ("GET", "/api/v1/applications/{application_id}/test-cases"),
    ("GET", "/api/v1/deployments"),
    ("GET", "/api/v1/deployments/{deployment_id}"),
    ("GET", "/api/v1/notifications"),
    ("POST", "/api/v1/notifications/read-all"),
    ("POST", "/api/v1/notifications/{notification_id}/read"),
    ("GET", "/api/v1/apps/{app_code}/prod/svc/{service}/{path}"),
    ("GET", "/api/v1/apps/{app_code}/test/svc/{service}/{path}"),
)
PHASE5_RUNTIME_ROUTES: tuple[tuple[str, str], ...] = (
    ("GET", "/runtime/prod/apps/{code}/manifest"),
    ("GET", "/runtime/test/apps/{code}/manifest"),
    ("POST", "/runtime/prod/apps/{code}/entities/{entity}/records"),
    ("GET", "/runtime/internal/apps/{code}/health"),
    ("POST", "/runtime/internal/qa/{code}/prepare"),
    ("POST", "/runtime/internal/qa/{code}/execute"),
    ("POST", "/runtime/internal/qa/{code}/teardown"),
)
PHASE5_TABLES: tuple[str, ...] = (
    "security_findings",
    "security_exceptions",
    "security_settings",
    "release_requests",
    "release_approvals",
    "qa_runs",
    "test_cases",
    "test_results",
)
# 既有資料表在 Phase 5 新增的欄位（表, 欄位）：migration 與 ERD 都要有
PHASE5_COLUMNS: tuple[tuple[str, str], ...] = (
    ("app_versions", "scan_status"),
    ("app_versions", "qa_status"),
    ("app_versions", "change_class"),
    ("applications", "published"),
    ("applications", "published_at"),
    ("deployments", "environment"),
    ("deployments", "triggered_by"),
    ("deployments", "rollback_reason"),
    ("deployments", "backup_path"),
    ("deployments", "release_request_id"),
    ("app_secrets", "environment"),
)
PHASE5_PERMISSIONS: tuple[str, ...] = ("security.manage", "releases.approve.admin")
PHASE5_ERROR_CODES: tuple[str, ...] = (
    "SECURITY_GATE_BLOCKED",
    "SECURITY_DB_STALE",
    "AGENT_PLATFORM_LOGIC",
    "RELEASE_GATE_FAILED",
    "RELEASE_SCHEMA_BLOCKED",
    "RELEASE_BASE_CHANGED",
    "RELEASE_IN_PROGRESS",
    "RELEASE_INVALID_TRANSITION",
    "SERVICE_MIGRATION_UNSUPPORTED",
    "PUBLISH_ENDPOINT_REMOVED",
    "QA_RUN_IN_PROGRESS",
    "QA_FAILED",
    "QA_ENVIRONMENT_UNAVAILABLE",
)
PHASE5_SSE_EVENTS: tuple[str, ...] = (
    "qa.started",
    "qa.case.completed",
    "qa.completed",
    "release.deploying",
    "release.deployed",
    "release.failed",
    "release.rolled_back",
    "rollback.started",
    "rollback.completed",
    "deploy.rolled_back",
)
# 平台事件（event_outbox，給 n8n 訂閱）
PHASE5_PLATFORM_EVENTS: tuple[str, ...] = (
    "release.requested",
    "release.approved",
    "release.rejected",
    "release.deployed",
    "release.failed",
    "deployment.rolled_back",
)
PHASE5_AUDIT_ACTIONS: tuple[str, ...] = (
    "security.settings.updated",
    "security.exception.created",
    "security.exception.revoked",
    "release.owner_auto_approved",
    "application.production_deployed",
    "application.production_rolled_back",
    "application.production_rollback_requested",
)
# 文件裡一定要有的段落標題或詞（檔案, 片段）
PHASE5_DOC_ANCHORS: tuple[tuple[str, str], ...] = (
    ("docs/OPERATIONS.md", "## 應用的發布與回復"),
    ("docs/OPERATIONS.md", "### 應用正式環境的備份與還原"),
    ("docs/OPERATIONS.md", "#### 人工還原步驟"),
    ("docs/OPERATIONS.md", "## 弱點資料庫（Trivy DB）"),
    ("docs/OPERATIONS.md", "## Nginx 反向代理（正式環境）"),
    ("docs/ARCHITECTURE.md", "## 應用正式環境（P5-e1"),
    ("docs/ARCHITECTURE.md", "## 發布申請與核准（P5-e2"),
    ("docs/ARCHITECTURE.md", "## QA 執行環境（P5-b1"),
    ("docs/RELEASE_PROCESS.md", "## 變更類型與核准矩陣"),
    ("docs/CODE_SERVICES.md", "SECURITY_GATE_BLOCKED"),
    ("docs/APPLICATION_DSL.md", "ref.reserved_page"),
    ("docs/adr/0020-production-schema-changes-backup-and-rollback.md", "永不 DROP"),
    ("README.md", "phase5-smoke.py"),
    ("README.md", "nginx"),
    ("README.md", "PHASE_5_REPORT.md"),
)
PHASE5_GLOSSARY_TERMS: tuple[str, ...] = (
    "發布申請",
    "變更類型",
    "正式環境",
    "QA 執行",
    "QA 環境",
    "合成身分",
    "應用備份",
    "兩段核准",
    "資安掃描閘門",
)


def _norm_param(path: str) -> str:
    return re.sub(r"\{[^}]*\}", "{}", path)


def check_phase5(idx: CodeIndex, routes: dict[str, Any]) -> Result:
    res = Result("Phase 5（P5-c、P5-e1、P5-e2、P5-b1、P5-f）程式碼與文件對照")
    api_spec = (DOCS / "API_SPEC.md").read_text(encoding="utf-8")
    api_spec_n = _norm_param(api_spec)
    erd = (DOCS / "ERD.md").read_text(encoding="utf-8")
    security = (DOCS / "SECURITY.md").read_text(encoding="utf-8")
    docs_all = "\n".join(p.read_text(encoding="utf-8") for p in sorted(DOCS.glob("*.md")))
    catalog = (DOCS / "AGENTS_CATALOG.md").read_text(encoding="utf-8")

    api_routes = {(m, p) for m, p in routes["api"]}
    runtime_routes = {(m, p) for m, p in routes["runtime"]}
    for method, path in PHASE5_ROUTES + PHASE5_RUNTIME_ROUTES:
        label = f"{method} {path}"
        known = api_routes if path.startswith("/api/") else runtime_routes
        if (method, path) not in known:
            res.miss(label, "程式碼沒有這條路由（清單過期？）")
            continue
        short = path.removeprefix("/api/v1")
        if "/svc/" in path:
            documented = "/prod/svc/" in api_spec and "/test/svc/" in api_spec
        else:
            # runtime 的 prod／test 前綴與舊別名 `/runtime/apps/...` 共用同一組路由表（API_SPEC 只列一次）
            alias = re.sub(r"^/runtime/(prod|test)/", "/runtime/", path)
            documented = any(_norm_param(c) in api_spec_n for c in (short, path, alias))
        (res.ok if documented else res.miss)(label, "API_SPEC.md")

    migration_blob = "\n".join(
        c for p, c in idx.files.items() if "database" in p.parts and "versions" in p.parts
    )
    for table in PHASE5_TABLES:
        in_code = f'"{table}"' in migration_blob
        in_doc = re.search(rf"^##\s+`?{table}`?\b", erd, re.M) is not None
        (res.ok if in_code and in_doc else res.miss)(
            f"資料表 {table}", f"migration：{in_code}；ERD 章節：{in_doc}"
        )
    for table, column in PHASE5_COLUMNS:
        in_code = re.search(rf"[\"']{column}[\"']", migration_blob) is not None
        in_doc = f"`{column}`" in erd
        (res.ok if in_code and in_doc else res.miss)(
            f"欄位 {table}.{column}", f"migration：{in_code}；ERD：{in_doc}"
        )
    perms_src = idx.read("apps/api/app/core/permissions.py")
    for perm in PHASE5_PERMISSIONS:
        ok = f'"{perm}"' in perms_src and f"`{perm}`" in security
        (res.ok if ok else res.miss)(f"權限碼 {perm}", "permissions.py＋SECURITY.md")
    for code in PHASE5_ERROR_CODES:
        ok = idx.contains(f'"{code}"') and f"`{code}`" in api_spec
        (res.ok if ok else res.miss)(f"錯誤碼 {code}", "原始碼＋API_SPEC.md")
    for event in PHASE5_SSE_EVENTS:
        ok = idx.contains(f'"{event}"') and event in api_spec
        (res.ok if ok else res.miss)(f"SSE 事件 {event}", "原始碼＋API_SPEC.md")
    for event in PHASE5_PLATFORM_EVENTS:
        ok = idx.contains(f'"{event}"') and event in api_spec
        (res.ok if ok else res.miss)(f"平台事件 {event}", "原始碼＋API_SPEC.md")
    for action in PHASE5_AUDIT_ACTIONS:
        ok = idx.contains(f'"{action}"') and action in docs_all
        (res.ok if ok else res.miss)(f"稽核 action {action}", "原始碼＋docs/")
    by_code = {a["code"]: a for a in routes["agents"]}
    for code in ("A09", "A10", "A11"):
        agent = by_code.get(code, {})
        row = next((ln for ln in catalog.splitlines() if ln.startswith(f"| {code} ")), "")
        ok = bool(agent.get("implemented")) and bool(agent.get("platform_logic")) and "平台邏輯" in row
        (res.ok if ok else res.miss)(
            f"{code} implemented＋platform_logic", "agents_catalog.py＋AGENTS_CATALOG.md"
        )
    for rel, needle in PHASE5_DOC_ANCHORS:
        path = ROOT / rel
        ok = path.exists() and needle in path.read_text(encoding="utf-8")
        (res.ok if ok else res.miss)(f"{rel} 含「{needle}」", rel)
    glossary = (ROOT / "GLOSSARY.md").read_text(encoding="utf-8")
    for term in PHASE5_GLOSSARY_TERMS:
        ok = re.search(rf"^##+\s+{re.escape(term)}\s*$", glossary, re.M) is not None
        (res.ok if ok else res.miss)(f"GLOSSARY 詞條 {term}", "GLOSSARY.md")
    return res


def check_counts(idx: CodeIndex, routes: dict[str, Any]) -> Result:
    """文件裡寫死的數字：資料表總數、migration 最新編號、任務樹階段數。"""
    res = Result("文件裡的數字（資料表總數、migration 最新編號、任務樹階段數）")
    model_blob = "\n".join(
        c
        for p, c in idx.files.items()
        if "tests" not in p.parts and str(p.relative_to(ROOT)).startswith("apps/api/app/models")
    )
    n = len(set(re.findall(r"__tablename__\s*=\s*[\"']([a-z0-9_]+)[\"']", model_blob)))
    erd = (DOCS / "ERD.md").read_text(encoding="utf-8")
    arch = (DOCS / "ARCHITECTURE.md").read_text(encoding="utf-8")
    dev = (DOCS / "DEVELOPMENT.md").read_text(encoding="utf-8")
    api_spec = (DOCS / "API_SPEC.md").read_text(encoding="utf-8")
    for name, text, pattern in (
        ("ERD.md", erd, r"共 \*\*(\d+) 張資料表\*\*"),
        ("ARCHITECTURE.md", arch, r"共 (\d+) 張資料表"),
    ):
        m = re.search(pattern, text)
        doc_n = int(m.group(1)) if m else None
        (res.ok if doc_n == n else res.miss)(f"{name} 的資料表總數", f"文件 {doc_n}，ORM {n}")
    versions = sorted(
        p.name[:4]
        for p in (ROOT / "database/migrations/versions").glob("[0-9][0-9][0-9][0-9]_*.py")
    )
    head = versions[-1]
    for name, text, pattern in (
        ("ERD.md", erd, r"`0009`～`(\d{4})`"),
        ("ARCHITECTURE.md", arch, r"`0009`～`(\d{4})`"),
        ("DEVELOPMENT.md", dev, r"目前最新是 `(\d{4})`"),
    ):
        m = re.search(pattern, text)
        doc_head = m.group(1) if m else None
        (res.ok if doc_head == head else res.miss)(
            f"{name} 的 migration 最新編號", f"文件 {doc_head}，migration 檔 {head}"
        )
    stages = len(routes["stages"])
    for name, text in (("ARCHITECTURE.md", arch), ("API_SPEC.md", api_spec)):
        found = {int(x) for x in re.findall(r"(\d+) 個階段", text)}
        (res.ok if found <= {stages} else res.miss)(
            f"{name} 的任務樹階段數", f"文件 {sorted(found)}，STAGES {stages}"
        )
    return res


# ---------------------------------------------------------------- 輸出


def report(res: Result, verbose: bool) -> int:
    print(
        f"\n== {res.title}：對照 {len(res.checked)} 項，找不到 {len(res.missing)} 項（略過 {len(res.skipped)} 項）"
    )
    if verbose:
        for item, where in res.checked:
            print(f"  ok      {item}    [{where}]")
        for item, why in res.skipped:
            print(f"  skipped {item}    [{why}]")
    for item, where in res.missing:
        print(f"  MISSING {item}    [{where}]")
    return len(res.missing)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--verbose", action="store_true", help="列出每一項的對照結果")
    args = parser.parse_args()

    idx = CodeIndex()
    routes = load_routes()
    print(
        f"程式碼索引：{len(idx.files)} 個檔案；"
        f"路由：api {len(routes['api'])} 個、runtime {len(routes['runtime'])} 個（方法＋路徑）"
    )

    total_missing = 0
    endpoint_res, undocumented_routes = check_endpoints(routes)
    total_missing += report(endpoint_res, args.verbose)
    total_missing += report(check_api_spec_names(idx), args.verbose)
    table_res, undocumented_tables = check_tables(idx)
    total_missing += report(table_res, args.verbose)
    total_missing += report(check_security(idx), args.verbose)
    total_missing += report(check_agents(routes["agents"]), args.verbose)
    total_missing += report(check_env(idx), args.verbose)
    total_missing += report(check_phase5(idx, routes), args.verbose)
    total_missing += report(check_counts(idx, routes), args.verbose)

    print("\n== 反向提示（程式碼有、文件沒有；不算失敗）")
    print(f"  路由 {len(undocumented_routes)} 條")
    for r in undocumented_routes:
        print(f"    {r}")
    print(f"  資料表 {len(undocumented_tables)} 張：{', '.join(undocumented_tables) or '無'}")
    codes = undocumented_error_codes(idx)
    print(f"  `ErrorCode` 錯誤碼 {len(codes)} 個：{', '.join(codes) or '無'}")

    print(f"\n結果：找不到 {total_missing} 項")
    return 1 if total_missing else 0


if __name__ == "__main__":
    sys.exit(main())
