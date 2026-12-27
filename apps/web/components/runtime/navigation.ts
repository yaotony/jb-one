import type { Dsl, RuntimeEntity, RuntimeEnv, RuntimeManifest, RuntimeRecord } from "@jb-one/shared-types";

/** 某實體第一個指定類型的頁面（manifest.pages 只含使用者看得到的）。 */
export function findEntityPage<T extends "list" | "form" | "detail">(
  manifest: RuntimeManifest,
  entity: string,
  type: T,
): Extract<Dsl.Page, { type: T }> | undefined {
  return manifest.pages.find(
    (page): page is Extract<Dsl.Page, { type: T }> =>
      page.type === type && (page as { entity?: string }).entity === entity,
  );
}

/** 應用首頁的網址：正式環境 `/apps/{code}`，測試環境 `/apps/{code}/test`。 */
export function appHref(code: string, env: RuntimeEnv): string {
  const base = `/apps/${encodeURIComponent(code)}`;
  return env === "test" ? `${base}/test` : base;
}

export function pageHref(code: string, env: RuntimeEnv, pageCode?: string, recordId?: string): string {
  const base = appHref(code, env);
  if (!pageCode) return base;
  return recordId
    ? `${base}/${encodeURIComponent(pageCode)}/${encodeURIComponent(recordId)}`
    : `${base}/${encodeURIComponent(pageCode)}`;
}

/** 列表點列：該實體的 detail 頁；沒有就不可點（undefined）。 */
export function rowHref(manifest: RuntimeManifest, code: string, env: RuntimeEnv, entity: string, recordId: string): string | undefined {
  const page = findEntityPage(manifest, entity, "detail");
  return page ? pageHref(code, env, page.code, recordId) : undefined;
}

/** 「新增」：實體 actions 含 create 且有 form 頁。 */
export function createHref(manifest: RuntimeManifest, code: string, env: RuntimeEnv, entity: RuntimeEntity): string | undefined {
  if (!entity.actions.includes("create")) return undefined;
  const page = findEntityPage(manifest, entity.code, "form");
  return page ? pageHref(code, env, page.code) : undefined;
}

/** 「編輯」：record.actions 含 update 且有 form 頁（D7）。 */
export function editHref(
  manifest: RuntimeManifest,
  code: string,
  env: RuntimeEnv,
  entity: string,
  record: Pick<RuntimeRecord, "id" | "actions">,
): string | undefined {
  if (!record.actions.includes("update")) return undefined;
  const page = findEntityPage(manifest, entity, "form");
  return page ? pageHref(code, env, page.code, record.id) : undefined;
}

/** 「刪除」：record.actions 含 delete。 */
export function canDeleteRecord(record: Pick<RuntimeRecord, "actions">): boolean {
  return record.actions.includes("delete");
}

/** 新增或編輯成功：回 detail 頁；沒有 detail 頁就回列表。 */
export function afterSaveHref(manifest: RuntimeManifest, code: string, env: RuntimeEnv, entity: string, recordId: string): string {
  return rowHref(manifest, code, env, entity, recordId) ?? afterDeleteHref(manifest, code, env, entity);
}

/** 刪除成功：該實體第一個 list 頁；沒有就回應用首頁。 */
export function afterDeleteHref(manifest: RuntimeManifest, code: string, env: RuntimeEnv, entity: string): string {
  return pageHref(code, env, findEntityPage(manifest, entity, "list")?.code);
}
