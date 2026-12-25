"""應用專屬的簽章金鑰（只給平台用，不會複製進模板）。

部署時注入服務的是這裡衍生出的值（`JB_ONE_SIGNING_KEY`），不是平台主金鑰
`SERVICE_SIGNING_SECRET`；一個應用的服務即使被攻破，也偽造不了別的應用的身分。
"""

from __future__ import annotations

import hashlib
import hmac

_KEY_CONTEXT = b"jb-one/service-signing/v1/"


def derive_app_signing_key(platform_secret: str, app_code: str) -> str:
    """HMAC-SHA256(platform_secret, "jb-one/service-signing/v1/" + app_code) 的 hex。"""
    return hmac.new(
        platform_secret.encode(), _KEY_CONTEXT + app_code.encode(), hashlib.sha256
    ).hexdigest()
