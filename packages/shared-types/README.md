# packages/shared-types

前後端共用型別（yaotony/jb-one#4）：API 統一回應格式（`ApiSuccess<T>`、`ApiError`、`ErrorCode`）與健康檢查回應（`DependencyCheck`、`LiveStatus`、`ReadyStatus`、`HealthStatus`）。

欄位必須與後端 Pydantic schema 一致，改任何一邊都要同步另一邊：

| TypeScript | 後端 |
|---|---|
| `ApiSuccess<T>`、`ApiError`、`ApiErrorBody`、`ErrorCode` | `apps/api/app/schemas/common.py` |
| `DependencyCheck`、`LiveStatus`、`ReadyStatus`、`HealthStatus` | `apps/api/app/schemas/health.py` |
| `LoginRequest`、`TokenData`、`ChangePasswordRequest`、`MeData`、`DepartmentSummary`、`RoleSummary`、`MessageData` | `apps/api/app/schemas/auth.py` |
| `Dsl.*`（`ApplicationDsl`、`Dsl.Entity`、`Dsl.Page`…，見 `src/application-dsl.ts`） | `packages/application-dsl/jb_one_dsl/schemas/dsl-1.0.schema.json`（Application DSL 的 JSON Schema，`docs/APPLICATION_DSL.md`） |

不經 build，直接以 TypeScript 原始碼匯出（`main` 指向 `src/index.ts`），由 `apps/web` 的 `transpilePackages` 編譯。

```bash
pnpm --filter @jb-one/shared-types typecheck
pnpm --filter @jb-one/shared-types test   # Application DSL 型別與 Schema 的對齊測試
```

Application DSL 的型別以 `Dsl` 命名空間匯出（名稱較泛用，避免和平台型別混淆），`ApplicationDsl` 另外直接匯出。改 Schema 時要同步 `src/application-dsl.ts` 與 `test/application-dsl.test.ts` 的鍵清單，否則 typecheck 或 test 會失敗。
