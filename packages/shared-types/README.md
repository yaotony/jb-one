# packages/shared-types

前後端共用型別（yaotony/jb-one#4）：API 統一回應格式（`ApiSuccess<T>`、`ApiError`、`ErrorCode`）與健康檢查回應（`DependencyCheck`、`LiveStatus`、`ReadyStatus`、`HealthStatus`）。

欄位必須與後端 Pydantic schema 一致，改任何一邊都要同步另一邊：

| TypeScript | 後端 |
|---|---|
| `ApiSuccess<T>`、`ApiError`、`ApiErrorBody`、`ErrorCode` | `apps/api/app/schemas/common.py` |
| `DependencyCheck`、`LiveStatus`、`ReadyStatus`、`HealthStatus` | `apps/api/app/schemas/health.py` |
| `LoginRequest`、`TokenData`、`ChangePasswordRequest`、`MeData`、`DepartmentSummary`、`RoleSummary`、`MessageData` | `apps/api/app/schemas/auth.py` |

不經 build，直接以 TypeScript 原始碼匯出（`main` 指向 `src/index.ts`），由 `apps/web` 的 `transpilePackages` 編譯。

```bash
pnpm --filter @jb-one/shared-types typecheck
```
