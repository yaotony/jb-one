"use client";

import type { AgentItem, AgentUpdate } from "@jb-one/shared-types";
import * as React from "react";

import { FailureNotice, Select } from "@/components/admin/form-bits";
import { SidePanel } from "@/components/admin/side-panel";
import { RowActions, Table, Td, Th, Tr } from "@/components/admin/table";
import { useCan } from "@/components/admin/use-can";
import { useLoader } from "@/components/admin/use-loader";
import { useAuth } from "@/components/auth/auth-provider";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { Pill } from "@/components/ui/pill";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/admin-api";
import { agentAllowedModels, listAgents, setAgentEnabled, updateAgent } from "@/lib/ai-api";
import type { ApiResult } from "@/lib/api-client";

import { formatTwd } from "./models-admin";

const integer = new Intl.NumberFormat("zh-TW");
export const CODE_OWNED_NOTE = "Prompt 與工具權限由程式碼定義，要改請開 issue。";
export const PLATFORM_LOGIC_LABEL = "平台邏輯，不呼叫模型";
export const PLATFORM_LOGIC_NOTE = "啟停狀態不影響流程（平台邏輯階段不看啟停）。";

type Failure = Extract<ApiResult<unknown>, { ok: false }>;

function AgentStatusPill({ agent }: { agent: AgentItem }) {
  if (!agent.implemented) return <Pill tone="gray">尚未實作</Pill>;
  return agent.status === "enabled" ? <Pill tone="ok">啟用中</Pill> : <Pill tone="warn">已停用</Pill>;
}

/** Agent 管理頁：需要 `agents.read`；調整與啟停另需 `agents.manage`。沒有「建立 Agent」入口（ADR-0005）。 */
export function AgentsAdmin() {
  const { status } = useAuth();
  const canRead = useCan("agents.read");
  if (status === "loading") return <LoadingState />;
  if (!canRead) {
    return (
      <ErrorState title="沒有權限檢視 Agent 管理">
        只有 System Admin、IT Admin 與 Auditor 可以查看 Agent 設定。
      </ErrorState>
    );
  }
  return <AgentTable />;
}

function AgentTable() {
  const canManage = useCan("agents.manage");
  const agents = useLoader(async () => {
    const result = await listAgents();
    return result.ok ? { ...result, data: { items: result.data, models: agentAllowedModels(result.meta) } } : result;
  }, []);
  const [editing, setEditing] = React.useState<AgentItem | null>(null);
  const [busy, setBusy] = React.useState<string | null>(null);
  const [notice, setNotice] = React.useState<string | null>(null);
  const [failure, setFailure] = React.useState<Failure | null>(null);

  async function toggle(agent: AgentItem) {
    const enable = agent.status !== "enabled";
    setBusy(agent.id);
    setFailure(null);
    setNotice(null);
    const result = await setAgentEnabled(agent.id, enable);
    setBusy(null);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    setNotice(`已${enable ? "啟用" : "停用"} ${agent.code} ${agent.name}`);
    agents.reload();
  }

  return (
    <div>
      <p className="mb-3 text-ink-2">
        {CODE_OWNED_NOTE}這裡只能調整模型、Token 預算、逾時與最大重試，也不能新增 Agent。
      </p>
      {notice ? (
        <p role="status" className="mb-3 rounded-[var(--radius)] bg-ok-bg px-3 py-2 text-ok">
          {notice}
        </p>
      ) : null}
      {failure ? (
        <div className="mb-3">
          <FailureNotice result={failure} />
        </div>
      ) : null}
      {agents.state.status === "loading" ? <LoadingState label="正在載入 Agent…" /> : null}
      {agents.state.status === "error" ? (
        <ErrorState title="無法載入 Agent">{describeFailure(agents.state.result)}</ErrorState>
      ) : null}
      {agents.state.status === "ready" ? (
        agents.state.data.items.length === 0 ? (
          <EmptyState title="沒有任何 Agent">Agent 由程式碼定義，執行 seed 後會出現。</EmptyState>
        ) : (
          <Table aria-label="Agent 清單">
            <thead>
              <tr>
                <Th>代碼</Th>
                <Th>名稱與工作</Th>
                <Th>模型</Th>
                <Th numeric>Token 預算</Th>
                <Th numeric>逾時（秒）</Th>
                <Th numeric>重試</Th>
                <Th>狀態</Th>
                <Th numeric>7 日成本</Th>
                {canManage ? <Th className="text-right">操作</Th> : null}
              </tr>
            </thead>
            <tbody>
              {agents.state.data.items.map((agent) => (
                <Tr key={agent.id} data-testid={`agent-${agent.code}`}>
                  <Td className="data">{agent.code}</Td>
                  <Td>
                    <span className="font-bold">{agent.name}</span>
                    <span className="block text-xs text-ink-3">{agent.description}</span>
                  </Td>
                  {agent.platform_logic ? (
                    <>
                      <Td>
                        <Pill tone="info">{PLATFORM_LOGIC_LABEL}</Pill>
                      </Td>
                      <Td numeric>—</Td>
                      <Td numeric>—</Td>
                      <Td numeric>—</Td>
                    </>
                  ) : (
                    <>
                      <Td className="data">{agent.model_name}</Td>
                      <Td numeric>{integer.format(agent.token_budget)}</Td>
                      <Td numeric>{integer.format(agent.timeout_seconds)}</Td>
                      <Td numeric>{agent.max_retries}</Td>
                    </>
                  )}
                  <Td>
                    <AgentStatusPill agent={agent} />
                    {agent.platform_logic ? <span className="block text-xs text-ink-3">{PLATFORM_LOGIC_NOTE}</span> : null}
                  </Td>
                  <Td numeric>
                    {formatTwd(agent.cost_7d_twd)}
                    <span className="block text-xs text-ink-3">{integer.format(agent.calls_7d)} 次</span>
                  </Td>
                  {canManage ? (
                    <Td>
                      <RowActions>
                        {agent.platform_logic ? null : (
                          <Button
                            variant="text"
                            disabled={!agent.implemented}
                            aria-label={`設定 ${agent.code}`}
                            onClick={() => setEditing(agent)}
                          >
                            設定
                          </Button>
                        )}
                        <Button
                          variant="text"
                          disabled={!agent.implemented || busy === agent.id}
                          aria-label={`${agent.status === "enabled" ? "停用" : "啟用"} ${agent.code}`}
                          onClick={() => void toggle(agent)}
                        >
                          {agent.status === "enabled" ? "停用" : "啟用"}
                        </Button>
                      </RowActions>
                    </Td>
                  ) : null}
                </Tr>
              ))}
            </tbody>
          </Table>
        )
      ) : null}
      {canManage && editing && agents.state.status === "ready" ? (
        <AgentSettingsPanel
          agent={editing}
          models={agents.state.data.models}
          onClose={() => setEditing(null)}
          onSaved={(message) => {
            setEditing(null);
            setFailure(null);
            setNotice(message);
            agents.reload();
          }}
        />
      ) : null}
    </div>
  );
}

