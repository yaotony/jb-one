import type {
  INodeType,
  INodeTypeDescription,
  IWebhookFunctions,
  IWebhookResponseData,
} from 'n8n-workflow';
import { ICON, verifyWebhook } from '../shared';

const KEEP_EVENT_IDS = 1000;

export class JbOneEventTrigger implements INodeType {
  description: INodeTypeDescription = {
    displayName: '平台事件觸發',
    name: 'jbOneEventTrigger',
    icon: ICON,
    group: ['trigger'],
    version: 1,
    subtitle: '={{$parameter["path"]}}',
    description: '接收 JB-One 平台事件（驗章、去重後觸發流程）',
    defaults: { name: '平台事件觸發' },
    inputs: [],
    outputs: ['main'],
    webhooks: [
      {
        name: 'default',
        httpMethod: 'POST',
        responseMode: 'onReceived',
        // n8n 對 responseData 的預設值是 'firstEntryJson'，會原樣當回應 body 蓋過 webhookResponse；
        // 明確給空字串才會用 webhook() 回傳的 webhookResponse（實測 1.123.112）。
        responseData: '',
        path: '={{$parameter["path"]}}',
        // 有 webhookId 的節點若不是 isFullPath，n8n 會把路徑註冊成 `{webhookId}/{path}`；
        // 平台投遞程序送的是 /webhook/jb-one-flows/{flow_id}，所以要用完整路徑（同內建 Webhook 節點）。
        isFullPath: true,
      },
    ],
    properties: [
      {
        displayName: '路徑',
        name: 'path',
        type: 'string',
        default: 'jb-one-event',
        description: '平台啟用流程時會改寫成 jb-one-flows/{flow_id}',
      },
      {
        displayName: 'Webhook 金鑰',
        name: 'secret',
        type: 'string',
        typeOptions: { password: true },
        default: '__JB_ONE_WEBHOOK_SECRET__',
        description: '平台啟用流程時會自動替換，請勿手動修改',
      },
    ],
  };

  async webhook(this: IWebhookFunctions): Promise<IWebhookResponseData> {
    const req = this.getRequestObject() as any;
    const res = this.getResponseObject() as any;
    const headers = this.getHeaderData() as Record<string, unknown>;
    const secret = String(this.getNodeParameter('secret', '') ?? '');

    const reject = (reason: string): IWebhookResponseData => {
      res.status(401).json({ error: 'invalid_signature', reason });
      return { noWebhookResponse: true };
    };

    // 原始 body：取得不到時用解析後的 JSON 重新序列化（平台送的 JSON key 排序、無空白，結果相同）。
    const raw: Buffer = Buffer.isBuffer(req?.rawBody)
      ? req.rawBody
      : Buffer.from(JSON.stringify(this.getBodyData()), 'utf8');

    const verified = verifyWebhook(
      secret,
      String(headers['x-jb-timestamp'] ?? ''),
      String(headers['x-jb-signature'] ?? ''),
      raw,
    );
    if (!verified.ok) return reject(verified.reason);

    let envelope: any;
    try {
      envelope = JSON.parse(raw.toString('utf8'));
    } catch {
      return reject('body 不是 JSON');
    }
    const headerEventId = String(headers['x-jb-event-id'] ?? '');
    if (!envelope?.event_id || envelope.event_id !== headerEventId) {
      return reject('header 與 body 的事件 ID 不一致');
    }

    // 冪等：平台是 at-least-once。看過的事件直接回 200 且不觸發流程。
    const store = this.getWorkflowStaticData('node') as { seenEventIds?: string[] };
    const seen = Array.isArray(store.seenEventIds) ? store.seenEventIds : [];
    if (seen.includes(envelope.event_id)) {
      res.status(200).json({ received: true, duplicate: true, event_id: envelope.event_id });
      return { noWebhookResponse: true };
    }
    store.seenEventIds = [...seen, envelope.event_id].slice(-KEEP_EVENT_IDS);

    // responseMode=onReceived 時若不給 webhookResponse，n8n 會把 responseData 的預設值
    // （字串 "firstEntryJson"）當成回應 body；平台只看 2xx，但回 JSON 才和重複事件的回應一致。
    return {
      webhookResponse: { received: true, duplicate: false, event_id: envelope.event_id },
      workflowData: [
        [{ json: { ...envelope, flow_id: envelope.data?.flow_id ?? null } }],
      ],
    };
  }
}
