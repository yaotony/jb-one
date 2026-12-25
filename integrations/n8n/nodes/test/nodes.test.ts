import { JbOneEventTrigger } from '../nodes/JbOneEventTrigger/JbOneEventTrigger.node';
import { JbOneExternalCall } from '../nodes/JbOneExternalCall/JbOneExternalCall.node';
import { JbOneRecipients } from '../nodes/JbOneRecipients/JbOneRecipients.node';
import { JbOneReportRun } from '../nodes/JbOneReportRun/JbOneReportRun.node';
import { JbOneSendEmail } from '../nodes/JbOneSendEmail/JbOneSendEmail.node';
import { JbOneSendTeams } from '../nodes/JbOneSendTeams/JbOneSendTeams.node';
import {
  EVENT_ID,
  PROJECT_ID,
  SECRET,
  expectInternalSigned,
  fakeExecCtx,
  hmacHex,
  ok,
} from './helpers';

const base = { baseUrl: 'http://api:8000', internalSecret: SECRET };
const exec = (Node: any, ctx: any) => new Node().execute.call(ctx);

describe('節點 description', () => {
  it.each([
    [JbOneEventTrigger, 'jbOneEventTrigger'],
    [JbOneRecipients, 'jbOneRecipients'],
    [JbOneSendEmail, 'jbOneSendEmail'],
    [JbOneSendTeams, 'jbOneSendTeams'],
    [JbOneExternalCall, 'jbOneExternalCall'],
    [JbOneReportRun, 'jbOneReportRun'],
  ])('%p name', (Node: any, name) => {
    expect(new Node().description.name).toBe(name);
    expect(new Node().description.icon).toBe('file:jbOne.svg');
  });
});

describe('JbOneRecipients', () => {
  const event = {
    event_id: EVENT_ID,
    event_type: 'specification.confirmed',
    project_id: PROJECT_ID,
    data: { flow_id: 'f1' },
  };
  const params = {
    ...base,
    channels: ['email', 'teams'],
    rules: {
      rule: [
        { type: 'applicant' },
        { type: 'role', roleCode: 'project:owner' },
        { type: 'users', userIds: 'u1, u2 ,,u3' },
      ],
    },
  };
  const resolved = {
    recipients: [
      {
        user_id: 'u1',
        display_name: 'A',
        email: 'a@x.y',
        channels: ['email'],
        visibility: 'full',
        payload: { p: 1 },
      },
      {
        user_id: 'u2',
        display_name: 'B',
        email: 'b@x.y',
        channels: ['email', 'teams'],
        visibility: 'limited',
        payload: { p: 2 },
      },
    ],
    skipped: [],
  };

  it('送出簽章請求並每位收件人輸出一個 item', async () => {
    const { ctx, requests } = fakeExecCtx({
      params,
      items: [event],
      responder: () => ok(resolved),
    });
    const [out] = await exec(JbOneRecipients, ctx);
    const path = '/api/v1/automation/recipients/resolve';
    expect(requests).toHaveLength(1);
    expect(requests[0].method).toBe('POST');
    expect(requests[0].url).toBe('http://api:8000' + path);
    expectInternalSigned(requests[0], SECRET, path);
    expect(JSON.parse(requests[0].body)).toEqual({
      project_id: PROJECT_ID,
      event,
      rules: [
        { type: 'applicant' },
        { type: 'role', role_code: 'project:owner' },
        { type: 'users', user_ids: ['u1', 'u2', 'u3'] },
      ],
      channels: ['email', 'teams'],
    });
    expect(out).toHaveLength(2);
    expect(out[1].json).toEqual({
      recipient: {
        user_id: 'u2',
        display_name: 'B',
        email: 'b@x.y',
        channels: ['email', 'teams'],
        visibility: 'limited',
      },
      payload: { p: 2 },
      event_id: EVENT_ID,
      event_type: 'specification.confirmed',
      project_id: PROJECT_ID,
      flow_id: 'f1',
    });
  });

  it('item 是 {event: ...} 形狀也可以；沒有收件人輸出 0 個 item', async () => {
    const { ctx } = fakeExecCtx({
      params,
      items: [{ event }],
      responder: () => ok({ recipients: [], skipped: [] }),
    });
    const [out] = await exec(JbOneRecipients, ctx);
    expect(out).toHaveLength(0);
  });

  it('沒有 project_id 丟錯', async () => {
    const { ctx, requests } = fakeExecCtx({ params, items: [{ event_id: EVENT_ID }] });
    await expect(exec(JbOneRecipients, ctx)).rejects.toThrow('project_id');
    expect(requests).toHaveLength(0);
  });

  it('secret 是佔位字串丟錯且不送出', async () => {
    const { ctx, requests } = fakeExecCtx({
      params: { ...params, internalSecret: '__JB_ONE_INTERNAL_SECRET__' },
      items: [event],
    });
    await expect(exec(JbOneRecipients, ctx)).rejects.toThrow('佔位字串');
    expect(requests).toHaveLength(0);
  });

  it('非 2xx 丟錯，訊息含狀態與平台訊息', async () => {
    const { ctx } = fakeExecCtx({
      params,
      items: [event],
      responder: () => ({
        statusCode: 501,
        body: { success: false, error: { code: 'NOT_IMPLEMENTED', message: '目前簽核人 Phase 3 起提供' } },
      }),
    });
    await expect(exec(JbOneRecipients, ctx)).rejects.toThrow(/501.*目前簽核人/);
  });
});

