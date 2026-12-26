import type {
  IExecuteFunctions,
  INodeExecutionData,
  INodeType,
  INodeTypeDescription,
} from 'n8n-workflow';
import { DEFAULT_BASE_URL, ICON, callPlatformWebhookSigned } from '../shared';

export class JbOneReportRun implements INodeType {
  description: INodeTypeDescription = {
    displayName: '回報執行結果',
    name: 'jbOneReportRun',
    icon: ICON,
    group: ['output'],
    version: 1,
    subtitle: '={{$parameter["status"]}}',
    description: '把這次流程執行的結果回報給平台（只送一次，輸入項目原樣往下傳）',
    defaults: { name: '回報執行結果' },
    inputs: ['main'],
    outputs: ['main'],
    properties: [
      {
        displayName: '狀態',
        name: 'status',
        type: 'options',
        default: 'succeeded',
        options: [
          { name: '成功', value: 'succeeded' },
          { name: '失敗', value: 'failed' },
          { name: '執行中', value: 'running' },
        ],
      },
      {
        displayName: '錯誤訊息',
        name: 'error',
        type: 'string',
        default: '',
        displayOptions: { show: { status: ['failed'] } },
      },
      {
        displayName: 'Webhook 金鑰',
        name: 'secret',
        type: 'string',
        typeOptions: { password: true },
        default: '__JB_ONE_WEBHOOK_SECRET__',
        description: '平台啟用流程時會自動替換，請勿手動修改',
      },
      {
        displayName: '流程 ID',
        name: 'flowId',
        type: 'string',
        default: '__JB_ONE_FLOW_ID__',
        description: '平台啟用流程時會自動替換',
      },
      {
        displayName: '事件 ID',
        name: 'eventId',
        type: 'string',
        default: '={{ $json.event_id }}',
      },
      {
        displayName: '平台位址',
        name: 'baseUrl',
        type: 'string',
        default: DEFAULT_BASE_URL,
      },
    ],
  };

  async execute(this: IExecuteFunctions): Promise<INodeExecutionData[][]> {
    const items = this.getInputData();
    // 只用第一個項目的值回報一次；輸入項目原樣往下傳，不加任何欄位。
    const status = this.getNodeParameter('status', 0) as string;
    const eventId = String(this.getNodeParameter('eventId', 0, '') ?? '');
    const body: Record<string, unknown> = {
      flow_id: this.getNodeParameter('flowId', 0) as string,
      event_id: eventId || null,
      n8n_execution_id: String(this.getExecutionId()),
      status,
    };
    if (status === 'failed') {
      const error = this.getNodeParameter('error', 0, '') as string;
      if (error) body.error = error;
    }
    await callPlatformWebhookSigned(this, {
      baseUrl: this.getNodeParameter('baseUrl', 0) as string,
      secret: this.getNodeParameter('secret', 0) as string,
      path: '/api/v1/automation/runs/report',
      body,
    });
    return [items];
  }
}
