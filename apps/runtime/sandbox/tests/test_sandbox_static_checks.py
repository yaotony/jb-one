"""秘密掃描與 Dockerfile 非 root 檢查（#51 acceptance：命中 API key／連線字串、不誤殺一般字串、
Dockerfile 缺 USER 判 failed）。

測試裡的假秘密一律在執行時拼出來，repo 原始碼不出現完整的秘密樣式（CI 的 gitleaks 會掃整個歷史）。
"""

from __future__ import annotations

import pytest
from jb_one_codegen import render_repo

from jb_one_sandbox import (
    dockerfile_user_check,
    redact_secrets,
    scan_text,
    secret_scan_check,
    static_checks,
)

# 執行時才拼出來的假秘密
AWS_KEY = "AKIA" + "Q7XK2M9PLR4TB6WZ"
GITHUB_TOKEN = "ghp" + "_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
ANTHROPIC_KEY = "sk-" + "ant-" + "api03-Zx9Yw8Vu7Ts6Rq5Po4Nm3Lk2"
SLACK_TOKEN = "xox" + "b-1234567890-abcdefghij"
GOOGLE_KEY = "AIza" + "SyD3x7Q9rT2vB8nM4kL6jH1gF5dS0aP3oI2"
PRIVATE_KEY = "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----"
DB_PASSWORD = "Pr0d" + "Passw0rd9"


def rules(text: str, path: str = "service/settings.py") -> set[str]:
    return {finding.rule for finding in scan_text(path, text)}


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        (f'AWS_KEY = "{AWS_KEY}"', "aws_access_key"),
        (f"token = '{GITHUB_TOKEN}'", "github_token"),
        (f'client = Anthropic(api_key="{ANTHROPIC_KEY}")', "anthropic_or_openai_key"),
        (f"SLACK = {SLACK_TOKEN!r}", "slack_token"),
        (f'const key = "{GOOGLE_KEY}";', "google_api_key"),
        (PRIVATE_KEY, "private_key"),
        (
            f'DATABASE_URL = "postgresql+psycopg://app:{DB_PASSWORD}@db.internal:5432/app"',
            "connection_string_password",
        ),
        (
            f"mongodb+srv://admin:{DB_PASSWORD}@cluster0.example.net/app",
            "connection_string_password",
        ),
        (f"redis://:{DB_PASSWORD}@cache:6379/0", "connection_string_password"),
        (f'password = "{DB_PASSWORD}"', "hardcoded_credential"),
        (f'API_KEY: str = "{DB_PASSWORD}x"', "hardcoded_credential"),
        (f'{{"client_secret": "{DB_PASSWORD}"}}', "hardcoded_credential"),
        (f"DB_PASSWORD={DB_PASSWORD}", "hardcoded_credential"),
    ],
)
def test_secret_scan_hits(text: str, rule: str) -> None:
    assert rule in rules(text)


@pytest.mark.parametrize(
    "text",
    [
        'password = os.environ["APP_DB_PASSWORD"]',
        "const token = process.env.API_TOKEN ?? '';",
        "password: SecretStr = Field(description='資料庫密碼')",
        'label = "請輸入密碼"',
        'PASSWORD_FIELD = "password"',
        'token_type = "bearer"',
        'api_key = "your-api-key-here"',
        'password = "changeme"',
        'secret = "${APP_SECRET}"',
        'url = "postgresql://app:${DB_PASSWORD}@db:5432/app"',
        'url = "postgresql://user:<password>@localhost/app"',
        'url = "postgresql+psycopg://" + url.removeprefix(prefix)',
        "DATABASE_URL = postgresql://app@db:5432/app",
        'resp = httpx.get("https://example.com/api?task=1")',
        'skip = "sk-learn is a library"',
        'key_name = "settings.api_key"',
        'description = "AKIA prefix explained in docs"',
        "def get_password_hash(password: str) -> str: ...",
    ],
)
def test_secret_scan_does_not_flag_ordinary_strings(text: str) -> None:
    assert rules(text) == set()


def test_hardcoded_credential_rule_skips_test_files_but_token_rules_do_not() -> None:
    text = f'password = "{DB_PASSWORD}"\nkey = "{AWS_KEY}"\n'
    assert rules(text, "tests/test_login.py") == {"aws_access_key"}
    assert rules(text, "test/login.test.ts") == {"aws_access_key"}
    assert rules(text, "service/login.py") == {"aws_access_key", "hardcoded_credential"}


