import { JbOneEventTrigger } from '../nodes/JbOneEventTrigger/JbOneEventTrigger.node';
import { webhookSign } from '../nodes/shared';
import { EVENT_ID, SECRET, fakeWebhookCtx } from './helpers';

const envelope = (eventId = EVENT_ID) => ({
  schema_version: 1,
  event_id: eventId,
  event_type: 'specification.confirmed',
  project_id: '11111111-1111-1111-1111-111111111111',
  data: { flow_id: 'f1' },
});

function build(opts: {
  secret?: string;
  tsOffset?: number;
  badSig?: boolean;
  headerEventId?: string;
  useRaw?: boolean;
  staticData?: Record<string, unknown>;
  eventId?: string;
}) {
  const body = envelope(opts.eventId);
  const raw = Buffer.from(JSON.stringify(body), 'utf8');
  const ts = String(Math.floor(Date.now() / 1000) + (opts.tsOffset ?? 0));
  const sig = opts.badSig ? 'sha256=' + '0'.repeat(64) : webhookSign(SECRET, ts, raw);
  return fakeWebhookCtx({
    params: { secret: opts.secret ?? SECRET, path: 'jb-one-event' },
    headers: {
      'x-jb-timestamp': ts,
      'x-jb-signature': sig,
      'x-jb-event-id': opts.headerEventId ?? body.event_id,
    },
    rawBody: opts.useRaw === false ? undefined : raw,
    body,
    staticData: opts.staticData,
  });
}

const run = (ctx: any) => new JbOneEventTrigger().webhook.call(ctx);

describe('JbOneEventTrigger', () => {
  it('webhook 用完整路徑（平台改寫成 jb-one-flows/{flow_id} 並設 webhookId）', () => {
    const [webhook] = new JbOneEventTrigger().description.webhooks!;
    expect(webhook).toMatchObject({ httpMethod: 'POST', isFullPath: true });
  });

  it.each([true, false])('正確簽章觸發（rawBody=%s）', async (useRaw) => {
    const { ctx, staticData, responses } = build({ useRaw });
    const result = await run(ctx);
    expect(responses.status).toBeUndefined();
    expect(result.workflowData![0][0].json).toMatchObject({ event_id: EVENT_ID, flow_id: 'f1' });
    expect(result.webhookResponse).toEqual({ received: true, duplicate: false, event_id: EVENT_ID });
    expect(staticData.seenEventIds).toEqual([EVENT_ID]);
  });

  it('錯簽章 401 且不觸發', async () => {
    const { ctx, responses } = build({ badSig: true });
    const result = await run(ctx);
    expect(responses.status).toBe(401);
    expect(responses.json).toMatchObject({ error: 'invalid_signature' });
    expect(result).toEqual({ noWebhookResponse: true });
  });

  it('時間差超過 300 秒 401', async () => {
    const { ctx, responses } = build({ tsOffset: -400 });
    const result = await run(ctx);
    expect(responses.status).toBe(401);
    expect(result.workflowData).toBeUndefined();
  });

  it('secret 是佔位字串 401', async () => {
    const { ctx, responses } = build({ secret: '__JB_ONE_WEBHOOK_SECRET__' });
    const result = await run(ctx);
    expect(responses.status).toBe(401);
    expect(result.workflowData).toBeUndefined();
  });

  it('header 與 body event_id 不一致 401', async () => {
    const { ctx, responses } = build({ headerEventId: 'other' });
    const result = await run(ctx);
    expect(responses.status).toBe(401);
    expect(result.workflowData).toBeUndefined();
  });

  it('同一個 event_id 第二次 duplicate 且不觸發', async () => {
    const staticData: Record<string, unknown> = {};
    await run(build({ staticData }).ctx);
    const second = build({ staticData });
    const result = await run(second.ctx);
    expect(second.responses.status).toBe(200);
    expect(second.responses.json).toEqual({ received: true, duplicate: true, event_id: EVENT_ID });
    expect(result).toEqual({ noWebhookResponse: true });
  });

  it('seenEventIds 最多保留 1000 個', async () => {
    const staticData = { seenEventIds: Array.from({ length: 1000 }, (_, i) => `old-${i}`) };
    await run(build({ staticData }).ctx);
    expect(staticData.seenEventIds).toHaveLength(1000);
    expect(staticData.seenEventIds.at(-1)).toBe(EVENT_ID);
    expect(staticData.seenEventIds[0]).toBe('old-1');
  });
});
