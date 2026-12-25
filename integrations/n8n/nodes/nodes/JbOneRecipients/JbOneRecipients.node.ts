import type {
  IDataObject,
  IExecuteFunctions,
  INodeExecutionData,
  INodeType,
  INodeTypeDescription,
} from 'n8n-workflow';
import { COMMON_PLATFORM_PROPERTIES, ICON, callPlatform } from '../shared';

interface RuleInput {
  type: string;
  roleCode?: string;
  userIds?: string;
}

const toRule = (rule: RuleInput): Record<string, unknown> => {
  if (rule.type === 'role') return { type: 'role', role_code: (rule.roleCode ?? '').trim() };
  if (rule.type === 'users') {
    return {
      type: 'users',
      user_ids: (rule.userIds ?? '')
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean),
    };
  }
  return { type: rule.type };
};

export class JbOneRecipients implements INodeType {
  description: INodeTypeDescription = {
    displayName: '收件人解析',
    name: 'jbOneRecipients',
    icon: ICON,
    group: ['transform'],
    version: 1,
    description: '依規則向平台解析通知收件人（每位收件人輸出一個項目）',
    defaults: { name: '收件人解析' },
    inputs: ['main'],
    outputs: ['main'],
    properties: [
      {
        displayName: '收件規則',
        name: 'rules',
        type: 'fixedCollection',
        typeOptions: { multipleValues: true },
        default: {},
        placeholder: '新增規則',
        options: [
          {
            displayName: '規則',
            name: 'rule',
            values: [
              {
                displayName: '類型',
                name: 'type',
                type: 'options',
                default: 'applicant',
                options: [
                  { name: '申請人', value: 'applicant' },
                  { name: '部門主管', value: 'department_manager' },
                  { name: '指定角色', value: 'role' },
                  { name: '指定使用者', value: 'users' },
                  { name: '目前簽核人', value: 'current_approver' },
                ],
              },
              {
                displayName: '角色代碼',
                name: 'roleCode',
                type: 'string',
                default: '',
                description: 'project:owner、project:member 或平台角色代碼',
                displayOptions: { show: { type: ['role'] } },
              },
              {
                displayName: '使用者 ID',
                name: 'userIds',
                type: 'string',
                default: '',
                description: '以逗號分隔多個使用者 ID',
                displayOptions: { show: { type: ['users'] } },
              },
            ],
          },
        ],
      },
      {
        displayName: '通知管道',
        name: 'channels',
        type: 'multiOptions',
        default: ['email', 'teams'],
        options: [
          { name: 'Email', value: 'email' },
          { name: 'Teams', value: 'teams' },
        ],
      },
      ...COMMON_PLATFORM_PROPERTIES,
    ],
  };

  async execute(this: IExecuteFunctions): Promise<INodeExecutionData[][]> {
    const items = this.getInputData();
    const out: INodeExecutionData[] = [];
    for (let i = 0; i < items.length; i++) {
      const json = items[i].json as any;
      const baseUrl = this.getNodeParameter('baseUrl', i) as string;
      const secret = this.getNodeParameter('internalSecret', i) as string;
      const channels = this.getNodeParameter('channels', i) as string[];
      const rulesParam = this.getNodeParameter('rules', i, {}) as { rule?: RuleInput[] };
      const rules = (rulesParam.rule ?? []).map(toRule);

      const event = json.event ?? json;
      const projectId = event.project_id;
      if (!projectId) throw new Error('事件沒有 project_id，無法解析收件人');

      const data = await callPlatform(this, {
        baseUrl,
        secret,
        path: '/api/v1/automation/recipients/resolve',
        body: { project_id: projectId, event, rules, channels },
      });
      const flowId = event.data?.flow_id ?? json.flow_id ?? null;
      for (const r of data?.recipients ?? []) {
        out.push({
          json: {
            recipient: {
              user_id: r.user_id,
              display_name: r.display_name,
              email: r.email,
              channels: r.channels,
              visibility: r.visibility,
            },
            payload: r.payload,
            event_id: event.event_id,
            event_type: event.event_type,
            project_id: projectId,
            flow_id: flowId,
          } as IDataObject,
        });
      }
    }
    return [out];
  }
}
