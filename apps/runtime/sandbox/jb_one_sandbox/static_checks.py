"""不需要容器的兩項共同檢查（規格 10.3）：秘密掃描、Dockerfile 以非 root 執行。

在 worker 程序內對「從 Gitea 取出的服務目錄」直接執行，Docker 實作與假實作都用同一份規則。

## 秘密掃描規則

命中就整次建置 failed；回報只帶「檔案:行號 規則名稱 前 4 碼***」，不印出秘密本身。

| 規則 | 樣式 |
|---|---|
| `private_key` | `-----BEGIN … PRIVATE KEY-----` |
| `aws_access_key` | `AKIA`／`ASIA` 開頭的 20 碼存取金鑰 |
| `github_token` | `ghp_`、`gho_`、`ghu_`、`ghs_`、`ghr_`、`github_pat_` |
| `anthropic_or_openai_key` | `sk-ant-…`、`sk-…`（20 碼以上英數） |
| `slack_token` | `xoxb-`、`xoxp-` 等 |
| `google_api_key` | `AIza` 開頭 39 碼 |
| `connection_string_password` | `postgres://`、`mysql://`、`mongodb://`、`redis://`、`amqp://`… |
| `hardcoded_credential` | `password`、`api_key`、`token` 等被指定為像隨機字串的字面值 |

不誤殺的做法：
- 佔位字串不算（`${VAR}`、`{{var}}`、`<password>`、`***`、`changeme`、`example`、`xxx`…）。
- 連線字串只在「帳號:密碼@」裡的密碼不是佔位字串時才算。
- 從環境變數讀（`os.environ[...]`、`process.env.X`）沒有字面值，本來就不會命中。
- `hardcoded_credential` 只看「英數混合、像隨機字串」的值，而且不掃測試目錄（測試常有假帳密）；
  明確格式的 token（上表其他規則）測試目錄照樣掃。
- 中文等非 ASCII 的值（例如畫面文字「請輸入密碼」）不算。
- `hardcoded_credential` 逐行比對、略過超過 4 KB 的行，名稱前綴最多 40 字元
  （避免 regex 回溯，ReDoS）。
"""

from __future__ import annotations

import re
import shlex
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from jb_one_sandbox.types import DOCKERFILE_USER, SECRET_SCAN, CheckResult

MAX_REPORTED_FINDINGS = 30
MAX_CREDENTIAL_LINE = 4096

_PLACEHOLDER_MARKERS = (
    "${",
    "{{",
    "<",
    "***",
    "changeme",
    "change-me",
    "change_me",
    "example",
    "your",
    "xxx",
    "placeholder",
    "dummy",
    "redacted",
    "replace",
    "todo",
    "...",
)

_TOKEN_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private_key",
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY"),
    ),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "github_token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})\b"),
    ),
    ("anthropic_or_openai_key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9][A-Za-z0-9_-]{19,}")),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
)

_CONNECTION_STRING = re.compile(
    r"\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|rediss?|amqps?|mssql|sqlserver)"
    r"(?:\+[a-z0-9]+)?://"
    r"(?P<user>[^\s:/@'\"`]*):(?P<password>[^\s@'\"`/]+)@",
    re.IGNORECASE,
)

_CREDENTIAL_NAMES = (
    r"password|passwd|pwd|secret|secret_key|api_?key|apikey|access_?token|auth_?token|"
    r"client_?secret|private_?key|token"
)
# name = "value"／name: "value"／"name": "value"（Python、TS、JSON、YAML、.env）
_CREDENTIAL_ASSIGNMENT = re.compile(
    rf"""(?ix)
    (?<![A-Za-z0-9_])(?P<name>[A-Za-z0-9_]{{0,40}}(?:{_CREDENTIAL_NAMES}))["']?
    \s*(?::\s*[A-Za-z_][A-Za-z0-9_\[\], |]*)?   # 型別標註（Python／TS）
    \s*(?:=|:|=>)\s*
    (?P<quote>["'`])(?P<value>[^"'`\n]{{8,200}})(?P=quote)
    """
)
_ENV_ASSIGNMENT = re.compile(
    rf"(?im)^\s*(?:export\s+)?(?P<name>[A-Z0-9_]{{0,40}}(?:{_CREDENTIAL_NAMES.upper()}))"
    r"\s*=\s*(?P<value>[^\s\"'#]{8,200})\s*$"
)

_TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|fixtures?)(/|$)|\.(test|spec)\.[cm]?[jt]sx?$")
_SKIP_SUFFIXES = (".lock", "-lock.yaml", "-lock.json", ".svg", ".min.js", ".map")


@dataclass(frozen=True)
class SecretFinding:
    path: str
    line: int
    rule: str
    preview: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line} {self.rule}（{self.preview}）"


def _redact(value: str) -> str:
    return f"{value[:4]}***" if len(value) > 4 else "***"


def _is_placeholder(value: str) -> bool:
    lowered = value.lower()
    if any(marker in lowered for marker in _PLACEHOLDER_MARKERS):
        return True
    return len(set(lowered)) <= 2  # "********"、"aaaaaaaa"


def _looks_random(value: str) -> bool:
    """像隨機產生的秘密：純 ASCII、沒有空白、至少混了兩類字元（大寫／小寫／數字／符號）。"""
    if not value.isascii() or " " in value or _is_placeholder(value):
        return False
    # 看起來是程式識別字或路徑（settings.api_key、os.environ、/run/secrets/x）不算
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", value) and (
        "." in value or value.isupper() or value.islower()
    ):
        return False
    if value.startswith(("/", "./", "http://", "https://")):
        return False
    classes = sum(
        (
            any(c.islower() for c in value),
            any(c.isupper() for c in value),
            any(c.isdigit() for c in value),
            any(not c.isalnum() for c in value),
        )
    )
    return classes >= 2


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def scan_text(path: str, text: str) -> list[SecretFinding]:
    """掃一個檔案；回傳所有命中（同一行同一規則只算一次）。"""
    findings: list[SecretFinding] = []
    seen: set[tuple[int, str]] = set()

    def add(index: int, rule: str, value: str) -> None:
        line = _line_of(text, index)
        if (line, rule) in seen:
            return
        seen.add((line, rule))
        findings.append(SecretFinding(path, line, rule, _redact(value)))

    for rule, pattern in _TOKEN_RULES:
        for match in pattern.finditer(text):
            if not _is_placeholder(match.group(0)):
                add(match.start(), rule, match.group(0))
    for match in _CONNECTION_STRING.finditer(text):
        password = match.group("password")
        if not _is_placeholder(password) and not password.startswith(("$", "%", "{")):
            add(match.start(), "connection_string_password", password)
    if not _TEST_PATH.search(path):
        # 逐行比對、略過超長的行（壓縮過的資料、長 hex），避免 regex 回溯耗時
        offset = 0
        for line in text.split("\n"):
            if len(line) <= MAX_CREDENTIAL_LINE:
                for pattern in (_CREDENTIAL_ASSIGNMENT, _ENV_ASSIGNMENT):
                    for match in pattern.finditer(line):
                        value = match.group("value")
                        if _looks_random(value):
                            add(offset + match.start(), "hardcoded_credential", value)
            offset += len(line) + 1
    return sorted(findings, key=lambda f: (f.path, f.line, f.rule))


def scan_files(files: Mapping[str, str]) -> list[SecretFinding]:
    findings: list[SecretFinding] = []
    for path in sorted(files):
        if path.endswith(_SKIP_SUFFIXES):
            continue
        findings.extend(scan_text(path, files[path]))
    return findings


def secret_scan_check(files: Mapping[str, str]) -> CheckResult:
    started = time.monotonic()
    findings = scan_files(files)
    elapsed = int((time.monotonic() - started) * 1000)
    if not findings:
        summary = f"掃描 {len(files)} 個檔案，沒有發現秘密"
        return CheckResult(SECRET_SCAN, "passed", summary, (), elapsed)
    details = tuple(str(f) for f in findings[:MAX_REPORTED_FINDINGS])
    more = len(findings) - len(details)
    if more > 0:
        details = (*details, f"…另外 {more} 處")
    return CheckResult(
        SECRET_SCAN,
        "failed",
        f"發現 {len(findings)} 處疑似硬編碼的秘密（密碼、Token、連線字串）；請改成由環境變數讀取",
        details,
        elapsed,
    )


