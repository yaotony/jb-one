# packages/application-dsl（`jb-one-dsl`）

Application DSL 的 JSON Schema、Pydantic 模型、驗證與範例（見 `GLOSSARY.md`「Application DSL」、ADR-0001、ADR-0002）。完整語法見 [docs/APPLICATION_DSL.md](../../docs/APPLICATION_DSL.md)。

api 與 agent-engine 以 uv path dependency（editable）安裝，和 `integrations/llm` 相同。之後 runtime 也比照安裝。

| 模組 | 內容 |
|---|---|
| `schemas/dsl-1.0.schema.json` | JSON Schema（正本，Draft 2020-12） |
| `v1_0/models.py` | Pydantic 模型。類別名稱與 Schema 的 `$defs` 同名 |
| `v1_0/references.py` | 跨段落引用檢查（欄位、狀態、角色、服務、實體等是否存在，條件與欄位型別是否相容） |
| `validation.py` | `validate()`、`load_dsl()`、`json_schema()`、`validate_sections()`（只驗幾個段落的結構，生成流程用）。依 `dsl_version` 分派 |
| `schema_errors.py` | 把 JSON Schema 錯誤轉成帶 JSONPath 的中文訊息 |
| `issues.py` | `ValidationIssue`、`ValidationResult`、`DslValidationError` |
| `examples/it_request.json`、`examples.py` | MVP「IT 工作需求管理系統」範例（`mvp_example()`、`load_example()`） |

```bash
cd apps/api
uv run pytest ../../packages/application-dsl/tests
uv run ruff check ../../packages/application-dsl && uv run mypy ../../packages/application-dsl
```

改 Schema 時要同步修改 `v1_0/models.py`、`packages/shared-types/src/application-dsl.ts` 與文件。少改任何一邊，`tests/test_dsl_alignment.py` 或 shared-types 的對齊測試都會失敗。
