// 六個節點共用的簽章與平台呼叫。只用 Node 內建 crypto，執行期零相依（n8n 的型別一律 import type）。
import { createHash, createHmac, timingSafeEqual } from 'crypto';

export const PLACEHOLDER_PREFIX = '__JB_ONE_';
export const DEFAULT_BASE_URL = 'http://api:8000';
export const TOLERANCE_SECONDS = 300;

export const isPlaceholder = (secret: string): boolean =>
  !secret || secret.startsWith(PLACEHOLDER_PREFIX);

/** 契約 A：HMAC_SHA256(secret, `${ts}.${METHOD}.${path}.${sha256hex(body)}`)，小寫 hex。 */
export function internalSign(
  secret: string,
  timestamp: string,
  method: string,
  path: string,
  body: string,
): string {
  const bodyHash = createHash('sha256').update(body, 'utf8').digest('hex');
  return createHmac('sha256', secret)
    .update(`${timestamp}.${method.toUpperCase()}.${path}.${bodyHash}`, 'utf8')
    .digest('hex');
}

/** 平台事件 webhook 簽章：`sha256=` + HMAC_SHA256(secret, `${ts}.${raw}`)。 */
export function webhookSign(secret: string, timestamp: string, raw: string | Buffer): string {
  return (
    'sha256=' +
    createHmac('sha256', secret).update(`${timestamp}.`, 'utf8').update(raw).digest('hex')
  );
}

export type VerifyResult = { ok: true } | { ok: false; reason: string };

/** 與 jb-one-event-receiver.json 的「驗章與去重」及 event_delivery.verify_signature 相同。 */
export function verifyWebhook(
  secret: string,
  timestamp: string,
  signature: string,
  raw: string | Buffer,
  nowSeconds: number = Math.floor(Date.now() / 1000),
): VerifyResult {
  if (isPlaceholder(secret)) {
    return { ok: false, reason: '流程沒有套入 secret（請重新啟用流程）' };
  }
  const sent = Number.parseInt(timestamp, 10);
  if (!Number.isFinite(sent) || Math.abs(nowSeconds - sent) > TOLERANCE_SECONDS) {
    return { ok: false, reason: 'X-JB-Timestamp 超出允許範圍' };
  }
  const expected = Buffer.from(webhookSign(secret, timestamp, raw));
  const given = Buffer.from(signature);
  if (expected.length !== given.length || !timingSafeEqual(expected, given)) {
    return { ok: false, reason: 'X-JB-Signature 不符' };
  }
  return { ok: true };
}

export interface HttpCtx {
  helpers: { httpRequest(options: any): Promise<any> };
}

export interface PlatformCall {
  baseUrl: string;
  secret: string;
  path: string;
  body: unknown;
}

const parseBody = (body: unknown): any => {
  if (typeof body === 'string') {
    try {
      return JSON.parse(body);
    } catch {
      return body;
    }
  }
  return body;
};

const joinUrl = (baseUrl: string, path: string): string => baseUrl.replace(/\/+$/, '') + path;

/** 以內部簽章呼叫平台端點，回傳回應的 data；非 2xx 丟中文錯誤。 */
export async function callPlatform(ctx: HttpCtx, call: PlatformCall): Promise<any> {
  if (isPlaceholder(call.secret)) {
    throw new Error('internalSecret 仍是佔位字串，請由平台啟用流程後再執行（不會送出請求）');
  }
  const raw = JSON.stringify(call.body);
  const timestamp = String(Math.floor(Date.now() / 1000));
  return send(ctx, call.baseUrl, call.path, raw, {
    'X-JB-Internal-Timestamp': timestamp,
    'X-JB-Internal-Signature': internalSign(call.secret, timestamp, 'POST', call.path, raw),
  });
}

/** 以事件 webhook 簽章呼叫平台（回報執行結果用，契約 C5）。 */
export async function callPlatformWebhookSigned(ctx: HttpCtx, call: PlatformCall): Promise<any> {
  if (isPlaceholder(call.secret)) {
    throw new Error('secret 仍是佔位字串，請由平台啟用流程後再執行（不會送出請求）');
  }
  const raw = JSON.stringify(call.body);
  const timestamp = String(Math.floor(Date.now() / 1000));
  return send(ctx, call.baseUrl, call.path, raw, {
    'X-JB-Timestamp': timestamp,
    'X-JB-Signature': webhookSign(call.secret, timestamp, raw),
  });
}

async function send(
  ctx: HttpCtx,
  baseUrl: string,
  path: string,
  raw: string,
  signHeaders: Record<string, string>,
): Promise<any> {
  const response = await ctx.helpers.httpRequest({
    method: 'POST',
    url: joinUrl(baseUrl, path),
    headers: { 'Content-Type': 'application/json', ...signHeaders },
    body: raw, // 送原字串，簽章才會與實際 bytes 一致
    json: false,
    returnFullResponse: true,
    ignoreHttpStatusErrors: true,
  });
  const status: number = response?.statusCode ?? 0;
  const parsed = parseBody(response?.body);
  if (status < 200 || status >= 300) {
    const message = parsed?.error?.message ?? (typeof parsed === 'string' ? parsed : '未知錯誤');
    throw new Error(`平台回應 HTTP ${status}：${message}`);
  }
  return parsed?.data;
}

export const COMMON_PLATFORM_PROPERTIES = [
  {
    displayName: '平台位址',
    name: 'baseUrl',
    type: 'string' as const,
    default: DEFAULT_BASE_URL,
    description: 'JB-One 平台 API 位址',
  },
  {
    displayName: '內部服務金鑰',
    name: 'internalSecret',
    type: 'string' as const,
    typeOptions: { password: true },
    default: '__JB_ONE_INTERNAL_SECRET__',
    description: '平台啟用流程時會自動替換，請勿手動修改',
  },
];

export const ICON = 'file:jbOne.svg' as const;