describe('JbOneSendEmail', () => {
  const item = (channels: string[]) => ({
    recipient: { user_id: 'u1', display_name: 'A', email: 'a@x.y', channels, visibility: 'full' },
    payload: { p: 1 },
    event_id: EVENT_ID,
    event_type: 'specification.confirmed',
    project_id: PROJECT_ID,
    flow_id: 'f1',
  });
  const params = { ...base, connectionId: 'c1' };

  it('channel 關閉：skipped 且不送請求', async () => {
    const { ctx, requests } = fakeExecCtx({ params, items: [item(['teams'])] });
    const [out] = await exec(JbOneSendEmail, ctx);
    expect(requests).toHaveLength(0);
    expect(out[0].json).toMatchObject({ skipped: true, reason: 'channel_disabled' });
  });

  it('先 render 再 send，body 正確', async () => {
    const rendered = { channel: 'email', subject: 's', html: '<p>h</p>', text: 't' };
    const sent = { deliveries: [], sent: 1, failed: 0, skipped: 0 };
    const { ctx, requests } = fakeExecCtx({
      params,
      items: [item(['email'])],
      responder: (o) => (o.url.endsWith('/render') ? ok(rendered) : ok(sent)),
    });
    const [out] = await exec(JbOneSendEmail, ctx);
    expect(requests.map((r) => r.url)).toEqual([
      'http://api:8000/api/v1/notifications/render',
      'http://api:8000/api/v1/notifications/send',
    ]);
    expectInternalSigned(requests[0], SECRET, '/api/v1/notifications/render');
    expectInternalSigned(requests[1], SECRET, '/api/v1/notifications/send');
    const i = item(['email']);
    expect(JSON.parse(requests[0].body)).toEqual({
      channel: 'email',
      event: i.payload,
      recipient: i.recipient,
    });
    expect(JSON.parse(requests[1].body)).toEqual({
      channel: 'email',
      connection_id: 'c1',
      project_id: PROJECT_ID,
      event_id: EVENT_ID,
      event_type: 'specification.confirmed',
      flow_id: 'f1',
      recipients: [i.recipient],
      rendered,
    });
    expect(out[0].json).toMatchObject({ delivery: sent });
  });

  it('send failed>0 丟錯', async () => {
    const { ctx } = fakeExecCtx({
      params,
      items: [item(['email'])],
      responder: (o) =>
        o.url.endsWith('/render')
          ? ok({ channel: 'email' })
          : ok({ deliveries: [{ status: 'failed', error: 'smtp 拒絕' }], sent: 0, failed: 1, skipped: 0 }),
    });
    await expect(exec(JbOneSendEmail, ctx)).rejects.toThrow('smtp 拒絕');
  });
});

describe('JbOneSendTeams', () => {
  const item = (name: string, visibility: string, channels = ['teams']) => ({
    recipient: { user_id: name, display_name: name, channels, visibility },
    payload: { who: name },
    event_id: EVENT_ID,
    event_type: 'agent_task.failed',
    project_id: PROJECT_ID,
    flow_id: 'f1',
  });
  const params = { ...base, connectionId: 'c2' };
  const responder = (o: any) =>
    o.url.endsWith('/render')
      ? ok({ channel: 'teams', card: {}, text: 't' })
      : ok({ deliveries: [], sent: 1, failed: 0, skipped: 0 });

  it('整批只 render 與 send 一次；全部 full 用第一個 payload', async () => {
    const { ctx, requests } = fakeExecCtx({
      params,
      items: [item('A', 'full'), item('B', 'full'), item('C', 'full', ['email'])],
      responder,
    });
    const [out] = await exec(JbOneSendTeams, ctx);
    expect(requests).toHaveLength(2);
    const render = JSON.parse(requests[0].body);
    expect(render.event).toEqual({ who: 'A' });
    expect(render.recipient).toEqual({ display_name: 'A、B' });
    const send = JSON.parse(requests[1].body);
    expect(send.recipients.map((r: any) => r.user_id)).toEqual(['A', 'B']);
    expect(out).toHaveLength(1);
    expect(out[0].json).toMatchObject({ recipients_count: 2 });
  });

  it('有 limited 收件人時用 limited payload', async () => {
    const { ctx, requests } = fakeExecCtx({
      params,
      items: [item('A', 'full'), item('B', 'limited'), item('C', 'limited')],
      responder,
    });
    await exec(JbOneSendTeams, ctx);
    expect(JSON.parse(requests[0].body).event).toEqual({ who: 'B' });
  });

  it('沒有 teams 收件人：no_recipient 且不送請求', async () => {
    const { ctx, requests } = fakeExecCtx({ params, items: [item('A', 'full', ['email'])] });
    const [out] = await exec(JbOneSendTeams, ctx);
    expect(requests).toHaveLength(0);
    expect(out[0].json).toEqual({ skipped: true, reason: 'no_recipient' });
  });

  it('failed>0 丟錯', async () => {
    const { ctx } = fakeExecCtx({
      params,
      items: [item('A', 'full')],
      responder: (o) =>
        o.url.endsWith('/render')
          ? ok({ channel: 'teams' })
          : ok({ deliveries: [{ status: 'failed', error: 'webhook 410' }], sent: 0, failed: 1, skipped: 0 }),
    });
    await expect(exec(JbOneSendTeams, ctx)).rejects.toThrow('webhook 410');
  });
});

