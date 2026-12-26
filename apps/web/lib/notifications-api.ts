import type {
  NotificationChannel,
  NotificationPreference,
  NotificationPreferencesData,
  NotificationPreferencesUpdate,
} from "@jb-one/shared-types";

import { authFetch, type ApiClientOptions, type ApiResult } from "./api-client";

/** 通知偏好 API（設定頁，#63）。任何登入者都能讀寫自己的偏好。 */

const URL_PATH = "/api/v1/me/notification-preferences";

export const getNotificationPreferences = (
  options?: ApiClientOptions,
): Promise<ApiResult<NotificationPreferencesData>> =>
  authFetch<NotificationPreferencesData>(URL_PATH, {}, options);

/** 整份取代：沒送的列會被刪除。 */
export const updateNotificationPreferences = (
  body: NotificationPreferencesUpdate,
  options?: ApiClientOptions,
): Promise<ApiResult<NotificationPreferencesData>> =>
  authFetch<NotificationPreferencesData>(
    URL_PATH,
    { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) },
    options,
  );

/**
 * 某個專案／事件／管道實際會不會通知（與後端同一套優先順序）：
 * (專案, 事件) > (專案, 全部事件) > (全部專案, 事件) > (全部專案, 全部事件) > 預設開。
 */
export function effectiveEnabled(
  preferences: NotificationPreference[],
  target: { projectId: string | null; eventType: string | null; channel: NotificationChannel },
): boolean {
  const find = (projectId: string | null, eventType: string | null) =>
    preferences.find(
      (row) => row.project_id === projectId && row.event_type === eventType && row.channel === target.channel,
    );
  const candidates: Array<[string | null, string | null]> = [];
  if (target.projectId !== null) {
    candidates.push([target.projectId, target.eventType], [target.projectId, null]);
  }
  candidates.push([null, target.eventType], [null, null]);
  for (const [projectId, eventType] of candidates) {
    const row = find(projectId, eventType);
    if (row) return row.enabled;
  }
  return true;
}
