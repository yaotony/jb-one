import type {
  IDataObject,
  IExecuteFunctions,
  INodeExecutionData,
  INodeType,
  INodeTypeDescription,
} from 'n8n-workflow';
import { COMMON_PLATFORM_PROPERTIES, ICON, callPlatform } from '../shared';

/** 附件參數：expression 可能回陣列，也可能是逗號分隔的字串。 */
export const toAttachmentIds = (value: unknown): string[] => {
  const items = Array.isArray(value) ? value : String(value ?? '').split(',');
  return items.map((item) => String(item ?? '').trim()).filter(Boolean);
};

export class JbOneSendEmail implements INodeType {
  description: INodeTypeDescription = {
    displayName: '送 Email',
    name: 'jbOneSendEmail',
    icon: ICON,
    group: ['output'],
    version: 1,
    description: '經平台以 SMTP 連線寄出通知信（輸入為「收件人解析」的輸出）',
    defaults: { name: '送 Email' },
    inputs: ['main'],
    outputs: ['main'],
    properties: [
      {
        displayName: 'SMTP 連線 ID',
        name: 'connectionId',
        type: 'string',
        required: true,
        default: '',
        description: '平台「外部連線」中 SMTP 連線的 ID；憑證由平台保管，不進 n8n',
      },
      {
        displayName: '報表附件',
        name: 'attachments',
        type: 'string',
        default: '',
        description:
          '「呼叫外部連線 › 匯出應用報表」產生的附件 ID（例如 ={{ $json.attachments }}），可留空；附件只能寄給匯出時的檢視者本人',
      },
      ...COMMON_PLATFORM_PROPERTIES,
    ],
  };

  async execute(this: IExecuteFunctions): Promise<INodeExecutionData[][]> {
    const items = this.getInputData();
    const out: INodeExecutionData[] = [];
    for (let i = 0; i < items.length; i++) {
      const json = items[i].json as any;
      const recipient = json.recipient ?? {};
      if (!Array.isArray(recipient.channels) || !recipient.channels.includes('email')) {
        out.push({ json: { ...json, skipped: true, reason: 'channel_disabled' } as IDataObject });
        continue;
      }
      const baseUrl = this.getNodeParameter('baseUrl', i) as string;
      const secret = this.getNodeParameter('internalSecret', i) as string;
      const connectionId = this.getNodeParameter('connectionId', i) as string;
      const attachments = toAttachmentIds(this.getNodeParameter('attachments', i, ''));

      const rendered = await callPlatform(this, {
        baseUrl,
        secret,
        path: '/api/v1/notifications/render',
        body: { channel: 'email', event: json.payload, recipient },
      });
      const delivery = await callPlatform(this, {
        baseUrl,
        secret,
        path: '/api/v1/notifications/send',
        body: {
          channel: 'email',
          connection_id: connectionId,
          project_id: json.project_id,
          event_id: json.event_id,
          event_type: json.event_type,
          flow_id: json.flow_id ?? null,
          recipients: [recipient],
          rendered,
          ...(attachments.length ? { attachments } : {}),
        },
      });
      if ((delivery?.failed ?? 0) > 0) {
        const detail = (delivery.deliveries ?? [])
          .filter((d: any) => d.status === 'failed')
          .map((d: any) => d.error)
          .filter(Boolean)
          .join('；');
        throw new Error(`Email 寄送失敗${detail ? '：' + detail : ''}`);
      }
      out.push({ json: { ...json, delivery } as IDataObject });
    }
    return [out];
  }
}
