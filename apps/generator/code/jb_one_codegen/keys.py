"""應用專屬的簽章金鑰（只給平台用，不會複製進模板）。

部署時注入服務的是這裡衍生出的值（`JB_ONE_SIGNING_KEY`），不是平台主金鑰
`SERVICE_SIGNING_SECRET`；一個應用的服務即使被攻破，也偽造不了別的應用的身分。

環境（P5-e1 #139）：測試環境的金鑰維持 P4-b 的衍生方式（既有的測試 container 不用重建）；
正式環境的 context 另外帶 `production/`，所以同一個應用的正式與測試金鑰不同——測試環境的服務
即使被攻破，也偽造不了正式環境的請求。
"""

from __future__ import annotations

import hashlib
import hmac

_KEY_CONTEXT = b"jb-one/service-signing/v1/"
_PRODUCTION_CONTEXT = b"jb-one/service-signing/v1/production/"


def derive_app_signing_key(platform_secret: str, app_code: str, environment: str = "test") -> str:
    """HMAC-SHA256(platform_secret, context + app_code) 的 hex。

    context：測試環境 `jb-one/service-signing/v1/`、
    正式環境 `jb-one/service-signing/v1/production/`。
    """
    context = _PRODUCTION_CONTEXT if environment == "production" else _KEY_CONTEXT
    return hmac.new(
        platform_secret.encode(), context + app_code.encode(), hashlib.sha256
    ).hexdigest()
