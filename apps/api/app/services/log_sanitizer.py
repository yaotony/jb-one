"""執行日誌輸出前的最後一道遮罩（#31）。

`agent_executions.log` 由 worker 寫入，設計上不含 prompt 原文與金鑰；API 輸出前仍再清一次
（縱深防禦），避免未來哪個步驟的訊息、錯誤字串不小心帶出下列內容：

- 金鑰類欄位（`api_key`、`authorization`、`token`…）：整個值換成 `[已遮蔽]`。
- 遮罩前的原文欄位（`raw`、`original`、`unmasked`、`prompt`、`messages`…）：整個值換成 `[已隱藏]`。
- 字串內容：Anthropic／OpenAI 風格金鑰、Bearer token、JWT、`api_key=...` 這類片段換成 `[已遮蔽]`，
  其餘再套 AI Gateway 同一套個資遮罩規則。

Token 用量欄位（`input_tokens`、`token_input`…）是數字統計，不是 token 值，不處理。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

REDACTED = "[已遮蔽]"
HIDDEN = "[已隱藏]"

_SECRET_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "x_api_key",
        "authorization",
        "password",
        "passwd",
        "secret",
        "client_secret",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "ticket",
        "cookie",
        "set_cookie",
        # 外部連線（#61）：憑證、webhook URL、連線字串
        "credentials",
        "credential",
        "encrypted_credentials",
        "smtp_password",
        "webhook_url",
        "connection_string",
        "dsn",
        "internal_signature",
        "x_jb_internal_signature",
    }
)
_ORIGINAL_KEYS = frozenset(
    {
        "raw",
        "raw_text",
        "raw_content",
        "raw_input",
        "original",
        "original_text",
        "original_content",
        "unmasked",
        "unmasked_text",
        "before_mask",
        "prompt",
        "system",
        "system_prompt",
        "messages",
        "request_body",
        "response_body",
    }
)
_URL_USERINFO = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^:/\s@]+:)[^@\s]+(@)")
_SECRET_PATTERNS = (
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{6,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=\-]{8,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]*"),
    re.compile(
        r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|password)"
        r"(\s*[=:]\s*)[\"']?[^\s\"',;]+[\"']?"
    ),
    # 外部連線（#61）：Teams／Power Automate webhook URL（網址本身就是憑證）
    re.compile(r"https://[^\s\"']+\.webhook\.office\.com/[^\s\"']+"),
    re.compile(r"https://[^\s\"']+\.logic\.azure\.com[^\s\"']*sig=[^\s\"']+"),
    # Power Automate「Post to a channel when a webhook request is received」的新網域（2025 起）
    re.compile(r"https://[^\s\"']+\.powerplatform\.com[^\s\"']*sig=[^\s\"']+"),
    # URL 內嵌的密碼：scheme://user:password@host → 只遮密碼（group 1＝前綴、group 2＝@）
    _URL_USERINFO,
)


def _normalize(key: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")


def scrub_secrets(text: str) -> str:
    """把字串裡的金鑰、token、webhook URL、URL 密碼等片段換成 `[已遮蔽]`。"""
    for pattern in _SECRET_PATTERNS:
        if pattern is _URL_USERINFO:
            text = pattern.sub(lambda m: f"{m.group(1)}{REDACTED}{m.group(2)}", text)
        elif pattern.groups:
            text = pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
        else:
            text = pattern.sub(REDACTED, text)
    return text


# 舊名稱保留（測試與其他模組可能還在用）
_scrub_secrets = scrub_secrets


def sanitize_value(value: Any, mask_text: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return mask_text(scrub_secrets(value))
    if isinstance(value, list):
        return [sanitize_value(item, mask_text) for item in value]
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            name = _normalize(str(key))
            if name in _SECRET_KEYS:
                cleaned[key] = REDACTED
            elif name in _ORIGINAL_KEYS:
                cleaned[key] = HIDDEN
            else:
                cleaned[key] = sanitize_value(item, mask_text)
        return cleaned
    return value


def sanitize_log(
    entries: list[dict[str, Any]], mask_text: Callable[[str], str]
) -> list[dict[str, Any]]:
    """清理一次執行的日誌清單（回傳新的 list，不改動資料庫物件）。"""
    cleaned: list[dict[str, Any]] = sanitize_value(entries, mask_text)
    return cleaned
