import { createHash, createHmac } from 'crypto';

export const SECRET = 's'.repeat(32);
export const PROJECT_ID = '11111111-1111-1111-1111-111111111111';
export const EVENT_ID = '00000000-0000-0000-0000-0000000000aa';

export interface Recorded {
  options: any;
}

export type Responder = (options: any) => { statusCode: number; body: unknown };

/** 假的 n8n execute context：參數、輸入項目、httpRequest 紀錄。 */
export function fakeExecCtx(opts: {
  params: Record<string, unknown>;
  items: any[];
  responder?: Responder;
  executionId?: string;
}) {
  const requests: any[] = [];
  const responder: Responder =
    opts.responder ?? (() => ({ statusCode: 200, body: { success: true, data: {} } }));
  const ctx: any = {
    getInputData: () => opts.items.map((json) => ({ json })),
    getNodeParameter: (name: string, _i: number, fallback?: unknown) =>
      name in opts.params ? opts.params[name] : fallback,
    getExecutionId: () => opts.executionId ?? '777',
    helpers: {
      httpRequest: async (options: any) => {
        requests.push(options);
        const r = responder(options);
        return { statusCode: r.statusCode, body: r.body, headers: {} };
      },
    },
  };
  return { ctx, requests };
}

export function fakeWebhookCtx(opts: {
  params: Record<string, unknown>;
  headers: Record<string, string>;
  rawBody?: Buffer;
  body: unknown;
  staticData?: Record<string, unknown>;
}) {
  const responses: { status?: number; json?: unknown } = {};
  const staticData = opts.staticData ?? {};
  const res: any = {
    status(code: number) {
      responses.status = code;
      return res;
    },
    json(payload: unknown) {
      responses.json = payload;
      return res;
    },
  };
  const ctx: any = {
    getRequestObject: () => ({ rawBody: opts.rawBody }),
    getResponseObject: () => res,
    getHeaderData: () => opts.headers,
    getBodyData: () => opts.body,
    getNodeParameter: (name: string, fallback?: unknown) =>
      name in opts.params ? opts.params[name] : fallback,
    getWorkflowStaticData: () => staticData,
  };
  return { ctx, responses, staticData };
}

export const hmacHex = (secret: string, data: string): string =>
  createHmac('sha256', secret).update(data).digest('hex');
export const sha256Hex = (data: string): string => createHash('sha256').update(data).digest('hex');

export const ok = (data: unknown) => ({ statusCode: 200, body: { success: true, data, meta: {} } });

/** 獨立重算並檢查內部簽章 header。 */
export function expectInternalSigned(req: any, secret: string, path: string) {
  const ts = req.headers['X-JB-Internal-Timestamp'];
  expect(ts).toMatch(/^\d+$/);
  expect(Math.abs(Date.now() / 1000 - Number(ts))).toBeLessThan(10);
  const expected = hmacHex(secret, `${ts}.POST.${path}.${sha256Hex(req.body)}`);
  expect(req.headers['X-JB-Internal-Signature']).toBe(expected);
  expect(typeof req.body).toBe('string');
}
