"""API 金鑰的格式、雜湊與權限碼（純函式，api 與 runtime 共用）。

**金鑰格式**：`jbk_<環境>_<43 字元 base64url>`，環境是 `test` 或 `prod`；隨機部分 32 bytes
（`secrets.token_urlsafe(32)`）。資料庫只存 SHA-256 雜湊（`key_hash`，十六進位 64 字元）與前綴
（`key_prefix`＝前 17 字元，例如 `jbk_test_AbCd1234`，畫面辨識用）。金鑰本身有 256 bits 的熵，
所以用不加鹽的 SHA-256 查表即可（與 refresh token 相同做法），不需要 bcrypt 之類的慢雜湊。

**權限碼**：`<實體代碼>:<動作>`，動作是 DSL 的 `read`、`create`、`update`、`delete`。
- 可以核發的權限碼＝DSL `permissions` 裡**至少一個角色**有的（實體, 動作）組合
  （`available_permissions`）；
  DSL 沒有任何角色能做的事，金鑰也不能做。
- 金鑰沒有資料列範圍的概念（不是人）：有某個權限碼就是該實體這個動作的 `all` 範圍。
- `update`、`delete` 要搭配同一個實體的 `read`（runtime 先以讀取範圍找記錄，見 `records.service`）。
- 請求時以「金鑰的權限碼 ∩ 這個環境目前版本 DSL 可核發的權限碼」判斷；DSL 改版拿掉的組合立刻失效。
"""

from __future__ import annotations

import hashlib
import re
import secrets
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from jb_one_dsl import ApplicationDsl
from jb_one_runtime.contracts import Environment

KEY_PREFIX = "jbk_"
ENVIRONMENT_TAGS: dict[Environment, str] = {"test": "test", "production": "prod"}
KEY_DISPLAY_LENGTH = 17  # "jbk_test_" 或 "jbk_prod_"（9 字元）＋ 隨機部分前 8 字元
KEY_HASH_LENGTH = 64
ACTIONS: tuple[str, ...] = ("read", "create", "update", "delete")
ACTIONS_NEEDING_READ: frozenset[str] = frozenset({"update", "delete"})
_KEY_RE = re.compile(r"^jbk_(test|prod)_[A-Za-z0-9_-]{43}$")
_PERMISSION_RE = re.compile(r"^([a-z][a-z0-9_]{0,47}):(read|create|update|delete)$")


@dataclass(frozen=True)
class GeneratedKey:
    plaintext: str
    prefix: str
    hash: str


def hash_key(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def generate_key(environment: Environment) -> GeneratedKey:
    plaintext = f"{KEY_PREFIX}{ENVIRONMENT_TAGS[environment]}_{secrets.token_urlsafe(32)}"
    return GeneratedKey(plaintext, plaintext[:KEY_DISPLAY_LENGTH], hash_key(plaintext))


def looks_like_api_key(token: str) -> bool:
    """`Authorization: Bearer` 的值是不是 API 金鑰（而不是平台 access token）。"""
    return token.startswith(KEY_PREFIX)


def is_well_formed_key(token: str) -> bool:
    return _KEY_RE.fullmatch(token) is not None


def permission_code(entity: str, action: str) -> str:
    return f"{entity}:{action}"


def parse_permission(code: str) -> tuple[str, str] | None:
    match = _PERMISSION_RE.fullmatch(code)
    return None if match is None else (match.group(1), match.group(2))


def available_permissions(dsl: ApplicationDsl) -> list[str]:
    """DSL 允許核發的權限碼，依實體在 DSL 的順序、動作依 `ACTIONS` 的順序。"""
    granted = {(p.entity, action) for p in dsl.permissions for action in p.actions}
    return [
        permission_code(entity.code, action)
        for entity in dsl.entities
        for action in ACTIONS
        if (entity.code, action) in granted
    ]


def permission_errors(codes: Iterable[str], dsl: ApplicationDsl) -> list[tuple[int, str, str]]:
    """建立金鑰時的檢查：回傳（第幾個, 錯誤碼, 訊息）。

    錯誤碼：`invalid_format`（不是 `<實體>:<動作>`）、`duplicate`、`not_available`（這個環境的 DSL
    沒有任何角色能做）、`requires_read`（update／delete 沒有同實體的 read）。
    """
    codes = list(codes)
    available = set(available_permissions(dsl))
    selected = set(codes)
    seen: set[str] = set()
    errors: list[tuple[int, str, str]] = []
    for index, code in enumerate(codes):
        parsed = parse_permission(code)
        if parsed is None:
            errors.append((index, "invalid_format", "權限碼格式必須是「實體代碼:動作」"))
            continue
        if code in seen:
            errors.append((index, "duplicate", "權限碼重複"))
            continue
        seen.add(code)
        if code not in available:
            errors.append((index, "not_available", "這個環境的應用沒有這個實體或動作"))
            continue
        entity, action = parsed
        if action in ACTIONS_NEEDING_READ and permission_code(entity, "read") not in selected:
            errors.append((index, "requires_read", f"{action} 必須同時有 {entity}:read"))
    return errors


def key_action_scopes(
    dsl: ApplicationDsl, granted: Collection[str], entity_code: str
) -> dict[str, frozenset[str]]:
    """金鑰對某個實體的動作 → 範圍（一律 `all`）；DSL 已經不允許的組合不算。

    回傳格式與 `records.access.action_scopes` 相同，讓記錄服務不用分辨身分來源。
    """
    available = set(available_permissions(dsl))
    result: dict[str, frozenset[str]] = {}
    for action in ACTIONS:
        code = permission_code(entity_code, action)
        if code in granted and code in available:
            result[action] = frozenset({"all"})
    return result
