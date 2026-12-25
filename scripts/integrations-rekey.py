#!/usr/bin/env python3
"""integrations-rekey：把外部連線憑證從舊的加密金鑰換成目前的金鑰（P6-d，#61）。

用法（在 apps/api 的 uv 環境執行，操作步驟見 docs/SECURITY.md 與 docs/DEVELOPMENT.md）：

    cd apps/api && uv run python ../../scripts/integrations-rekey.py [--dry-run] [--batch-size 100]

讀取的環境變數（不讀 .env 檔、不印出任何金鑰）：
- `DATABASE_URL`：資料庫連線字串。
- `INTEGRATIONS_ENCRYPTION_KEY`：目前（新）金鑰，必填。
- `INTEGRATIONS_ENCRYPTION_KEY_PREVIOUS`：舊金鑰，逗號分隔可多把，只用來解密。

輸出 `total= rekeyed= skipped= failed=`；解不開的列另外印出 `failed_id=<uuid>`。
`--dry-run` 只計數、不寫入（`rekeyed` 代表「會被換掉的列數」）。可重複執行（冪等）。

結束碼：0 全部完成；1 有列解不開（金鑰不符或密文損毀，其餘列仍已處理）；2 設定錯誤。
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from app.core.config import ConfigurationError, load_database_settings, load_integrations_settings
from app.core.database import create_engine, create_session_factory
from app.services.integration_crypto import build_cipher, rekey_connections


def _parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="外部連線憑證換金鑰")
    parser.add_argument("--dry-run", action="store_true", help="只計數，不寫入")
    parser.add_argument("--batch-size", type=int, default=100, help="每批處理的列數（預設 100）")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    if args.batch_size < 1:
        print("integrations-rekey 無法執行：--batch-size 必須大於 0", file=sys.stderr)
        return 2
    try:
        database = load_database_settings()
        cipher = build_cipher(load_integrations_settings())
    except ConfigurationError as exc:
        print(f"integrations-rekey 無法執行：{exc}", file=sys.stderr)
        return 2
    if cipher is None:
        print(
            "integrations-rekey 無法執行：必須設定 INTEGRATIONS_ENCRYPTION_KEY（目前金鑰）",
            file=sys.stderr,
        )
        return 2

    async def run() -> int:
        engine = create_engine(database.database_url)
        try:
            report = await rekey_connections(
                create_session_factory(engine),
                cipher,
                batch_size=args.batch_size,
                dry_run=args.dry_run,
            )
        finally:
            await engine.dispose()
        prefix = "dry-run：" if args.dry_run else ""
        print(
            f"{prefix}total={report.total} rekeyed={report.rekeyed} "
            f"skipped={report.skipped} failed={len(report.failed_ids)}"
        )
        for failed_id in report.failed_ids:
            print(f"failed_id={failed_id}")
        if report.failed_ids:
            print(
                "有憑證解不開：請確認 INTEGRATIONS_ENCRYPTION_KEY_PREVIOUS 含有當初加密用的金鑰，"
                "或到「API 整合」重新輸入該連線的憑證。",
                file=sys.stderr,
            )
            return 1
        return 0

    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())
