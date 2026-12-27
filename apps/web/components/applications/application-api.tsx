"use client";

import type {
  ApiCall,
  ApiKey,
  ApiKeyAction,
  ApiKeyEnvironment,
  ApiKeyStatus,
  ApiPermissionOption,
  Application,
  OpenApiDocument,
} from "@jb-one/shared-types";
import * as React from "react";

import { Checkbox, Select } from "@/components/admin/form-bits";
import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { formatDateTime } from "@/components/admin/users-admin";
import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Input, Label } from "@/components/ui/field";
import { Pill, type PillTone } from "@/components/ui/pill";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import {
  createApiKey,
  getApiPermissions,
  getOpenApiDocument,
  listApiCalls,
  listApiKeys,
  revokeApiKey,
} from "@/lib/api-keys-api";
import type { ApiResult } from "@/lib/api-client";
import { RUNTIME_URL } from "@/lib/config";
import { describeFailure } from "@/lib/projects-api";
import { cn } from "@/lib/utils";

import { Pager } from "./pager";
import { DASH } from "./application-status";

const ENV_LABEL: Record<ApiKeyEnvironment, string> = { test: "測試環境", production: "正式環境" };
const KEY_PLACEHOLDER = "<你的 API 金鑰>";
const PAGE_SIZE = 20;

/**
 * 應用的「API」分頁（P6-d2 #67）：OpenAPI 文件與呼叫範例（所有看得到應用的人），
 * 以及 API 金鑰管理與呼叫紀錄（只有 `application.can_manage`；沒有權限時完全不呼叫那些端點）。
 * 金鑰明文只在建立成功時顯示一次，只放在元件 state，不寫入 storage、網址或 console。
 */
