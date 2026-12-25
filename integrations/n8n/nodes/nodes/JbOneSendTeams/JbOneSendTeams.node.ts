import type {
  IDataObject,
  IExecuteFunctions,
  INodeExecutionData,
  INodeType,
  INodeTypeDescription,
} from 'n8n-workflow';
import { COMMON_PLATFORM_PROPERTIES, ICON, callPlatform } from '../shared';

export class JbOneSendTeams implements INodeType {
  description: INodeTypeDescription = {
    displayName: '送 Teams',
    name: 'jbOneSendTeams',
    icon: ICON,
    group: ['output'],
    version: 1,
    description: '經平台送出 Teams 頻道通知（整批只送一次，輸入為「收件人解析」的輸出）',
    defaults: { name: '送 Teams' },
    inputs: ['main'],
    outputs: ['main'],
    properties: [
      {
        displayName: 'Teams Webhook 連線 ID',
        name: 'connectionId',
        type: 'string',
        required: true,
        default: '',
        description: '平台「外部連線」中 Teams Webhook 連線的 ID；網址由平台保管，不進 n8n',
      },
      ...COMMON_PLATFORM_PROPERTIES,
    ],
  };

  async execute(this: IExecuteFunctions): Promise<INodeExecutionData[][]> {
    const items = this.getInputData();
    // Teams Incoming Webhook 是頻道，整批只送一次。
    const targets = items
      .map((it) => it.json as any)
      .filter((j) => Array.isArray(j.recipient?.channels) && j.recipient.channels.includes('teams'));
    if (targets.length === 0) {
      return [[{ json: { skipped: true, reason: 'no_recipient' } }]];
    }

    const baseUrl = this.getNodeParameter('baseUrl', 0) as string;
    const secret = this.getNodeParameter('internalSecret', 0) as string;
    const connectionId = this.getNodeParameter('connectionId', 0) as string;

    // 頻道裡的人不一定都看得到 Project：全部都是 full 才用完整內容，否則用第一個 limited 收件人的內容。
    const limited = targets.find((j) => j.recipient.visibility !== 'full');
    const basis = limited ?? targets[0];
    const names = targets.map((j) => j.recipient.display_name).join('、');

    const rendered = await callPlatform(this, {
      baseUrl,
      secret,
      path: '/api/v1/notifications/render',
      body: { channel: 'teams', event: basis.payload, recipient: { display_name: names } },
    });
    const delivery = await callPlatform(this, {
      baseUrl,
      secret,
      path: '/api/v1/notifications/send',
      body: {
        channel: 'teams',
        connection_id: connectionId,
        project_id: basis.project_id,
        event_id: basis.event_id,
        event_type: basis.event_type,
        flow_id: basis.flow_id ?? null,
        recipients: targets.map((j) => j.recipient),
        rendered,
      },
    });
    if ((delivery?.failed ?? 0) > 0) {
      const detail = (delivery.deliveries ?? [])
        .filter((d: any) => d.status === 'failed')
        .map((d: any) => d.error)
        .filter(Boolean)
        .join('；');
      throw new Error(`Teams 送出失敗${detail ? '：' + detail : ''}`);
    }
    return [[{ json: { delivery, recipients_count: targets.length } as IDataObject }]];
  }
}
