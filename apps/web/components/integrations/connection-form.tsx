"use client";

import type {
  ConnectionConfig,
  ConnectionCreate,
  ConnectionItem,
  ConnectionStatus,
  ConnectionType,
  ConnectionUpdate,
  DatabaseConnectionConfig,
  DatabaseKind,
  DatabaseSslMode,
  HttpAuthMode,
  HttpConnectionConfig,
  Project,
  SmtpConnectionConfig,
  SmtpSecurity,
  TeamsWebhookConnectionConfig,
} from "@jb-one/shared-types";
import * as React from "react";

import { Checkbox, FailureNotice, Select } from "@/components/admin/form-bits";
import { SidePanel } from "@/components/admin/side-panel";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import type { ApiResult } from "@/lib/api-client";
import { createConnection, updateConnection } from "@/lib/integrations-api";

type Failure = Extract<ApiResult<unknown>, { ok: false }>;

export const TYPE_LABELS: Record<ConnectionType, string> = {
  http: "HTTP API",
  smtp: "SMTP 郵件",
  teams_webhook: "Teams Webhook",
  database: "資料庫",
};

const AUTH_LABELS: Record<HttpAuthMode, string> = {
  none: "不需認證",
  api_key_header: "API Key（Header）",
  bearer: "Bearer Token",
  basic: "帳號密碼（Basic）",
};

const DEFAULT_PORT: Record<DatabaseKind, string> = { postgresql: "5432", mssql: "1433" };

/** 表單欄位一律用字串保存，送出時才轉型。 */
interface Fields {
  name: string;
  type: ConnectionType;
  status: ConnectionStatus;
  secret: string;
  // http
  baseUrl: string;
  authMode: HttpAuthMode;
  headerName: string;
  httpUsername: string;
  verifyTls: boolean;
  // smtp
  smtpHost: string;
  smtpPort: string;
  smtpSecurity: SmtpSecurity;
  smtpUsername: string;
  fromAddress: string;
  // teams
  channelLabel: string;
  // database
  dbKind: DatabaseKind;
  dbHost: string;
  dbPort: string;
  dbName: string;
  dbUsername: string;
  dbSslMode: DatabaseSslMode;
}

function initialFields(connection: ConnectionItem | null): Fields {
  const base: Fields = {
    name: connection?.name ?? "",
    type: connection?.type ?? "http",
    status: connection?.status ?? "active",
    secret: "",
    baseUrl: "",
    authMode: "none",
    headerName: "X-API-Key",
    httpUsername: "",
    verifyTls: true,
    smtpHost: "",
    smtpPort: "587",
    smtpSecurity: "starttls",
    smtpUsername: "",
    fromAddress: "",
    channelLabel: "",
    dbKind: "postgresql",
    dbHost: "",
    dbPort: DEFAULT_PORT.postgresql,
    dbName: "",
    dbUsername: "",
    dbSslMode: "prefer",
  };
  if (!connection) return base;
  switch (connection.type) {
    case "http": {
      const config = connection.config as HttpConnectionConfig;
      return {
        ...base,
        baseUrl: config.base_url,
        authMode: config.auth_mode,
        headerName: config.header_name ?? "X-API-Key",
        httpUsername: config.username ?? "",
        verifyTls: config.verify_tls,
      };
    }
    case "smtp": {
      const config = connection.config as SmtpConnectionConfig;
      return {
        ...base,
        smtpHost: config.host,
        smtpPort: String(config.port),
        smtpSecurity: config.security,
        smtpUsername: config.username ?? "",
        fromAddress: config.from_address,
      };
    }
    case "teams_webhook":
      return { ...base, channelLabel: (connection.config as TeamsWebhookConnectionConfig).channel_label ?? "" };
    case "database": {
      const config = connection.config as DatabaseConnectionConfig;
      return {
        ...base,
        dbKind: config.kind,
        dbHost: config.host,
        dbPort: String(config.port),
        dbName: config.database,
        dbUsername: config.username,
        dbSslMode: config.ssl_mode,
      };
    }
  }
}

function buildConfig(f: Fields): ConnectionConfig {
  switch (f.type) {
    case "http":
      return {
        base_url: f.baseUrl.trim(),
        auth_mode: f.authMode,
        header_name: f.authMode === "api_key_header" ? f.headerName.trim() : null,
        username: f.authMode === "basic" ? f.httpUsername.trim() : null,
        verify_tls: f.verifyTls,
      };
    case "smtp":
      return {
        host: f.smtpHost.trim(),
        port: Number(f.smtpPort),
        security: f.smtpSecurity,
        username: f.smtpUsername.trim() || null,
        from_address: f.fromAddress.trim(),
      };
    case "teams_webhook":
      return { channel_label: f.channelLabel.trim() || null };
    case "database":
      return {
        kind: f.dbKind,
        host: f.dbHost.trim(),
        port: Number(f.dbPort),
        database: f.dbName.trim(),
        username: f.dbUsername.trim(),
        ssl_mode: f.dbSslMode,
      };
  }
}

