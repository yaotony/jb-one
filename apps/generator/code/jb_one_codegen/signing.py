"""代理簽章協定 v1：平台簽章、服務驗章（只用標準函式庫）。

這個檔案是共用驗章邏輯的唯一原始碼：平台（apps/api 的程式碼服務代理）import 它來簽章；
渲染 api 模板時會把它「原封不動」複製成服務的 `service/signature.py`，所以服務不依賴任何
平台套件。請不要在複製出去的版本修改內容；page 模板的 `lib/signature.ts` 是同一個協定的
TypeScript 版，兩邊靠同一組固定測試向量（docs/CODE_SERVICES.md）保證算法一致。

協定：HMAC-SHA256，金鑰是應用專屬的衍生金鑰（`keys.derive_app_signing_key`）。簽章涵蓋
版本、時間戳、應用代碼、服務名、使用者 id、部門 id；不涵蓋 method、path 與 body（重放風險見
docs/SECURITY.md）。
"""

from __future__ import annotations

import hashlib
import hmac
import time
from collections.abc import Mapping
from dataclasses import dataclass

SIGNATURE_VERSION = "v1"

HEADER_USER_ID = "X-JB-One-User-Id"
HEADER_DEPARTMENT_ID = "X-JB-One-Department-Id"
HEADER_APP_CODE = "X-JB-One-App-Code"
HEADER_SERVICE = "X-JB-One-Service"
HEADER_TIMESTAMP = "X-JB-One-Timestamp"
HEADER_SIGNATURE = "X-JB-One-Signature"
HEADER_PREFIX = "x-jb-one-"

DEFAULT_MAX_AGE_SECONDS = 60

_REQUIRED_HEADERS = (
    HEADER_USER_ID,
    HEADER_DEPARTMENT_ID,
    HEADER_APP_CODE,
    HEADER_SERVICE,
    HEADER_TIMESTAMP,
    HEADER_SIGNATURE,
)


@dataclass(frozen=True)
class Identity:
    """驗章成功後，服務拿到的呼叫者身分。"""

    user_id: str
    department_id: str
    app_code: str
    service: str


class SignatureError(Exception):
    """驗章失敗；`code` 是 MISSING_SIGNATURE、INVALID_SIGNATURE 或 SIGNATURE_EXPIRED。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def canonical_string(
    *, timestamp: int, app_code: str, service: str, user_id: str, department_id: str
) -> str:
    """被簽章的字串；各欄位以換行分隔（欄位值不可含換行，驗章時會擋）。"""
    return "\n".join(
        (
            f"jb-one-svc-{SIGNATURE_VERSION}",
            str(timestamp),
            app_code,
            service,
            user_id,
            department_id,
        )
    )


def compute_signature(
    key: str, *, timestamp: int, app_code: str, service: str, user_id: str, department_id: str
) -> str:
    """回傳 `v1=<hex>`。"""
    message = canonical_string(
        timestamp=timestamp,
        app_code=app_code,
        service=service,
        user_id=user_id,
        department_id=department_id,
    )
    digest = hmac.new(key.encode(), message.encode(), hashlib.sha256).hexdigest()
    return f"{SIGNATURE_VERSION}={digest}"


def sign_headers(
    key: str,
    *,
    user_id: str,
    department_id: str,
    app_code: str,
    service: str,
    timestamp: int | None = None,
) -> dict[str, str]:
    """產生要帶給服務的六個 `X-JB-One-*` header。"""
    ts = int(time.time()) if timestamp is None else timestamp
    signature = compute_signature(
        key,
        timestamp=ts,
        app_code=app_code,
        service=service,
        user_id=user_id,
        department_id=department_id,
    )
    return {
        HEADER_USER_ID: user_id,
        HEADER_DEPARTMENT_ID: department_id,
        HEADER_APP_CODE: app_code,
        HEADER_SERVICE: service,
        HEADER_TIMESTAMP: str(ts),
        HEADER_SIGNATURE: signature,
    }


def verify_headers(
    headers: Mapping[str, str],
    key: str,
    *,
    app_code: str,
    service: str,
    max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
    now: float | None = None,
) -> Identity:
    """驗證請求 header 並回傳身分；任何不合格都丟 `SignatureError`。

    判斷順序（header 名稱不分大小寫）：
    1. 六個 header 缺任何一個或是空值：MISSING_SIGNATURE
    2. 任一個值含換行，或 timestamp 不是純數字：INVALID_SIGNATURE
    3. app_code 或 service 和服務自己的設定不符：INVALID_SIGNATURE
    4. 簽章不符（常數時間比對）：INVALID_SIGNATURE
    5. 簽章正確但時間差超過 max_age_seconds：SIGNATURE_EXPIRED
    """
    lowered = {name.lower(): value for name, value in headers.items()}
    values = {name: lowered.get(name.lower(), "") for name in _REQUIRED_HEADERS}
    if any(not value for value in values.values()):
        raise SignatureError("MISSING_SIGNATURE", "缺少服務簽章 header")
    if any("\r" in value or "\n" in value for value in values.values()):
        raise SignatureError("INVALID_SIGNATURE", "簽章 header 的值不可含換行")
    raw_ts = values[HEADER_TIMESTAMP]
    if not (raw_ts.isascii() and raw_ts.isdigit()) or len(raw_ts) > 12:
        raise SignatureError("INVALID_SIGNATURE", "時間戳格式不正確")
    if values[HEADER_APP_CODE] != app_code or values[HEADER_SERVICE] != service:
        raise SignatureError("INVALID_SIGNATURE", "簽章的應用或服務與這個服務不符")
    timestamp = int(raw_ts)
    expected = compute_signature(
        key,
        timestamp=timestamp,
        app_code=app_code,
        service=service,
        user_id=values[HEADER_USER_ID],
        department_id=values[HEADER_DEPARTMENT_ID],
    )
    if not hmac.compare_digest(expected.encode(), values[HEADER_SIGNATURE].encode()):
        raise SignatureError("INVALID_SIGNATURE", "簽章不正確")
    current = time.time() if now is None else now
    if abs(current - timestamp) > max_age_seconds:
        raise SignatureError("SIGNATURE_EXPIRED", "簽章已過期")
    return Identity(
        user_id=values[HEADER_USER_ID],
        department_id=values[HEADER_DEPARTMENT_ID],
        app_code=app_code,
        service=service,
    )
