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

export class JbOneExternalCall implements INodeType {
  description: INodeTypeDescription = {
    displayName: '呼叫外部連線',
    name: 'jbOneExternalCall',
    icon: ICON,
    group: ['transform'],
    version: 1,
    subtitle: '={{$parameter["method"] + " " + $parameter["path"]}}',
    description:
      '由平台代為呼叫外部連線（憑證不進 n8n，由平台保管並代為呼叫；資料庫類型連線不支援）',
    defaults: { name: '呼叫外部連線' },
    inputs: ['main'],
    outputs: ['main'],
    properties: [
      {
        displayName: '連線 ID',
        name: 'connectionId',
        type: 'string',
        required: true,
        default: '',
        description: '平台「外部連線」的 ID。憑證不進 n8n，由平台代為呼叫；不支援資料庫、SMTP、Teams Webhook 類型',
      },
      {
        displayName: '方法',
        name: 'method',
        type: 'options',
        default: 'GET',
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
      },
      {
        displayName: '查詢參數（JSON）',
        name: 'query',
        type: 'string',
        default: '{}',
      },
      {
        displayName: '請求內容（JSON）',
        name: 'body',
        type: 'string',
        default: '',
        description: '可留空',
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
