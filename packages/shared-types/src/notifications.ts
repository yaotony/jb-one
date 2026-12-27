/**
 * 通知偏好（P6-c，#63）。後端對應：apps/api/app/schemas/notifications.py。
 * 規則：沒有任何列＝全部開啟；越具體越優先
 * （專案＋事件 > 專案＋全部事件 > 全部專案＋事件 > 全部專案＋全部事件 > 預設開）。
 */

export type NotificationChannel = "email" | "teams";

export interface NotificationChannelOption {
  code: NotificationChannel;
  label: string;
}

export interface NotificationEventType {
  /** 事件代碼，例如 `agent_task.failed` */
  code: string;
  label: string;
}

export interface NotificationPreference {
  /** null＝全部專案 */
  project_id: string | null;
  /** null＝全部事件 */
  event_type: string | null;
  channel: NotificationChannel;
  enabled: boolean;
}

/** `GET`／`PUT /api/v1/me/notification-preferences` 的回應。 */
export interface NotificationPreferencesData {
  channels: NotificationChannelOption[];
  event_types: NotificationEventType[];
  preferences: NotificationPreference[];
}

/** `PUT` 的 request：整份取代這個使用者的所有偏好列。 */
export interface NotificationPreferencesUpdate {
  preferences: NotificationPreference[];
}

// ---- 站內通知（Phase 7 #48；`GET /api/v1/notifications`，`meta.unread` 是未讀總數） ----

export interface NotificationItem {
  id: string;
  category: string;
  severity: string;
  title: string;
  body: string | null;
  resource_type: string | null;
  resource_id: string | null;
  link: string | null;
  read_at: string | null;
  created_at: string;
}
