"""程式碼服務模板（api／page）、manifest 與代理簽章協定（P4-b，ADR-0002）。

    from jb_one_codegen import render_repo

    files = render_repo([("api", "report_api", {"endpoints": [...]})])
    # files 是 {repo 根目錄相對路徑: 檔案內容}，包含 jb-one.manifest.json

簽章驗證邏輯（`jb_one_codegen.signing`）只用標準函式庫；渲染 api 模板時會原封不動複製進服務。
"""

from jb_one_codegen.contract import (
    EndpointContract,
    PageRouteContract,
    ServiceContract,
    ServiceKind,
)
from jb_one_codegen.errors import CodegenError
from jb_one_codegen.keys import derive_app_signing_key
from jb_one_codegen.manifest import (
    MANIFEST_FILENAME,
    ManifestIssue,
    build_manifest,
    manifest_entry,
    manifest_json_schema,
    render_manifest,
    validate_manifest,
)
from jb_one_codegen.render import render_repo, render_service

__all__ = [
    "MANIFEST_FILENAME",
    "CodegenError",
    "EndpointContract",
    "ManifestIssue",
    "PageRouteContract",
    "ServiceContract",
    "ServiceKind",
    "build_manifest",
    "derive_app_signing_key",
    "manifest_entry",
    "manifest_json_schema",
    "render_manifest",
    "render_repo",
    "render_service",
    "validate_manifest",
]