function AgentSettingsPanel({
  agent,
  models,
  onClose,
  onSaved,
}: {
  agent: AgentItem;
  models: string[];
  onClose: () => void;
  onSaved: (message: string) => void;
}) {
  const [model, setModel] = React.useState(agent.model_name);
  const [tokenBudget, setTokenBudget] = React.useState(String(agent.token_budget));
  const [timeout, setTimeoutSeconds] = React.useState(String(agent.timeout_seconds));
  const [retries, setRetries] = React.useState(String(agent.max_retries));
  const [saving, setSaving] = React.useState(false);
  const [failure, setFailure] = React.useState<Failure | null>(null);
  const options = models.includes(agent.model_name) ? models : [agent.model_name, ...models];

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    const body: AgentUpdate = {};
    if (model !== agent.model_name) body.model_name = model;
    if (Number(tokenBudget) !== agent.token_budget) body.token_budget = Number(tokenBudget);
    if (Number(timeout) !== agent.timeout_seconds) body.timeout_seconds = Number(timeout);
    if (Number(retries) !== agent.max_retries) body.max_retries = Number(retries);
    if (Object.keys(body).length === 0) {
      onClose();
      return;
    }
    setSaving(true);
    setFailure(null);
    const result = await updateAgent(agent.id, body);
    setSaving(false);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    onSaved(`已更新 ${agent.code} ${agent.name} 的設定`);
  }

  return (
    <SidePanel title={`設定 ${agent.code} ${agent.name}`} onClose={onClose}>
      <form onSubmit={onSubmit} className="space-y-3" aria-label={`設定 ${agent.code}`}>
        <p className="text-xs text-ink-3">{CODE_OWNED_NOTE}</p>
        <div>
          <Label htmlFor="ag-model">模型</Label>
          <Select id="ag-model" value={model} onChange={(e) => setModel(e.target.value)}>
            {options.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </Select>
          <p className="mt-1 text-xs text-ink-3">只能選 Anthropic 允許清單內的模型。</p>
        </div>
        <div>
          <Label htmlFor="ag-budget">Token 預算</Label>
          <Input
            id="ag-budget"
            type="number"
            min={1}
            max={10000000}
            step={1}
            value={tokenBudget}
            onChange={(e) => setTokenBudget(e.target.value)}
            required
            className="data"
          />
        </div>
        <div>
          <Label htmlFor="ag-timeout">逾時（秒）</Label>
          <Input
            id="ag-timeout"
            type="number"
            min={1}
            max={3600}
            step={1}
            value={timeout}
            onChange={(e) => setTimeoutSeconds(e.target.value)}
            required
            className="data"
          />
        </div>
        <div>
          <Label htmlFor="ag-retries">最大重試次數</Label>
          <Input
            id="ag-retries"
            type="number"
            min={0}
            max={10}
            step={1}
            value={retries}
            onChange={(e) => setRetries(e.target.value)}
            required
            className="data"
          />
        </div>
        {failure ? <FailureNotice result={failure} /> : null}
        <div className="flex justify-end gap-2 border-t border-dashed border-rule pt-3">
          <Button type="button" variant="secondary" onClick={onClose}>
            取消
          </Button>
          <Button type="submit" disabled={saving}>
            {saving ? "儲存中…" : "儲存"}
          </Button>
        </div>
      </form>
    </SidePanel>
  );
}
