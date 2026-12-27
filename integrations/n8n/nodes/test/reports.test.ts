// 排程寄送報表（P6-e #66）：外部連線節點的「匯出應用報表」、送 Email 的附件、收件人的應用角色規則。
import { JbOneExternalCall } from '../nodes/JbOneExternalCall/JbOneExternalCall.node';
import { JbOneRecipients } from '../nodes/JbOneRecipients/JbOneRecipients.node';
import { JbOneSendEmail, toAttachmentIds } from '../nodes/JbOneSendEmail/JbOneSendEmail.node';
import { EVENT_ID, PROJECT_ID, SECRET, expectInternalSigned, fakeExecCtx, ok } from './helpers';

const base = { baseUrl: 'http://api:8000', internalSecret: SECRET };
const exec = (Node: any, ctx: any) => new Node().execute.call(ctx);
const recipientItem = (userId: string) => ({
  recipient: { user_id: userId, display_name: userId, email: `${userId}@x.y`, channels: ['email'] },
  payload: { p: 1 },
  event_id: EVENT_ID,
  event_type: 'schedule.tick',
  project_id: PROJECT_ID,
  flow_id: 'f1',
});

describe('JbOneExternalCall 匯出應用報表', () => {
  const params = {
    ...base,
    operation: 'reportExport',
    applicationCode: 'it_request',
    appEnvironment: 'production',
    report: 'requests_by_department',
    format: 'xlsx',
    range: 'last_month',
    departmentId: '',
    userId: 'u1',
    projectId: PROJECT_ID,
  };

  it('以收件人身分呼叫平台匯出端點，輸出帶附件 ID', async () => {
    const data = {
      skipped: false,
      attachment: { id: 'a'.repeat(32), filename: 'r.xlsx', content_type: 'x', size: 10 },
      rows: 3,
      truncated: false,
    };
    const { ctx, requests } = fakeExecCtx({
      params,
      items: [recipientItem('u1')],
      responder: () => ok(data),
    });
    const [out] = await exec(JbOneExternalCall, ctx);
    const path = '/api/v1/automation/reports/export';
    expect(requests[0].url).toBe('http://api:8000' + path);
    expectInternalSigned(requests[0], SECRET, path);
    expect(JSON.parse(requests[0].body)).toEqual({
      project_id: PROJECT_ID,
      application_code: 'it_request',
      environment: 'production',
      report: 'requests_by_department',
      format: 'xlsx',
      user_id: 'u1',
      range: 'last_month',
      flow_id: 'f1',
      event_id: EVENT_ID,
    });
    expect(out).toHaveLength(1);
    expect(out[0].json).toMatchObject({
      recipient: { user_id: 'u1' },
      attachments: ['a'.repeat(32)],
      report_export: data,
    });
  });

  it('看不到報表的收件人（skipped）不輸出；部門與預設區間', async () => {
    const { ctx, requests } = fakeExecCtx({
      params: { ...params, range: '', departmentId: 'd1' },
      items: [recipientItem('u1')],
      responder: () => ok({ skipped: true, reason: 'no_access' }),
    });
    const [out] = await exec(JbOneExternalCall, ctx);
    const body = JSON.parse(requests[0].body);
    expect(body).not.toHaveProperty('range');
    expect(body.department_id).toBe('d1');
    expect(out).toEqual([]);
  });

  it('沒有使用者 ID 時丟錯、不送請求', async () => {
    const { ctx, requests } = fakeExecCtx({ params: { ...params, userId: '' }, items: [{}] });
    await expect(exec(JbOneExternalCall, ctx)).rejects.toThrow('使用者 ID');
    expect(requests).toHaveLength(0);
  });

  it('沒有 operation 參數的舊流程仍是呼叫外部連線', async () => {
    const { ctx, requests } = fakeExecCtx({
      params: { ...base, connectionId: 'c', method: 'GET', path: '/', query: '{}', body: '', projectId: PROJECT_ID },
      items: [{}],
      responder: () => ok({}),
    });
    await exec(JbOneExternalCall, ctx);
    expect(requests[0].url).toBe('http://api:8000/api/v1/integrations/connections/c/invoke');
  });
});

describe('JbOneSendEmail 報表附件', () => {
  it('附件 ID 帶進 send 請求', async () => {
    const rendered = { channel: 'email', subject: 's', text: 't' };
    const { ctx, requests } = fakeExecCtx({
      params: { ...base, connectionId: 'c1', attachments: ['a'.repeat(32)] },
      items: [recipientItem('u1')],
      responder: (o) => (o.url.endsWith('/render') ? ok(rendered) : ok({ sent: 1, failed: 0 })),
    });
    await exec(JbOneSendEmail, ctx);
    expect(JSON.parse(requests[1].body).attachments).toEqual(['a'.repeat(32)]);
  });

  it('沒有附件時不帶 attachments', async () => {
    const { ctx, requests } = fakeExecCtx({
      params: { ...base, connectionId: 'c1', attachments: '' },
      items: [recipientItem('u1')],
      responder: (o) => (o.url.endsWith('/render') ? ok({}) : ok({ sent: 1, failed: 0 })),
    });
    await exec(JbOneSendEmail, ctx);
    expect(JSON.parse(requests[1].body)).not.toHaveProperty('attachments');
  });

  it('附件參數接受陣列或逗號分隔字串', () => {
    expect(toAttachmentIds(['a', ' b ', ''])).toEqual(['a', 'b']);
    expect(toAttachmentIds('a, b,,')).toEqual(['a', 'b']);
    expect(toAttachmentIds(undefined)).toEqual([]);
  });
});

describe('JbOneRecipients 應用角色', () => {
  it('app_role 規則轉成平台格式', async () => {
    const { ctx, requests } = fakeExecCtx({
      params: {
        ...base,
        channels: ['email'],
        rules: {
          rule: [
            { type: 'app_role', applicationCode: ' it_request ', roleCode: 'manager', appEnvironment: 'production' },
            { type: 'app_role', applicationCode: 'it_request', roleCode: 'it_staff', appEnvironment: 'test' },
          ],
        },
      },
      items: [{ event_id: EVENT_ID, event_type: 'schedule.tick', project_id: PROJECT_ID, data: { flow_id: 'f1' } }],
      responder: () => ok({ recipients: [], skipped: [] }),
    });
    const [out] = await exec(JbOneRecipients, ctx);
    expect(JSON.parse(requests[0].body).rules).toEqual([
      { type: 'app_role', application_code: 'it_request', role_code: 'manager', environment: 'production' },
      { type: 'app_role', application_code: 'it_request', role_code: 'it_staff', environment: 'test' },
    ]);
    expect(out).toEqual([]);
  });
});
