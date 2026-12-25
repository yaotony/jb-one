# jb-one-codegen（apps/generator/code）

程式碼服務模板（api＝FastAPI、page＝Next.js）、服務 manifest 與代理簽章協定（P4-b #49，ADR-0002）。完整說明在 [docs/CODE_SERVICES.md](../../../docs/CODE_SERVICES.md)。

```python
from jb_one_codegen import render_repo, validate_manifest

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
# files：{repo 根目錄相對路徑: 內容}，含 jb-one.manifest.json
```

| 模組 | 說明 |
|---|---|
| `render.py` | `render_service`、`render_repo`：合約 → 檔案集合（同樣輸入一定同樣輸出） |
| `contract.py` | 服務合約（Pydantic）與所有規則；違規丟 `CodegenError` |
| `manifest.py` | `jb-one.manifest.json` 的建置與驗證（JSON Schema＋語意檢查） |
| `signing.py` | 簽章協定 v1，只用標準函式庫；渲染 api 模板時原封不動複製進服務 |
| `keys.py` | 應用專屬衍生金鑰（只給平台用，不進模板） |
| `templates/` | 模板檔，一律 `.tmpl` 結尾，只做固定 `{{佔位字串}}` 取代 |

## 測試

- `make test`：快速測試（渲染、manifest、簽章、api 模板在程序內驗章），不需要網路。
- `make test-templates`：對渲染出的模板真的跑工具鏈（api：uv、ruff、mypy、pytest；page：pnpm、eslint、tsc、vitest）。第一次執行要連網安裝套件；沒設 `RUN_TEMPLATE_TOOLCHAIN=1` 時這些測試會 skip，設了但工具不存在則失敗。
