import type { Dsl, RuntimeEntity, RuntimeManifest, RuntimeRecord } from "@jb-one/shared-types";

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

export function pageHref(code: string, pageCode?: string, recordId?: string): string {
  const base = `/apps/${encodeURIComponent(code)}`;
  if (!pageCode) return base;
  return recordId
    ? `${base}/${encodeURIComponent(pageCode)}/${encodeURIComponent(recordId)}`
    : `${base}/${encodeURIComponent(pageCode)}`;
}

/** 列表點列：該實體的 detail 頁；沒有就不可點（undefined）。 */
export function rowHref(manifest: RuntimeManifest, code: string, entity: string, recordId: string): string | undefined {
  const page = findEntityPage(manifest, entity, "detail");
  return page ? pageHref(code, page.code, recordId) : undefined;
}

/** 「新增」：實體 actions 含 create 且有 form 頁。 */
export function createHref(manifest: RuntimeManifest, code: string, entity: RuntimeEntity): string | undefined {
  if (!entity.actions.includes("create")) return undefined;
  const page = findEntityPage(manifest, entity.code, "form");
  return page ? pageHref(code, page.code) : undefined;
}

/** 「編輯」：record.actions 含 update 且有 form 頁（D7）。 */
export function editHref(
  manifest: RuntimeManifest,
  code: string,
  entity: string,
  record: Pick<RuntimeRecord, "id" | "actions">,
): string | undefined {
  if (!record.actions.includes("update")) return undefined;
  const page = findEntityPage(manifest, entity, "form");
  return page ? pageHref(code, page.code, record.id) : undefined;
}

/** 「刪除」：record.actions 含 delete。 */
export function canDeleteRecord(record: Pick<RuntimeRecord, "actions">): boolean {
  return record.actions.includes("delete");
}

/** 新增或編輯成功：回 detail 頁；沒有 detail 頁就回列表。 */
export function afterSaveHref(manifest: RuntimeManifest, code: string, entity: string, recordId: string): string {
  return rowHref(manifest, code, entity, recordId) ?? afterDeleteHref(manifest, code, entity);
}

/** 刪除成功：該實體第一個 list 頁；沒有就回應用首頁。 */
export function afterDeleteHref(manifest: RuntimeManifest, code: string, entity: string): string {
  return pageHref(code, findEntityPage(manifest, entity, "list")?.code);
}

/**
 * 把網址的第一段解析成頁面代碼：先當頁面代碼；不是頁面時，若帶了記錄 id 就當成實體代碼
 * （「我的待簽」只知道實體與記錄 id），改用該實體的明細頁。
 */
export function resolvePageCode(manifest: RuntimeManifest, segment: string | undefined, recordId: string | undefined): string | undefined {
  if (!segment || !recordId) return segment;
  if (manifest.pages.some((page) => page.code === segment)) return segment;
  return findEntityPage(manifest, segment, "detail")?.code ?? segment;
}

/** 「我的待簽」點進記錄：`/apps/{app}/{entity}/{id}`，由 runtime 外殼找到明細頁。 */
export function inboxRecordHref(appCode: string, entityCode: string, recordId: string): string {
  return pageHref(appCode, entityCode, recordId);
}
