import type {
  IDataObject,
  IExecuteFunctions,
  INodeExecutionData,
  INodeType,
  INodeTypeDescription,
} from 'n8n-workflow';
import { COMMON_PLATFORM_PROPERTIES, ICON, callPlatform } from '../shared';

const parseJson = (text: string, label: string): unknown => {
  try {
    return JSON.parse(text);
  } catch {
    throw new Error(`${label} 不是合法的 JSON`);
  }
};

/**
 * 「匯出應用報表」：平台以 `userId`（預設是收件人）的身分匯出報表並暫存成附件。
 * 這位使用者看不到報表時平台回 `skipped`，節點不輸出這個 item（不會寄信給他）。
 * 輸出＝輸入 item 加上 `attachments: [附件 ID]` 與 `report_export`（平台回應），給「送 Email」用。
 */
async function exportReport(
  ctx: IExecuteFunctions,
  i: number,
  json: any,
): Promise<INodeExecutionData | null> {
  const param = (name: string, fallback: unknown = '') =>
    String(ctx.getNodeParameter(name, i, fallback) ?? '').trim();
  const request: Record<string, unknown> = {
    project_id: param('projectId'),
    application_code: param('applicationCode'),
    environment: param('appEnvironment', 'production') || 'production',
    report: param('report'),
    format: param('format', 'xlsx') || 'xlsx',
    user_id: param('userId'),
    flow_id: json.flow_id ?? null,
    event_id: json.event_id ?? null,
  };
  if (!request.user_id) throw new Error('沒有檢視者的使用者 ID（請接在「收件人解析」後面）');
  const range = param('range');
  if (range) request.range = range;
  const departmentId = param('departmentId');
  if (departmentId) request.department_id = departmentId;

  const data = await callPlatform(ctx, {
    baseUrl: ctx.getNodeParameter('baseUrl', i) as string,
    secret: ctx.getNodeParameter('internalSecret', i) as string,
    path: '/api/v1/automation/reports/export',
    body: request,
  });
  if (data?.skipped) return null;
  return {
    json: {
      ...json,
      attachments: data?.attachment?.id ? [data.attachment.id] : [],
      report_export: data,
    } as IDataObject,
  };
}

const INVOKE = { show: { operation: ['invoke'] } };
const REPORT = { show: { operation: ['reportExport'] } };