function sameConfig(a: ConnectionConfig, b: ConnectionConfig): boolean {
  const left = a as unknown as Record<string, unknown>;
  const right = b as unknown as Record<string, unknown>;
  return [...new Set([...Object.keys(left), ...Object.keys(right)])].every(
    (key) => (left[key] ?? null) === (right[key] ?? null),
  );
}

/** 這個設定下要不要輸入秘密、欄位叫什麼；null＝不需要（欄位隱藏）。 */
function secretLabel(f: Fields): string | null {
  switch (f.type) {
    case "http":
      if (f.authMode === "api_key_header") return "API Key";
      if (f.authMode === "bearer") return "Bearer Token";
      if (f.authMode === "basic") return "密碼";
      return null;
    case "smtp":
      return f.smtpUsername.trim() ? "密碼" : null;
    case "teams_webhook":
      return "Webhook URL";
    case "database":
      return "密碼";
  }
}

function sameSet(a: readonly string[], b: readonly string[]): boolean {
  return a.length === b.length && a.every((id) => b.includes(id));
}

/** 新增／編輯外部連線的側欄。秘密欄位只送出、不回填；編輯時留空＝不變。 */
export function ConnectionForm({
  connection,
  projects,
  projectsFailed,
  onClose,
  onSaved,
}: {
  connection: ConnectionItem | null;
  projects: readonly Project[];
  projectsFailed: boolean;
  onClose: () => void;
  onSaved: (message: string) => void;
}) {
  const editing = connection !== null;
  const [f, setF] = React.useState<Fields>(() => initialFields(connection));
  const [allowed, setAllowed] = React.useState<string[]>(connection?.allowed_project_ids ?? []);
  const [projectFilter, setProjectFilter] = React.useState("");
  const [saving, setSaving] = React.useState(false);
  const [failure, setFailure] = React.useState<Failure | null>(null);
  const set = <K extends keyof Fields>(key: K, value: Fields[K]) => setF((prev) => ({ ...prev, [key]: value }));

  const label = secretLabel(f);
  const secretRequired = label !== null && !(editing && connection.credentials_set);
  const placeholder =
    editing && connection.credentials_set ? `已設定（${connection.credential_hint ?? "****"}），留空不變` : undefined;
  const visibleProjects = projects.filter((project) =>
    project.name.toLowerCase().includes(projectFilter.trim().toLowerCase()),
  );

  function changeDbKind(kind: DatabaseKind) {
    setF((prev) => ({
      ...prev,
      dbKind: kind,
      // 埠還是上一種資料庫的預設值時，跟著換成新的預設值
      dbPort: prev.dbPort === DEFAULT_PORT[prev.dbKind] ? DEFAULT_PORT[kind] : prev.dbPort,
    }));
  }

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    const config = buildConfig(f);
    const secret = label !== null ? f.secret : "";
    setFailure(null);

    if (!connection) {
      const body: ConnectionCreate = {
        name: f.name.trim(),
        type: f.type,
        config,
        allowed_project_ids: allowed,
        status: f.status,
      };
      if (secret) body.secret = secret;
      setSaving(true);
      const result = await createConnection(body);
      setSaving(false);
      if (!result.ok) return setFailure(result);
      return onSaved(`已建立連線「${result.data.name}」`);
    }

    const body: ConnectionUpdate = {};
    if (f.name.trim() !== connection.name) body.name = f.name.trim();
    if (f.status !== connection.status) body.status = f.status;
    if (!sameConfig(config, connection.config)) body.config = config;
    if (secret) body.secret = secret;
    if (!sameSet(allowed, connection.allowed_project_ids)) body.allowed_project_ids = allowed;
    if (Object.keys(body).length === 0) return onClose();
    setSaving(true);
    const result = await updateConnection(connection.id, body);
    setSaving(false);
    if (!result.ok) return setFailure(result);
    onSaved(`已更新連線「${result.data.name}」`);
  }

  return (
    <SidePanel title={editing ? `編輯連線 ${connection.name}` : "新增連線"} onClose={onClose}>
      <form
        onSubmit={onSubmit}
        className="space-y-3"
        aria-label={editing ? `編輯連線 ${connection.name}` : "新增連線"}
      >
        <div>
          <Label htmlFor="ic-name">名稱</Label>
          <Input
            id="ic-name"
            value={f.name}
            maxLength={100}
            required
            onChange={(e) => set("name", e.target.value)}
          />
        </div>
        <div>
          <Label htmlFor="ic-type">類型</Label>
          <Select
            id="ic-type"
            value={f.type}
            disabled={editing}
            onChange={(e) => set("type", e.target.value as ConnectionType)}
          >
            {(Object.keys(TYPE_LABELS) as ConnectionType[]).map((type) => (
              <option key={type} value={type}>
                {TYPE_LABELS[type]}
              </option>
            ))}
          </Select>
          {editing ? <p className="mt-1 text-xs text-ink-3">類型建立後不能更改。</p> : null}
        </div>

        {f.type === "http" ? (
          <>
            <div>
              <Label htmlFor="ic-base-url">基底網址</Label>
              <Input
                id="ic-base-url"
                type="url"
                placeholder="https://api.example.com/v1"
                value={f.baseUrl}
                required
                onChange={(e) => set("baseUrl", e.target.value)}
                className="data"
              />
            </div>
            <div>
              <Label htmlFor="ic-auth">認證方式</Label>
              <Select
                id="ic-auth"
                value={f.authMode}
                onChange={(e) => set("authMode", e.target.value as HttpAuthMode)}
              >
                {(Object.keys(AUTH_LABELS) as HttpAuthMode[]).map((mode) => (
                  <option key={mode} value={mode}>
                    {AUTH_LABELS[mode]}
                  </option>
                ))}
              </Select>
            </div>
            {f.authMode === "api_key_header" ? (
              <div>
                <Label htmlFor="ic-header">Header 名稱</Label>
                <Input
                  id="ic-header"
                  value={f.headerName}
                  required
                  pattern="[A-Za-z0-9\-]{1,64}"
                  onChange={(e) => set("headerName", e.target.value)}
                  className="data"
                />
              </div>
            ) : null}
            {f.authMode === "basic" ? (
              <div>
                <Label htmlFor="ic-http-user">使用者名稱</Label>
                <Input
                  id="ic-http-user"
                  value={f.httpUsername}
                  required
                  autoComplete="off"
                  onChange={(e) => set("httpUsername", e.target.value)}
                />
              </div>
            ) : null}
            <Checkbox
              label="驗證 TLS 憑證"
              checked={f.verifyTls}
              onChange={(e) => set("verifyTls", e.target.checked)}
            />
          </>
        ) : null}

        {f.type === "smtp" ? (
          <>
            <div>
              <Label htmlFor="ic-smtp-host">主機</Label>
              <Input
                id="ic-smtp-host"
                value={f.smtpHost}
                required
                onChange={(e) => set("smtpHost", e.target.value)}
                className="data"
              />
            </div>
            <div>
              <Label htmlFor="ic-smtp-port">埠</Label>
              <Input
                id="ic-smtp-port"
                type="number"
                min={1}
                max={65535}
                value={f.smtpPort}
                required
                onChange={(e) => set("smtpPort", e.target.value)}
                className="data"
              />
            </div>
            <div>
              <Label htmlFor="ic-smtp-security">加密方式</Label>
              <Select
                id="ic-smtp-security"
                value={f.smtpSecurity}
                onChange={(e) => set("smtpSecurity", e.target.value as SmtpSecurity)}
              >
                <option value="starttls">STARTTLS</option>
                <option value="ssl">SSL／TLS</option>
                <option value="none">不加密</option>
              </Select>
            </div>
            <div>
              <Label htmlFor="ic-smtp-user">帳號</Label>
              <Input
                id="ic-smtp-user"
                value={f.smtpUsername}
                autoComplete="off"
                onChange={(e) => set("smtpUsername", e.target.value)}
              />
              <p className="mt-1 text-xs text-ink-3">不需要登入的郵件主機留空。</p>
            </div>
            <div>
              <Label htmlFor="ic-smtp-from">寄件人</Label>
              <Input
                id="ic-smtp-from"
                type="email"
                value={f.fromAddress}
                required
                onChange={(e) => set("fromAddress", e.target.value)}
              />
            </div>
          </>
        ) : null}

        {f.type === "teams_webhook" ? (
          <div>
            <Label htmlFor="ic-teams-label">顯示名稱（選填）</Label>
            <Input
              id="ic-teams-label"
              value={f.channelLabel}
              maxLength={100}
              placeholder="例如：IT 通知頻道"
              onChange={(e) => set("channelLabel", e.target.value)}
            />
          </div>
        ) : null}

        {f.type === "database" ? (
          <>
            <div>
              <Label htmlFor="ic-db-kind">資料庫類型</Label>
              <Select
                id="ic-db-kind"
                value={f.dbKind}
                onChange={(e) => changeDbKind(e.target.value as DatabaseKind)}
              >
                <option value="postgresql">PostgreSQL</option>
                <option value="mssql">Microsoft SQL Server</option>
              </Select>
              {f.dbKind === "mssql" ? (
                <p className="mt-1 text-xs text-ink-3">MSSQL 連線測試尚未支援（設定仍可儲存）。</p>
              ) : null}
            </div>
            <div>
              <Label htmlFor="ic-db-host">主機</Label>
              <Input
                id="ic-db-host"
                value={f.dbHost}
                required
                onChange={(e) => set("dbHost", e.target.value)}
                className="data"
              />
            </div>
            <div>
              <Label htmlFor="ic-db-port">埠</Label>
              <Input
                id="ic-db-port"
                type="number"
                min={1}
                max={65535}
                value={f.dbPort}
                required
                onChange={(e) => set("dbPort", e.target.value)}
                className="data"
              />
            </div>
            <div>
              <Label htmlFor="ic-db-name">資料庫名稱</Label>
              <Input
                id="ic-db-name"
                value={f.dbName}
                required
                onChange={(e) => set("dbName", e.target.value)}
                className="data"
              />
            </div>
            <div>
              <Label htmlFor="ic-db-user">帳號</Label>
              <Input
                id="ic-db-user"
                value={f.dbUsername}
                required
                autoComplete="off"
                onChange={(e) => set("dbUsername", e.target.value)}
              />
            </div>
            <div>
              <Label htmlFor="ic-db-ssl">SSL 模式</Label>
              <Select
                id="ic-db-ssl"
                value={f.dbSslMode}
                onChange={(e) => set("dbSslMode", e.target.value as DatabaseSslMode)}
              >
                <option value="disable">停用</option>
                <option value="prefer">優先使用</option>
                <option value="require">必須使用</option>
              </Select>
            </div>
          </>
        ) : null}

        {label !== null ? (
          <div>
            <Label htmlFor="ic-secret">{label}</Label>
            <Input
              id="ic-secret"
              type="password"
              autoComplete="new-password"
              value={f.secret}
              required={secretRequired}
              placeholder={placeholder}
              onChange={(e) => set("secret", e.target.value)}
              className="data"
            />
            <p className="mt-1 text-xs text-ink-3">加密後存放，儲存之後不會再顯示；只會看到末 4 碼。</p>
          </div>
        ) : null}

        <div>
          <Label htmlFor="ic-status">狀態</Label>
          <Select
            id="ic-status"
            value={f.status}
            onChange={(e) => set("status", e.target.value as ConnectionStatus)}
          >
            <option value="active">啟用中</option>
            <option value="disabled">已停用</option>
          </Select>
        </div>

        <fieldset className="border-t border-dashed border-rule pt-3">
          <legend className="text-[12.5px] text-ink-2">允許使用的 Project</legend>
          <p className="mb-2 text-xs text-ink-3">未勾選任何 Project 時，沒有任何流程可以使用這條連線。</p>
          {projectsFailed ? (
            <p className="text-bad">無法載入 Project 清單，請稍後再試。</p>
          ) : (
            <>
              <Label htmlFor="ic-project-filter" className="sr-only">
                過濾 Project
              </Label>
              <Input
                id="ic-project-filter"
                type="search"
                placeholder="過濾 Project 名稱"
                value={projectFilter}
                onChange={(e) => setProjectFilter(e.target.value)}
                className="mb-2"
              />
              <div className="max-h-48 space-y-1 overflow-y-auto">
                {visibleProjects.map((project) => (
                  <Checkbox
                    key={project.id}
                    label={project.name}
                    checked={allowed.includes(project.id)}
                    onChange={(e) =>
                      setAllowed((prev) =>
                        e.target.checked ? [...prev, project.id] : prev.filter((id) => id !== project.id),
                      )
                    }
                  />
                ))}
                {visibleProjects.length === 0 ? <p className="text-ink-3">沒有符合的 Project。</p> : null}
              </div>
              <p className="mt-1 text-xs text-ink-3">已勾選 {allowed.length} 個。</p>
            </>
          )}
        </fieldset>

        {failure ? <FailureNotice result={failure} /> : null}
        <div className="flex justify-end gap-2 border-t border-dashed border-rule pt-3">
          <Button type="button" variant="secondary" onClick={onClose}>
            取消
          </Button>
          <Button type="submit" disabled={saving}>
            {saving ? "儲存中…" : "儲存"}
          </Button>
        </div>
      </form>
    </SidePanel>
  );
}