def test_secret_scan_check_reports_location_without_revealing_the_secret() -> None:
    result = secret_scan_check(
        {
            "service/settings.py": f'\n\nAWS = "{AWS_KEY}"\n',
            "service/main.py": "print('hello')\n",
        }
    )
    assert result.status == "failed"
    assert result.details == ("service/settings.py:3 aws_access_key（AKIA***）",)
    assert AWS_KEY not in result.summary + "".join(result.details)


def test_rendered_templates_pass_static_checks() -> None:
    """平台自己的 api／page 模板不能被誤判（不誤殺的最直接證據）。"""
    files = render_repo(
        [
            (
                "api",
                "report_api",
                {"endpoints": [{"method": "GET", "path": "/items", "summary": "列出項目"}]},
            ),
            (
                "page",
                "report_page",
                {"routes": [{"path": "/", "title": "報表"}], "api_service": "report_api"},
            ),
        ]
    )
    for service in ("report_api", "report_page"):
        prefix = f"{service}/"
        source = {p.removeprefix(prefix): c for p, c in files.items() if p.startswith(prefix)}
        results = static_checks(source)
        assert [r.name for r in results] == ["secret_scan", "dockerfile_user"]
        assert all(r.status == "passed" for r in results), [r.to_dict() for r in results]


# ---- Dockerfile ----


def check(dockerfile: str) -> tuple[str, str]:
    result = dockerfile_user_check({"Dockerfile": dockerfile})
    return result.status, result.summary


def test_dockerfile_without_user_fails() -> None:
    status, summary = check("FROM python:3.13-slim\nCOPY . /app\nCMD ['python', 'app.py']\n")
    assert status == "failed"
    assert "沒有 USER" in summary


def test_dockerfile_user_only_in_builder_stage_fails() -> None:
    status, _ = check(
        "FROM node:24 AS builder\nUSER node\nRUN echo build\nFROM node:24\nCMD node\n"
    )
    assert status == "failed"


@pytest.mark.parametrize("user", ["root", "0", "root:root", "0:0"])
def test_dockerfile_root_user_fails(user: str) -> None:
    assert check(f"FROM alpine:3\nUSER app\nUSER {user}\n")[0] == "failed"


def test_dockerfile_user_resolves_arg_defaults_and_rejects_unresolvable() -> None:
    assert check("FROM alpine:3\nARG APP_USER=app\nUSER ${APP_USER}\n")[0] == "passed"
    assert check("FROM alpine:3\nARG APP_USER=root\nUSER $APP_USER\n")[0] == "failed"
    assert check("FROM alpine:3\nUSER ${WHO}\n")[0] == "failed"


def test_dockerfile_non_root_last_stage_passes_with_continuations_and_comments() -> None:
    status, summary = check(
        "# syntax=docker/dockerfile:1\n"
        "FROM python:3.13 AS builder\nRUN pip install x\n"
        "FROM python:3.13 AS runtime\n"
        "RUN groupadd --system app \\\n    && useradd --system --gid app app\n"
        "# USER root  ← 註解不算\n"
        "USER app\nCMD ['uvicorn']\n"
    )
    assert (status, summary) == ("passed", "以非 root 使用者執行（USER app）")


def test_missing_dockerfile_fails() -> None:
    assert dockerfile_user_check({"main.py": ""}).status == "failed"


def test_redact_secrets_masks_tokens_and_connection_passwords() -> None:
    line = f"key={AWS_KEY} url=postgresql://app:{DB_PASSWORD}@db:5432/app"
    redacted = redact_secrets(line)
    assert AWS_KEY not in redacted and DB_PASSWORD not in redacted
    assert "postgresql://app:***@db:5432/app" in redacted


def test_secret_scan_is_linear_on_long_lines() -> None:
    """長英數字串（壓縮資料、hex）不會讓 regex 回溯卡住 sandbox-worker（ReDoS）。"""
    import time

    blob = "a1" * 100_000 + 'password = "' + "x" * 50 + '"\n' + "b" * 200_000
    started = time.monotonic()
    scan_text("service/data.py", blob)
    secret_scan_check({"service/data.py": blob})
    assert time.monotonic() - started < 1.0
    # 一般長度的行照樣命中
    assert rules(f'{"a" * 20}_password = "{DB_PASSWORD}"') == {"hardcoded_credential"}


@pytest.mark.parametrize("user", ["00", "0000:0", "000"])
def test_dockerfile_numeric_root_uid_fails(user: str) -> None:
    assert check(f"FROM alpine:3\nUSER {user}\n")[0] == "failed"