describe('JbOneExternalCall', () => {
  it('呼叫 invoke 端點，body 正確', async () => {
    const data = { status_code: 200, ok: true, content_type: 'application/json', body: { a: 1 }, truncated: false };
    const { ctx, requests } = fakeExecCtx({
      params: {
        ...base,
        connectionId: 'conn-1',
        method: 'POST',
        path: '/v1/items',
        query: '{"k":"v"}',
        body: '{"x":1}',
        projectId: PROJECT_ID,
      },
      items: [{ event_id: EVENT_ID, flow_id: 'f1', project_id: PROJECT_ID }],
      responder: () => ok(data),
    });
    const [out] = await exec(JbOneExternalCall, ctx);
    const path = '/api/v1/integrations/connections/conn-1/invoke';
    expect(requests[0].url).toBe('http://api:8000' + path);
    expectInternalSigned(requests[0], SECRET, path);
    expect(JSON.parse(requests[0].body)).toEqual({
      project_id: PROJECT_ID,
      method: 'POST',
      path: '/v1/items',
      query: { k: 'v' },
      flow_id: 'f1',
      event_id: EVENT_ID,
      body: { x: 1 },
    });
    expect(out[0].json).toEqual(data);
  });

  it('body 留空時不帶 body；query 不是 JSON 丟錯', async () => {
    const params = {
      ...base,
      connectionId: 'c',
      method: 'GET',
      path: '/',
      query: '{}',
      body: '',
      projectId: PROJECT_ID,
    };
    const a = fakeExecCtx({ params, items: [{}], responder: () => ok({}) });
    await exec(JbOneExternalCall, a.ctx);
    expect(JSON.parse(a.requests[0].body)).not.toHaveProperty('body');
    const b = fakeExecCtx({ params: { ...params, query: 'x' }, items: [{}] });
    await expect(exec(JbOneExternalCall, b.ctx)).rejects.toThrow('查詢參數');
  });
});

describe('JbOneReportRun', () => {
  const params = {
    status: 'failed',
    error: 'boom',
    secret: SECRET,
    flowId: '__JB_ONE_FLOW_ID__',
    eventId: EVENT_ID,
    baseUrl: 'http://api:8000',
  };

  it('webhook 簽章、帶 execution id、只送一次、items 原樣往下傳', async () => {
    const items = [{ event_id: EVENT_ID, n: 1 }, { event_id: EVENT_ID, n: 2 }];
    const { ctx, requests } = fakeExecCtx({
      params,
      items,
      executionId: '4242',
      responder: () => ok({}),
    });
    const [out] = await exec(JbOneReportRun, ctx);
    expect(requests).toHaveLength(1);
    const req = requests[0];
    expect(req.url).toBe('http://api:8000/api/v1/automation/runs/report');
    const ts = req.headers['X-JB-Timestamp'];
    expect(req.headers['X-JB-Signature']).toBe('sha256=' + hmacHex(SECRET, `${ts}.${req.body}`));
    expect(req.headers).not.toHaveProperty('X-JB-Internal-Signature');
    expect(JSON.parse(req.body)).toEqual({
      flow_id: '__JB_ONE_FLOW_ID__',
      event_id: EVENT_ID,
      n8n_execution_id: '4242',
      status: 'failed',
      error: 'boom',
    });
    expect(out.map((i: any) => i.json)).toEqual(items);
  });

  it('succeeded 不帶 error；event_id 空字串送 null；secret 佔位丟錯', async () => {
    const a = fakeExecCtx({
      params: { ...params, status: 'succeeded', eventId: '' },
      items: [{}],
      responder: () => ok({}),
    });
    await exec(JbOneReportRun, a.ctx);
    const body = JSON.parse(a.requests[0].body);
    expect(body.event_id).toBeNull();
    expect(body).not.toHaveProperty('error');
    const b = fakeExecCtx({
      params: { ...params, secret: '__JB_ONE_WEBHOOK_SECRET__' },
      items: [{}],
    });
    await expect(exec(JbOneReportRun, b.ctx)).rejects.toThrow('佔位字串');
    expect(b.requests).toHaveLength(0);
  });
});
