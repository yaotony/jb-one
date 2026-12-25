/** 選單項目的最小形狀；`permission` 是看到這個項目所需的權限碼，沒寫代表所有人都看得到。 */
export interface PermissionGatedItem {
  permission?: string;
}

/**
 * 依 `/auth/me` 的權限碼過濾側欄選單：只留下沒有要求權限、或權限碼清單包含所需權限的項目。
 * 選單只是方便導覽，真正的存取控制仍在後端。
 */
export function filterNavByPermissions<T extends PermissionGatedItem>(
  items: readonly T[],
  permissionCodes: readonly string[],
): T[] {
  const granted = new Set(permissionCodes);
  return items.filter((item) => item.permission === undefined || granted.has(item.permission));
}
