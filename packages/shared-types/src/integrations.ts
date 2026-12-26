/**
 * 外部連線管理（P6-d，#61；自動化中心 › API 整合）。
 * 後端對應：apps/api/app/schemas/integrations.py（`/api/v1/integrations/connections`）。
 * 兩邊欄位必須一致；改任何一邊都要同步另一邊。
 *
 * 憑證只能寫入、不能讀出：回應裡沒有任何憑證欄位，只有 `credentials_set` 與末 4 碼 `credential_hint`。
 * 內部 resolve 端點（`/connections/{id}/resolve`，HMAC 簽章）只給 n8n 等內部服務，前端不使用，沒有型別。
 */

/** 沒有設定 `INTEGRATIONS_ENCRYPTION_KEY` 時，管理端點回 503 與這個錯誤代碼。 */
export const INTEGRATIONS_NOT_CONFIGURED = "INTEGRATIONS_NOT_CONFIGURED";

export type ConnectionType = "http" | "smtp" | "teams_webhook" | "database";
export type ConnectionStatus = "active" | "disabled";

export type HttpAuthMode = "none" | "api_key_header" | "bearer" | "basic";
export type SmtpSecurity = "starttls" | "ssl" | "none";
export type DatabaseKind = "postgresql" | "mssql";
export type DatabaseSslMode = "disable" | "prefer" | "require";

export interface HttpConnectionConfig {
  base_url: string;
  auth_mode: HttpAuthMode;
  /** `auth_mode` 為 `api_key_header` 時必填。 */
  header_name: string | null;
  /** `auth_mode` 為 `basic` 時必填。 */
  username: string | null;
  verify_tls: boolean;
}

export interface SmtpConnectionConfig {
  host: string;
  port: number;
  security: SmtpSecurity;
  /** 有帳號才需要密碼。 */
  username: string | null;
  from_address: string;
}

export interface TeamsWebhookConnectionConfig {
  channel_label: string | null;
}

export interface DatabaseConnectionConfig {
  kind: DatabaseKind;
  host: string;
  port: number;
  database: string;
  username: string;
  ssl_mode: DatabaseSslMode;
}

export type ConnectionConfig =
  | HttpConnectionConfig
  | SmtpConnectionConfig
  | TeamsWebhookConnectionConfig
  | DatabaseConnectionConfig;

export interface ConnectionItem {
  id: string;
  name: string;
  type: ConnectionType;
  status: ConnectionStatus;
  config: ConnectionConfig;
  credentials_set: boolean;
  /** 只有末 4 碼，例如 `****1234`；沒有憑證時為 null。 */
  credential_hint: string | null;
  /** 空陣列＝沒有任何 Project 可以使用這條連線。 */
  allowed_project_ids: string[];
  last_tested_at: string | null;
  last_test_ok: boolean | null;
  last_test_message: string | null;
  created_by: string | null;
  updated_by: string | null;
  created_at: string;
  updated_at: string;
}

/** `POST /connections`。`secret` 只在建立時送出一次。 */
export interface ConnectionCreate {
  name: string;
  type: ConnectionType;
  config: ConnectionConfig;
  secret?: string | null;
  allowed_project_ids?: string[];
  status?: ConnectionStatus;
}

/** `PATCH /connections/{id}`：全部選填；不能改 `type`；`config` 整份取代；沒帶 `secret` ＝ 保留原憑證。 */
export interface ConnectionUpdate {
  name?: string;
  config?: ConnectionConfig;
  secret?: string;
  allowed_project_ids?: string[];
  status?: ConnectionStatus;
}

/** `POST /connections/{id}/test`：測試失敗也是 HTTP 200，`ok` 為 false。 */
export interface ConnectionTestResult {
  ok: boolean;
  message: string;
  latency_ms: number | null;
  tested_at: string;
}

export interface ListConnectionsQuery {
  type?: ConnectionType | "";
  status?: ConnectionStatus | "";
  projectId?: string;
}