# ---- Dockerfile ----


def _instructions(dockerfile: str) -> Iterable[tuple[str, str]]:
    """把 Dockerfile 拆成（指令, 參數），處理 `\\` 續行與註解。"""
    buffer = ""
    for raw in dockerfile.splitlines():
        line = raw.strip()
        if not buffer and (not line or line.startswith("#")):
            continue
        if line.startswith("#"):
            continue
        if line.endswith("\\"):
            buffer += line[:-1] + " "
            continue
        buffer += line
        keyword, _, rest = buffer.strip().partition(" ")
        buffer = ""
        if keyword:
            yield keyword.upper(), rest.strip()
    if buffer.strip():
        keyword, _, rest = buffer.strip().partition(" ")
        yield keyword.upper(), rest.strip()


_VARIABLE = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}?")


def _defaults(args: str) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        tokens = shlex.split(args)
    except ValueError:
        tokens = args.split()
    for token in tokens:
        name, sep, value = token.partition("=")
        if sep:
            values[name] = value
    return values


def _resolve(value: str, variables: Mapping[str, str]) -> str | None:
    unresolved = False

    def replace(match: re.Match[str]) -> str:
        nonlocal unresolved
        name, fallback = match.group(1), match.group(2)
        if name in variables:
            return variables[name]
        if fallback is not None:
            return fallback
        unresolved = True
        return ""

    resolved = _VARIABLE.sub(replace, value)
    return None if unresolved else resolved


def dockerfile_user_check(files: Mapping[str, str], path: str = "Dockerfile") -> CheckResult:
    """最後一個 stage 要有 `USER`，而且不是 root（`root`、`0`、`root:…`、`0:…`）。"""
    content = files.get(path)
    if content is None:
        return CheckResult(DOCKERFILE_USER, "failed", f"服務目錄沒有 {path}")
    variables: dict[str, str] = {}
    last_user: str | None = None
    stages = 0
    for keyword, args in _instructions(content):
        if keyword == "FROM":
            stages += 1
            last_user = None  # USER 不會跨 stage 繼承（新 stage 從 base image 的使用者開始）
        elif keyword in ("ARG", "ENV"):
            variables.update(_defaults(args))
        elif keyword == "USER":
            last_user = args.split()[0] if args.split() else ""
    if stages == 0:
        return CheckResult(DOCKERFILE_USER, "failed", f"{path} 沒有 FROM 指令")
    if last_user is None:
        return CheckResult(
            DOCKERFILE_USER,
            "failed",
            "Dockerfile 最後一個 stage 沒有 USER 指令，container 會以 root 執行",
            ("在最後一個 stage 建立非 root 使用者並加上 `USER app`（模板用 uid 10001）",),
        )
    resolved = _resolve(last_user, variables)
    if resolved is None:
        return CheckResult(
            DOCKERFILE_USER,
            "failed",
            f"無法確認 USER {last_user} 不是 root（變數沒有預設值）",
        )
    name = resolved.split(":")[0].strip()
    if name in ("", "root") or (name.isdigit() and int(name) == 0):
        return CheckResult(
            DOCKERFILE_USER, "failed", f"Dockerfile 最後一個 stage 以 root 執行（USER {last_user}）"
        )
    return CheckResult(DOCKERFILE_USER, "passed", f"以非 root 使用者執行（USER {resolved}）")


def static_checks(files: Mapping[str, str]) -> list[CheckResult]:
    """兩項共同檢查，依 `COMMON_CHECKS` 的順序。"""
    return [secret_scan_check(files), dockerfile_user_check(files)]


def redact_secrets(text: str) -> str:
    """把日誌裡符合秘密規則的片段換成「前 4 碼***」（建置日誌寫檔前使用）。"""
    for _, pattern in _TOKEN_RULES:
        text = pattern.sub(lambda m: _redact(m.group(0)), text)

    def connection(match: re.Match[str]) -> str:
        whole = match.group(0)
        password = match.group("password")
        return whole.replace(f":{password}@", ":***@")

    return _CONNECTION_STRING.sub(connection, text)