export function ApplicationApi({ application }: { application: Application }) {
  const [environment, setEnvironment] = React.useState<ApiKeyEnvironment>("test");
  const productionReady = application.current_version_id !== null;
  const envs: ApiKeyEnvironment[] = ["test", "production"];

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-2" role="group" aria-label="API 環境">
        {envs.map((env) => {
          const disabled = env === "production" && !productionReady;
          return (
            <Button
              key={env}
              variant={environment === env ? "primary" : "secondary"}
              aria-pressed={environment === env}
              disabled={disabled}
              onClick={() => setEnvironment(env)}
            >
              {ENV_LABEL[env]}
            </Button>
          );
        })}
        {!productionReady ? <span className="text-ink-3">正式環境尚未發布</span> : null}
      </div>

      <DocsSection key={`docs-${environment}`} application={application} environment={environment} />
      {application.can_manage ? (
        <ManageSections key={`manage-${environment}`} application={application} environment={environment} />
      ) : (
        <Copy paper="white" aria-label="API 金鑰" className="space-y-2">
          <h2>API 金鑰</h2>
          <p className="text-ink-3">只有專案 owner 或應用管理者可以建立與管理 API 金鑰。</p>
        </Copy>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// 共用小元件
// ---------------------------------------------------------------------------

/** 複製到剪貼簿；失敗（沒有權限或不支援）時不崩潰，只提示。 */
function CopyButton({ text, label }: { text: string; label: string }) {
  const [state, setState] = React.useState<"idle" | "done" | "failed">("idle");
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setState("done");
    } catch {
      setState("failed");
    }
  }
  return (
    <span className="inline-flex items-center gap-2">
      <Button variant="secondary" aria-label={label} onClick={() => void copy()}>
        複製
      </Button>
      {state === "done" ? (
        <span role="status" className="text-ok">
          已複製
        </span>
      ) : null}
      {state === "failed" ? (
        <span role="status" className="text-bad">
          無法複製，請手動選取
        </span>
      ) : null}
    </span>
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

// ---------------------------------------------------------------------------
// OpenAPI 解析
// ---------------------------------------------------------------------------

const METHODS = ["get", "post", "put", "patch", "delete"] as const;

interface ParamRow {
  name: string;
  where: string;
  description: string;
}
interface FieldRow {
  name: string;
  type: string;
  required: boolean;
  description: string;
}
interface Operation {
  method: string;
  path: string;
  summary: string;
  permission: string | null;
  description: string;
  params: ParamRow[];
  bodyRef: string | null;
  fields: FieldRow[];
  statuses: string[];
}
interface TagGroup {
  name: string;
  title: string;
  operations: Operation[];
}

function resolveSchema(doc: OpenApiDocument, schema: unknown): Record<string, unknown> | null {
  if (!isRecord(schema)) return null;
  const ref = schema.$ref;
  if (typeof ref === "string") {
    const prefix = "#/components/schemas/";
    if (!ref.startsWith(prefix)) return null;
    const schemas = isRecord(doc.components) ? doc.components.schemas : null;
    const target = isRecord(schemas) ? schemas[ref.slice(prefix.length)] : null;
    return isRecord(target) ? target : null;
  }
  return schema;
}

function typeLabel(value: unknown): string {
  const types = Array.isArray(value) ? value : [value];
  return types.filter((item): item is string => typeof item === "string" && item !== "null").join(" / ") || DASH;
}

function describeField(schema: Record<string, unknown>): string {
  const parts: string[] = [];
  if (typeof schema.description === "string") parts.push(schema.description);
  if (Array.isArray(schema.enum)) parts.push(`可選值：${schema.enum.join("、")}`);
  if (typeof schema.maxLength === "number") parts.push(`最長 ${schema.maxLength} 字`);
  if (typeof schema.minimum === "number") parts.push(`最小 ${schema.minimum}`);
  if (typeof schema.maximum === "number") parts.push(`最大 ${schema.maximum}`);
  return parts.join("；") || DASH;
}

function schemaFields(schema: Record<string, unknown> | null): FieldRow[] {
  if (!schema || !isRecord(schema.properties)) return [];
  const required = Array.isArray(schema.required) ? schema.required : [];
  return Object.entries(schema.properties).map(([name, value]) => {
    const prop = isRecord(value) ? value : {};
    return { name, type: typeLabel(prop.type), required: required.includes(name), description: describeField(prop) };
  });
}

function toParams(value: unknown): ParamRow[] {
  if (!Array.isArray(value)) return [];
  return value.filter(isRecord).map((item) => ({
    name: String(item.name ?? ""),
    where: item.in === "path" ? "路徑" : item.in === "query" ? "查詢" : String(item.in ?? DASH),
    description: typeof item.description === "string" ? item.description : DASH,
  }));
}

function bodySchemaOf(doc: OpenApiDocument, op: Record<string, unknown>) {
  const body = isRecord(op.requestBody) ? op.requestBody : null;
  const content = body && isRecord(body.content) ? body.content : null;
  const json = content && isRecord(content["application/json"]) ? content["application/json"] : null;
  const raw = json?.schema;
  const ref = isRecord(raw) && typeof raw.$ref === "string" ? raw.$ref.split("/").pop() ?? null : null;
  return { ref, schema: resolveSchema(doc, raw) };
}

/** 依 tag（實體）分組；沒有 tag 的操作放在「其他」。 */
export function parseOperations(doc: OpenApiDocument): TagGroup[] {
  const tagTitles = new Map<string, string>();
  for (const tag of doc.tags ?? []) tagTitles.set(tag.name, tag.description ? `${tag.description}（${tag.name}）` : tag.name);
  const groups = new Map<string, TagGroup>();
  for (const [path, item] of Object.entries(doc.paths ?? {})) {
    if (!isRecord(item)) continue;
    const shared = toParams(item.parameters);
    for (const method of METHODS) {
      const op = item[method];
      if (!isRecord(op)) continue;
      const tag = Array.isArray(op.tags) && typeof op.tags[0] === "string" ? op.tags[0] : "";
      const key = tag || "其他";
      const group = groups.get(key) ?? { name: key, title: tagTitles.get(key) ?? key, operations: [] };
      const { ref, schema } = bodySchemaOf(doc, op);
      group.operations.push({
        method: method.toUpperCase(),
        path,
        summary: typeof op.summary === "string" ? op.summary : "",
        permission: typeof op["x-jb-permission"] === "string" ? op["x-jb-permission"] : null,
        description: typeof op.description === "string" ? op.description : "",
        params: [...shared, ...toParams(op.parameters)],
        bodyRef: ref,
        fields: schemaFields(schema),
        statuses: isRecord(op.responses) ? Object.keys(op.responses) : [],
      });
      groups.set(key, group);
    }
  }
  return [...groups.values()];
}

function placeholderValue(prop: Record<string, unknown>): unknown {
  if (Array.isArray(prop.enum) && prop.enum.length > 0) return prop.enum[0];
  const type = Array.isArray(prop.type) ? prop.type.find((item) => item !== "null") : prop.type;
  switch (type) {
    case "integer":
      return typeof prop.minimum === "number" ? prop.minimum : 1;
    case "number":
      return 1.5;
    case "boolean":
      return true;
    case "array":
      return [];
    case "object":
      return {};
    default:
      return prop.format === "date" ? "2026-01-01" : prop.format === "date-time" ? "2026-01-01T00:00:00Z" : "範例文字";
  }
}

function curlExamples(doc: OpenApiDocument, baseUrl: string): { title: string; text: string }[] {
  const groups = parseOperations(doc);
  const list = groups.flatMap((group) => group.operations).find((op) => op.method === "GET" && !op.path.includes("{"));
  if (!list) return [];
  const examples = [
    {
      title: "列表",
      text: `curl -H "Authorization: Bearer ${KEY_PLACEHOLDER}" \\\n  "${baseUrl}${list.path}"`,
    },
  ];
  const create = groups.flatMap((group) => group.operations).find((op) => op.method === "POST" && op.path === list.path);
  if (create) {
    const body: Record<string, unknown> = {};
    const item = doc.paths[list.path];
    const post = isRecord(item) && isRecord(item.post) ? item.post : {};
    const schema = bodySchemaOf(doc, post).schema;
    const props = schema && isRecord(schema.properties) ? schema.properties : {};
    const required = schema && Array.isArray(schema.required) ? schema.required : [];
    for (const name of required) {
      if (typeof name === "string") body[name] = placeholderValue(isRecord(props[name]) ? props[name] : {});
    }
    examples.push({
      title: "新增",
      text: `curl -X POST \\\n  -H "Authorization: Bearer ${KEY_PLACEHOLDER}" \\\n  -H "Content-Type: application/json" \\\n  -d '${JSON.stringify(body)}' \\\n  "${baseUrl}${list.path}"`,
    });
  }
  return examples;
}

// ---------------------------------------------------------------------------
// API 文件與呼叫範例
// ---------------------------------------------------------------------------

const METHOD_TONE: Record<string, PillTone> = { GET: "info", POST: "ok", PATCH: "warn", PUT: "warn", DELETE: "bad" };

function DocsSection({ application, environment }: { application: Application; environment: ApiKeyEnvironment }) {
  const title = ENV_LABEL[environment];
  const loader = useLoader(() => getOpenApiDocument(application.id, environment), [application.id, environment]);
  const state = loader.state;

  let body: React.ReactNode;
  if (state.status === "loading") {
    body = <LoadingState label={`正在載入${title} API 文件…`} />;
  } else if (state.status === "error") {
    const notDeployed =
      state.result.kind === "http" && state.result.status === 404 && state.result.error.code === "APP_NOT_DEPLOYED";
    body = notDeployed ? (
      <EmptyState title="這個環境還沒有部署，部署後才有 API 文件" />
    ) : (
      <ErrorState title="無法載入 API 文件">{describeFailure(state.result)}</ErrorState>
    );
  } else {
    body = <DocsBody application={application} environment={environment} doc={state.data} />;
  }

  return (
    <Copy paper="white" aria-label="API 文件與呼叫範例" className="space-y-4">
      <h2>API 文件</h2>
      {body}
    </Copy>
  );
}

function DocsBody({
  application,
  environment,
  doc,
}: {
  application: Application;
  environment: ApiKeyEnvironment;
  doc: OpenApiDocument;
}) {
  // API 由 runtime 服務提供，不是 web 的 origin（#162）；設成空字串（同網域部署）才退回目前 origin
  const baseUrl = `${RUNTIME_URL || window.location.origin}${doc.servers?.[0]?.url ?? ""}`;
  const groups = parseOperations(doc);
  const examples = curlExamples(doc, baseUrl);

  function download() {
    const blob = new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${application.code}-${environment}-openapi.json`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p>
          <span className="font-bold">{doc.info.title}</span>
          <span className="data ml-2 text-ink-3">版本 {doc.info.version}</span>
        </p>
        <Button variant="secondary" onClick={download}>
          下載 openapi.json
        </Button>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <span className="text-ink-2">Base URL</span>
        <code className="data break-all">{baseUrl}</code>
        <CopyButton text={baseUrl} label="複製 Base URL" />
      </div>

      <div className="space-y-1 text-ink-2">
        <p>
          認證：在每個請求加上標頭 <code className="data">Authorization: Bearer &lt;API 金鑰&gt;</code>。
        </p>
        <p>超過金鑰的速率上限會回 429，並帶 Retry-After 標頭，等待該秒數後再重試。</p>
        <p>
          錯誤格式：<code className="data">{`{"success": false, "error": {"code", "message", "details"}}`}</code>
        </p>
      </div>

      {groups.length === 0 ? (
        <EmptyState title="這個環境的文件沒有任何 API 操作" />
      ) : (
        groups.map((group) => (
          <section key={group.name} aria-label={`${group.title} 的 API`} className="space-y-2">
            <h3>{group.title}</h3>
            {group.operations.map((op) => (
              <OperationItem key={`${op.method} ${op.path}`} op={op} />
            ))}
          </section>
        ))
      )}

      {examples.length > 0 ? (
        <div className="space-y-3" role="group" aria-label="呼叫範例">
          <h3>呼叫範例</h3>
          {examples.map((example) => (
            <div key={example.title} className="space-y-1">
              <div className="flex items-center gap-2">
                <span className="font-bold">{example.title}</span>
                <CopyButton text={example.text} label={`複製${example.title}範例`} />
              </div>
              <pre className="data overflow-x-auto border border-rule bg-paper p-3 rounded-[var(--radius)]">
                {example.text}
              </pre>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

function OperationItem({ op }: { op: Operation }) {
  return (
    <details className="border border-rule rounded-[var(--radius)]">
      <summary className="flex cursor-pointer flex-wrap items-center gap-3 px-3 py-2">
        <Pill tone={METHOD_TONE[op.method] ?? "gray"}>{op.method}</Pill>
        <code className="data break-all">{op.path}</code>
        <span>{op.summary}</span>
        {op.permission ? <span className="data ml-auto text-ink-3">{op.permission}</span> : null}
      </summary>
      <div className="space-y-3 border-t border-dashed border-rule p-3">
        {op.description ? <p className="text-ink-2">{op.description}</p> : null}
        {op.params.length > 0 ? (
          <Table aria-label={`${op.method} ${op.path} 參數`}>
            <thead>
              <tr>
                <Th>名稱</Th>
                <Th>位置</Th>
                <Th>說明</Th>
              </tr>
            </thead>
            <tbody>
              {op.params.map((param) => (
                <Tr key={`${param.where}-${param.name}`}>
                  <Td className="data">{param.name}</Td>
                  <Td>{param.where}</Td>
                  <Td>{param.description}</Td>
                </Tr>
              ))}
            </tbody>
          </Table>
        ) : null}
        {op.fields.length > 0 ? (
          <Table aria-label={`${op.method} ${op.path} 請求內容`}>
            <thead>
              <tr>
                <Th>欄位</Th>
                <Th>型別</Th>
                <Th>必填</Th>
                <Th>說明</Th>
              </tr>
            </thead>
            <tbody>
              {op.fields.map((field) => (
                <Tr key={field.name}>
                  <Td className="data">{field.name}</Td>
                  <Td className="data">{field.type}</Td>
                  <Td>{field.required ? "是" : "否"}</Td>
                  <Td>{field.description}</Td>
                </Tr>
              ))}
            </tbody>
          </Table>
        ) : null}
        {op.statuses.length > 0 ? (
          <p className="text-ink-2">
            回應狀態碼：<span className="data">{op.statuses.join("、")}</span>
          </p>
        ) : null}
      </div>
    </details>
  );
}

// ---------------------------------------------------------------------------
// 金鑰與呼叫紀錄（can_manage）
// ---------------------------------------------------------------------------

const ACTION_LABEL: Record<ApiKeyAction, string> = { read: "讀取", create: "新增", update: "修改", delete: "刪除" };
const KEY_STATUS: Record<ApiKeyStatus, { label: string; tone: PillTone }> = {
  active: { label: "有效", tone: "ok" },
  revoked: { label: "已撤銷", tone: "gray" },
  expired: { label: "已過期", tone: "warn" },
};

function ManageSections({ application, environment }: { application: Application; environment: ApiKeyEnvironment }) {
  const keysLoader = useLoader(() => listApiKeys(application.id, environment), [application.id, environment]);
  return (
    <>
      <KeysSection application={application} environment={environment} loader={keysLoader} />
      <CallsSection
        application={application}
        environment={environment}
        keys={keysLoader.state.status === "ready" ? keysLoader.state.data : []}
      />
    </>
  );
}

function failureLines(result: Extract<ApiResult<unknown>, { ok: false }>): { message: string; details: string[] } {
  const message = describeFailure(result);
  if (result.kind !== "http") return { message, details: [] };
  const details = result.error.details.map((item) => {
    if (isRecord(item) && typeof item.message === "string") {
      return typeof item.field === "string" ? `${item.field}：${item.message}` : item.message;
    }
    return String(item);
  });
  return { message, details };
}

function KeysSection({
  application,
  environment,
  loader,
}: {
  application: Application;
  environment: ApiKeyEnvironment;
  loader: ReturnType<typeof useLoader<ApiKey[]>>;
}) {
  const [creating, setCreating] = React.useState(false);
  const [created, setCreated] = React.useState<{ name: string; secret: string } | null>(null);
  const [revoking, setRevoking] = React.useState<ApiKey | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const state = loader.state;

  async function revoke(key: ApiKey) {
    setBusy(true);
    setError(null);
    const result = await revokeApiKey(application.id, key.id);
    setBusy(false);
    if (!result.ok) {
      setError(describeFailure(result));
      return;
    }
    setRevoking(null);
    loader.reload();
  }

  let body: React.ReactNode;
  if (state.status === "loading") {
    body = <LoadingState label="正在載入 API 金鑰…" />;
  } else if (state.status === "error") {
    body = <ErrorState title="無法載入 API 金鑰">{describeFailure(state.result)}</ErrorState>;
  } else if (state.data.length === 0) {
    body = <EmptyState title={`${ENV_LABEL[environment]}還沒有 API 金鑰`}>按「建立金鑰」核發給外部系統使用。</EmptyState>;
  } else {
    body = (
      <Table aria-label="API 金鑰">
        <thead>
          <tr>
            <Th>名稱</Th>
            <Th>金鑰</Th>
            <Th>權限碼</Th>
            <Th>速率（次/分）</Th>
            <Th>到期</Th>
            <Th>最後使用</Th>
            <Th>狀態</Th>
            <Th>建立者</Th>
            <Th>操作</Th>
          </tr>
        </thead>
        <tbody>
          {state.data.map((key) => (
            <Tr key={key.id}>
              <Td className="font-bold">{key.name}</Td>
              <Td className="data">{key.key_prefix}…</Td>
              <Td>
                <div className="flex flex-wrap gap-1">
                  {key.permissions.map((code) => (
                    <span key={code} className="data border border-rule px-1.5 text-[12px] rounded-[var(--radius)]">
                      {code}
                    </span>
                  ))}
                </div>
              </Td>
              <Td numeric>{key.rate_limit_per_minute}</Td>
              <Td className="data whitespace-nowrap">{key.expires_at ? formatDateTime(key.expires_at) : "不過期"}</Td>
              <Td className="data whitespace-nowrap">{key.last_used_at ? formatDateTime(key.last_used_at) : "從未使用"}</Td>
              <Td>
                <Pill tone={KEY_STATUS[key.status].tone}>{KEY_STATUS[key.status].label}</Pill>
              </Td>
              <Td>{key.created_by?.username ?? DASH}</Td>
              <Td>
                {key.status === "active" ? (
                  <Button
                    variant="text"
                    disabled={busy}
                    aria-label={`撤銷 ${key.name}`}
                    onClick={() => {
                      setRevoking(key);
                      setError(null);
                    }}
                  >
                    撤銷
                  </Button>
                ) : (
                  <span className="text-ink-3">{DASH}</span>
                )}
              </Td>
            </Tr>
          ))}
        </tbody>
      </Table>
    );
  }

  return (
    <Copy paper="white" aria-label="API 金鑰管理" className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2>API 金鑰</h2>
        <Button disabled={creating || created !== null} onClick={() => setCreating(true)}>
          建立金鑰
        </Button>
      </div>

      {created ? (
        <SecretReveal
          name={created.name}
          secret={created.secret}
          onClose={() => {
            setCreated(null);
            loader.reload();
          }}
        />
      ) : null}

      {creating ? (
        <CreateKeyForm
          application={application}
          environment={environment}
          onCancel={() => setCreating(false)}
          onCreated={(name, secret) => {
            setCreating(false);
            setCreated({ name, secret });
          }}
        />
      ) : null}

      {revoking ? (
        <Copy paper="pink" role="group" aria-label={`確認撤銷 ${revoking.name}`} className="space-y-2 p-3">
          <p>確定要撤銷「{revoking.name}」？使用這把金鑰的系統會立刻無法呼叫，無法復原。</p>
          <div className="flex gap-2">
            <Button variant="danger" disabled={busy} onClick={() => void revoke(revoking)}>
              {busy ? "撤銷中…" : "確認撤銷"}
            </Button>
            <Button variant="secondary" disabled={busy} onClick={() => setRevoking(null)}>
              取消
            </Button>
          </div>
        </Copy>
      ) : null}
      {error ? <ErrorState title="無法撤銷金鑰">{error}</ErrorState> : null}
      {body}
    </Copy>
  );
}

function SecretReveal({ name, secret, onClose }: { name: string; secret: string; onClose: () => void }) {
  const inputId = React.useId();
  return (
    <Copy paper="yellow" role="group" aria-label="新建立的 API 金鑰" className="space-y-3 p-3">
      <p role="alert" className="font-bold text-bad">
        這是唯一一次顯示完整金鑰，請立即複製並保存在安全的地方；關閉後無法再看到，遺失只能撤銷後重新建立。
      </p>
      <div>
        <Label htmlFor={inputId}>「{name}」的完整金鑰</Label>
        <div className="flex flex-wrap items-center gap-2">
          <Input id={inputId} readOnly value={secret} className="data min-w-[280px] flex-1" onFocus={(e) => e.currentTarget.select()} />
          <CopyButton text={secret} label="複製金鑰" />
        </div>
      </div>
      <Button onClick={onClose}>我已保存，關閉</Button>
    </Copy>
  );
}

const EXPIRY_OPTIONS = [
  { value: "30", label: "30 天" },
  { value: "90", label: "90 天" },
  { value: "180", label: "180 天" },
  { value: "365", label: "365 天" },
  { value: "never", label: "不過期" },
];

function CreateKeyForm({
  application,
  environment,
  onCancel,
  onCreated,
}: {
  application: Application;
  environment: ApiKeyEnvironment;
  onCancel: () => void;
  onCreated: (name: string, secret: string) => void;
}) {
  const permissions = useLoader(() => getApiPermissions(application.id, environment), [application.id, environment]);
  const [name, setName] = React.useState("");
  const [selected, setSelected] = React.useState<Set<string>>(new Set());
  const [rate, setRate] = React.useState("60");
  const [expiry, setExpiry] = React.useState("90");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<{ message: string; details: string[] } | null>(null);
  const nameId = React.useId();
  const rateId = React.useId();
  const expiryId = React.useId();

  const state = permissions.state;
  const options = React.useMemo(() => (state.status === "ready" ? state.data.options : []), [state]);
  const groups = React.useMemo(() => {
    const map = new Map<string, { name: string; items: ApiPermissionOption[] }>();
    for (const option of options) {
      const group = map.get(option.entity) ?? { name: option.entity_name, items: [] };
      group.items.push(option);
      map.set(option.entity, group);
    }
    return [...map.entries()];
  }, [options]);

  function toggle(option: ApiPermissionOption, checked: boolean) {
    setSelected((current) => {
      const next = new Set(current);
      const readCode = `${option.entity}:read`;
      if (checked) {
        next.add(option.code);
        // update、delete 必須同時有同一實體的 read
        if (option.action === "update" || option.action === "delete") next.add(readCode);
      } else {
        next.delete(option.code);
      }
      return next;
    });
  }

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    const trimmed = name.trim();
    const rateNumber = Number(rate);
    if (!trimmed || trimmed.length > 100) {
      setError({ message: "名稱必填，最多 100 字。", details: [] });
      return;
    }
    if (selected.size === 0) {
      setError({ message: "請至少勾選一個權限碼。", details: [] });
      return;
    }
    if (!Number.isInteger(rateNumber) || rateNumber < 1 || rateNumber > 3000) {
      setError({ message: "速率要是 1～3000 的整數。", details: [] });
      return;
    }
    setBusy(true);
    setError(null);
    const result = await createApiKey(application.id, {
      environment,
      name: trimmed,
      permissions: options.map((option) => option.code).filter((code) => selected.has(code)),
      rate_limit_per_minute: rateNumber,
      expires_at: expiry === "never" ? null : new Date(Date.now() + Number(expiry) * 86_400_000).toISOString(),
    });
    setBusy(false);
    if (!result.ok) {
      setError(failureLines(result));
      return;
    }
    onCreated(result.data.key.name, result.data.secret);
  }

  return (
    <Copy paper="blue" role="group" aria-label="建立 API 金鑰" className="p-3">
      <form className="space-y-4" onSubmit={(event) => void submit(event)}>
        <h3>建立 {ENV_LABEL[environment]}的 API 金鑰</h3>
        <div>
          <Label htmlFor={nameId}>名稱</Label>
          <Input id={nameId} value={name} maxLength={100} className="max-w-[360px]" onChange={(e) => setName(e.target.value)} />
        </div>

        <fieldset className="space-y-2">
          <legend className="mb-1 text-[12.5px] text-ink-2">權限碼</legend>
          {state.status === "loading" ? <LoadingState label="正在載入可核發的權限碼…" /> : null}
          {state.status === "error" ? <ErrorState title="無法載入權限碼">{describeFailure(state.result)}</ErrorState> : null}
          {state.status === "ready" && options.length === 0 ? (
            <p className="text-ink-3">這個環境尚未部署，不能建立 API 金鑰。</p>
          ) : null}
          {groups.map(([entity, group]) => {
            const lockRead = group.items.some((o) => (o.action === "update" || o.action === "delete") && selected.has(o.code));
            return (
              <div key={entity} role="group" aria-label={group.name} className="flex flex-wrap items-center gap-4">
                <span className="min-w-[120px] font-bold">{group.name}</span>
                {group.items.map((option) => (
                  <Checkbox
                    key={option.code}
                    label={ACTION_LABEL[option.action]}
                    aria-label={`${group.name} ${ACTION_LABEL[option.action]}`}
                    checked={selected.has(option.code)}
                    disabled={busy || (option.action === "read" && lockRead)}
                    onChange={(event) => toggle(option, event.target.checked)}
                  />
                ))}
              </div>
            );
          })}
          <p className="text-ink-3">修改、刪除需要同時有讀取，勾選時會自動加上讀取。</p>
        </fieldset>

        <div className="flex flex-wrap gap-4">
          <div>
            <Label htmlFor={rateId}>速率（次/分，1～3000）</Label>
            <Input id={rateId} type="number" min={1} max={3000} value={rate} className="max-w-[160px]" onChange={(e) => setRate(e.target.value)} />
          </div>
          <div>
            <Label htmlFor={expiryId}>有效期限</Label>
            <Select id={expiryId} value={expiry} onChange={(e) => setExpiry(e.target.value)}>
              {EXPIRY_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </Select>
          </div>
        </div>
        {expiry === "never" ? (
          <p role="note" className="text-bad">
            不過期的金鑰一旦外洩風險較高，建議設定期限並定期輪替。
          </p>
        ) : null}

        {error ? (
          <ErrorState title="無法建立金鑰">
            <p>{error.message}</p>
            {error.details.length > 0 ? (
              <ul className="list-disc pl-5">
                {error.details.map((line, index) => (
                  <li key={index}>{line}</li>
                ))}
              </ul>
            ) : null}
          </ErrorState>
        ) : null}

        <div className="flex gap-2">
          <Button type="submit" disabled={busy || options.length === 0}>
            {busy ? "建立中…" : "建立"}
          </Button>
          <Button variant="secondary" disabled={busy} onClick={onCancel}>
            取消
          </Button>
        </div>
      </form>
    </Copy>
  );
}

const STATUS_CLASSES = [
  { value: "", label: "全部" },
  { value: "2xx", label: "成功 2xx" },
  { value: "4xx", label: "用戶端錯誤 4xx" },
  { value: "5xx", label: "伺服器錯誤 5xx" },
] as const;

function statusTone(status: number): PillTone {
  if (status >= 500) return "bad";
  if (status >= 400) return "warn";
  if (status >= 200 && status < 300) return "ok";
  return "gray";
}

function CallsSection({
  application,
  environment,
  keys,
}: {
  application: Application;
  environment: ApiKeyEnvironment;
  keys: ApiKey[];
}) {
  const [keyId, setKeyId] = React.useState("");
  const [statusClass, setStatusClass] = React.useState<"" | "2xx" | "4xx" | "5xx">("");
  const [page, setPage] = React.useState(1);
  const keyFilterId = React.useId();
  const statusFilterId = React.useId();
  const loader = useLoader(async (): Promise<ApiResult<{ items: ApiCall[]; total: number }>> => {
    const result = await listApiCalls(application.id, {
      environment,
      keyId: keyId || undefined,
      statusClass: statusClass || undefined,
      page,
      pageSize: PAGE_SIZE,
    });
    if (!result.ok) return result;
    // useLoader 只保留 data，所以把 meta.total 一起包進去
    return { ...result, data: { items: result.data, total: Number(result.meta.total ?? result.data.length) } };
  }, [application.id, environment, keyId, statusClass, page]);
  const state = loader.state;

  let body: React.ReactNode;
  if (state.status === "loading") {
    body = <LoadingState label="正在載入呼叫紀錄…" />;
  } else if (state.status === "error") {
    body = <ErrorState title="無法載入呼叫紀錄">{describeFailure(state.result)}</ErrorState>;
  } else if (state.data.items.length === 0) {
    body = <EmptyState title="還沒有呼叫紀錄" />;
  } else {
    const total = state.data.total;
    body = (
      <>
        <Table aria-label="呼叫紀錄">
          <thead>
            <tr>
              <Th>時間</Th>
              <Th>金鑰</Th>
              <Th>方法</Th>
              <Th>路徑</Th>
              <Th>狀態</Th>
              <Th numeric>耗時（ms）</Th>
              <Th>來源 IP</Th>
              <Th>Request ID</Th>
            </tr>
          </thead>
          <tbody>
            {state.data.items.map((call) => (
              <Tr key={call.id}>
                <Td className="data whitespace-nowrap">{formatDateTime(call.occurred_at)}</Td>
                <Td>
                  {call.key.name}
                  <span className="data ml-1 text-ink-3">{call.key.key_prefix}</span>
                </Td>
                <Td className="data">{call.method}</Td>
                <Td className="data break-all">{call.path}</Td>
                <Td>
                  <Pill tone={statusTone(call.status)}>{call.status}</Pill>
                </Td>
                <Td numeric>{call.duration_ms}</Td>
                <Td className="data">{call.source_ip ?? DASH}</Td>
                <Td className="data">{call.request_id ?? DASH}</Td>
              </Tr>
            ))}
          </tbody>
        </Table>
        <Pager page={page} pageSize={PAGE_SIZE} total={total} onPage={setPage} />
      </>
    );
  }

  return (
    <Copy paper="white" aria-label="呼叫紀錄區" className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <h2 className="mr-auto">呼叫紀錄</h2>
        <div>
          <Label htmlFor={keyFilterId}>金鑰</Label>
          <Select
            id={keyFilterId}
            value={keyId}
            onChange={(event) => {
              setKeyId(event.target.value);
              setPage(1);
            }}
          >
            <option value="">全部</option>
            {keys.map((key) => (
              <option key={key.id} value={key.id}>
                {key.name}（{key.key_prefix}）
              </option>
            ))}
          </Select>
        </div>
        <div>
          <Label htmlFor={statusFilterId}>狀態</Label>
          <Select
            id={statusFilterId}
            value={statusClass}
            onChange={(event) => {
              setStatusClass(event.target.value as typeof statusClass);
              setPage(1);
            }}
          >
            {STATUS_CLASSES.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </Select>
        </div>
        <Button variant="secondary" onClick={loader.reload}>
          重新整理
        </Button>
      </div>
      <div className={cn(state.status === "loading" && "opacity-70")}>{body}</div>
    </Copy>
  );
}