export class JbOneExternalCall implements INodeType {
  description: INodeTypeDescription = {
    displayName: '呼叫外部連線',
    name: 'jbOneExternalCall',
    icon: ICON,
    group: ['transform'],
    version: 1,
    subtitle:
      '={{$parameter["operation"] === "reportExport" ? "匯出報表 " + $parameter["report"] : $parameter["method"] + " " + $parameter["path"]}}',
    description:
      '由平台代為呼叫外部連線（憑證不進 n8n，由平台保管並代為呼叫；資料庫類型連線不支援），或由平台代為匯出應用報表',
    defaults: { name: '呼叫外部連線' },
    inputs: ['main'],
    outputs: ['main'],
    properties: [
      {
        displayName: '操作',
        name: 'operation',
        type: 'options',
        noDataExpression: true,
        default: 'invoke',
        options: [
          { name: '呼叫外部連線', value: 'invoke' },
          {
            name: '匯出應用報表',
            value: 'reportExport',
            description: '平台以收件人本人的權限匯出報表，產生 Email 附件',
          },
        ],
      },
      {
        displayName: '連線 ID',
        name: 'connectionId',
        type: 'string',
        required: true,
        default: '',
        description: '平台「外部連線」的 ID。憑證不進 n8n，由平台代為呼叫；不支援資料庫、SMTP、Teams Webhook 類型',
        displayOptions: INVOKE,
      },
      {
        displayName: '方法',
        name: 'method',
        type: 'options',
        default: 'GET',
        displayOptions: INVOKE,
        options: [
          { name: 'GET', value: 'GET' },
          { name: 'POST', value: 'POST' },
          { name: 'PUT', value: 'PUT' },
          { name: 'PATCH', value: 'PATCH' },
          { name: 'DELETE', value: 'DELETE' },
        ],
      },
      {
        displayName: '路徑',
        name: 'path',
        type: 'string',
        default: '/',
        description: '相對於連線位址的路徑，例如 /v1/items',
        displayOptions: INVOKE,
      },
      {
        displayName: '查詢參數（JSON）',
        name: 'query',
        type: 'string',
        default: '{}',
        displayOptions: INVOKE,
      },
      {
        displayName: '請求內容（JSON）',
        name: 'body',
        type: 'string',
        default: '',
        description: '可留空',
        displayOptions: INVOKE,
      },
      {
        displayName: '應用代碼',
        name: 'applicationCode',
        type: 'string',
        required: true,
        default: '',
        description: '這個 Project 的應用代碼',
        displayOptions: REPORT,
      },
      {
        displayName: '應用環境',
        name: 'appEnvironment',
        type: 'options',
        default: 'production',
        options: [
          { name: '正式環境', value: 'production' },
          { name: '測試環境', value: 'test' },
        ],
        displayOptions: REPORT,
      },
      {
        displayName: '報表代碼',
        name: 'report',
        type: 'string',
        required: true,
        default: '',
        description: 'DSL reports 的代碼',
        displayOptions: REPORT,
      },
      {
        displayName: '格式',
        name: 'format',
        type: 'options',
        default: 'xlsx',
        options: [
          { name: 'Excel（xlsx）', value: 'xlsx' },
          { name: 'PDF', value: 'pdf' },
        ],
        displayOptions: REPORT,
      },
      {
        displayName: '日期區間',
        name: 'range',
        type: 'options',
        default: '',
        options: [
          { name: '報表預設', value: '' },
          { name: '上個月', value: 'last_month' },
          { name: '上週', value: 'last_week' },
          { name: '去年', value: 'last_year' },
          { name: '本月', value: 'this_month' },
          { name: '本週', value: 'this_week' },
          { name: '今年', value: 'this_year' },
          { name: '今天', value: 'today' },
          { name: '最近 7 天', value: 'last_7_days' },
          { name: '最近 30 天', value: 'last_30_days' },
          { name: '不限日期', value: 'all' },
        ],
        description: '以 Asia/Taipei 的日曆計算；報表沒有日期參數時請選「報表預設」',
        displayOptions: REPORT,
      },
      {
        displayName: '部門 ID',
        name: 'departmentId',
        type: 'string',
        default: '',
        description: '只看這個部門（含下層部門）；留空＝不限（仍受收件人自己的資料列範圍限制）',
        displayOptions: REPORT,
      },
      {
        displayName: '檢視者（使用者 ID）',
        name: 'userId',
        type: 'string',
        default: '={{ $json.recipient.user_id }}',
        description:
          '以這位使用者的權限匯出；預設是「收件人解析」輸出的收件人。附件只能寄給這位使用者本人',
        displayOptions: REPORT,
      },
      {
        displayName: 'Project ID',
        name: 'projectId',
        type: 'string',
        default: '={{ $json.project_id }}',
      },
      ...COMMON_PLATFORM_PROPERTIES,
    ],
  };

  async execute(this: IExecuteFunctions): Promise<INodeExecutionData[][]> {
    const items = this.getInputData();
    const out: INodeExecutionData[] = [];
    for (let i = 0; i < items.length; i++) {
      const json = items[i].json as any;
      const operation = this.getNodeParameter('operation', i, 'invoke') as string;
      if (operation === 'reportExport') {
        const exported = await exportReport(this, i, json);
        if (exported) out.push(exported);
        continue;
      }
      const connectionId = this.getNodeParameter('connectionId', i) as string;
      const bodyText = (this.getNodeParameter('body', i, '') as string).trim();
      const queryText = (this.getNodeParameter('query', i, '{}') as string).trim() || '{}';
      const request: Record<string, unknown> = {
        project_id: this.getNodeParameter('projectId', i) as string,
        method: this.getNodeParameter('method', i) as string,
        path: this.getNodeParameter('path', i) as string,
        query: parseJson(queryText, '查詢參數'),
        flow_id: json.flow_id ?? null,
        event_id: json.event_id ?? null,
      };
      if (bodyText) request.body = parseJson(bodyText, '請求內容');

      const data = await callPlatform(this, {
        baseUrl: this.getNodeParameter('baseUrl', i) as string,
        secret: this.getNodeParameter('internalSecret', i) as string,
        path: `/api/v1/integrations/connections/${encodeURIComponent(connectionId)}/invoke`,
        body: request,
      });
      out.push({ json: { ...data } as IDataObject });
    }
    return [out];
  }
}
