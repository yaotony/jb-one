"use client";

import type { AiProvider, AiProviderTestResult, AiStageUsageItem, AiUsage } from "@jb-one/shared-types";
import * as React from "react";

import { useLoader } from "@/components/admin/use-loader";
import { useAuth } from "@/components/auth/auth-provider";
import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Pill, type PillTone } from "@/components/ui/pill";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/admin-api";
import { getAiStageUsage, getAiUsage, listAiProviders, testAiProvider } from "@/lib/ai-api";

const integer = new Intl.NumberFormat("zh-TW");
const money = new Intl.NumberFormat("zh-TW", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const smallMoney = new Intl.NumberFormat("zh-TW", { minimumFractionDigits: 4, maximumFractionDigits: 4 });

/** NT$：一般金額到分；測試連線這類小額到小數 4 位。 */
export function formatTwd(value: number, precise = false): string {
  return `NT$${(precise ? smallMoney : money).format(value)}`;
}

function budgetTone(percent: number): PillTone {
  if (percent >= 100) return "bad";
  if (percent >= 80) return "warn";
  return "ok";
}

/** 模型管理頁：需要 `agents.read`；用量區塊另需 `ai.usage.read`；「測試連線」需 `agents.manage`。 */
export function ModelsAdmin() {
  const { status, me } = useAuth();
  if (status === "loading") return <LoadingState />;
  const permissions = me?.permissions ?? [];
  if (!permissions.includes("agents.read")) {
    return (
      <ErrorState title="沒有權限檢視模型管理">
        只有 System Admin、IT Admin 與 Auditor 可以查看模型與用量。
      </ErrorState>
    );
  }
  return (
    <>
      {permissions.includes("ai.usage.read") ? (
        <>
          <UsageFigures />
          <StageCosts />
        </>
      ) : null}
      <Providers canManage={permissions.includes("agents.manage")} />
    </>
  );
}

function UsageFigures() {
  const { state } = useLoader(() => getAiUsage(), []);
  if (state.status === "loading") return <LoadingState label="正在載入本月用量…" className="mb-5" />;
  if (state.status === "error") {
    return (
      <ErrorState title="無法載入本月用量" className="mb-5">
        {describeFailure(state.result)}
      </ErrorState>
    );
  }
  const usage: AiUsage = state.data;
  return (
    <section aria-labelledby="usage-title" className="mb-5">
      <h2 id="usage-title" className="mb-2">
        本月用量 <span className="data text-ink-3">{usage.month}（UTC）</span>
      </h2>
      <dl className="figures" aria-label="本月 AI 用量">
        <div className="figure" data-testid="figure-input-tokens">
          <dt className="text-ink-2">輸入 Token</dt>
          <dd className="data figure-value">{integer.format(usage.input_tokens)}</dd>
        </div>
        <div className="figure" data-testid="figure-output-tokens">
          <dt className="text-ink-2">輸出 Token</dt>
          <dd className="data figure-value">{integer.format(usage.output_tokens)}</dd>
        </div>
        <div className="figure" data-testid="figure-cost">
          <dt className="text-ink-2">成本</dt>
          <dd className="data figure-value">{formatTwd(usage.cost_twd)}</dd>
        </div>
        <div className="figure" data-testid="figure-budget">
          <dt className="text-ink-2">每月上限</dt>
          <dd className="data figure-value">{formatTwd(usage.budget_twd)}</dd>
          <dd className="mt-1">
            <Pill tone={budgetTone(usage.budget_percent)}>已用 {usage.budget_percent.toFixed(1)}%</Pill>
          </dd>
        </div>
      </dl>
      <p className="mt-1 text-xs text-ink-3">
        共 <span className="data">{integer.format(usage.calls)}</span> 次模型呼叫；數字最多延遲 1 分鐘。
        {usage.budget_percent >= 100 ? " 已達每月上限，新的模型呼叫會被拒絕。" : null}
        {usage.unpriced_calls > 0
          ? ` 有 ${usage.unpriced_calls} 次呼叫的模型沒有設定價格，成本未計入。`
          : null}
      </p>
    </section>
  );
}

/** 階段代碼 → 名稱（`llm_calls.metadata.stage`）；沒列到的直接顯示代碼。 */
const STAGE_LABEL: Record<string, string> = {
  requirement: "需求分析",
  app_skeleton: "應用架構",
  data_model: "資料模型",
  ui: "UI 生成",
  workflow: "流程",
  app_release: "產生版本與測試部署",
  automation: "自動化流程",
  architecture: "架構設計",
  database: "資料庫設計",
  backend: "後端",
  frontend: "前端",
  build: "建置與檢查",
  deployment: "測試環境部署",
};

/** 本月依階段的成本分項（程式碼生成相關，#55）；沒有資料就不顯示。 */
function StageCosts() {
  const { state } = useLoader(() => getAiStageUsage(), []);
  if (state.status === "loading") return <LoadingState label="正在載入成本分項…" className="mb-5" />;
  if (state.status === "error") {
    return (
      <ErrorState title="無法載入成本分項" className="mb-5">
        {describeFailure(state.result)}
      </ErrorState>
    );
  }
  const stages: AiStageUsageItem[] = state.data.stages;
  if (stages.length === 0) return null;
  const total = stages.reduce((sum, item) => sum + item.cost_twd, 0);
  return (
    <section aria-labelledby="stage-costs-title" className="mb-5" data-testid="stage-costs">
      <h2 id="stage-costs-title" className="mb-2">
        成本分項（依階段） <span className="data text-ink-3">{state.data.month}（UTC）</span>
      </h2>
      <Copy>
        <table className="w-full border-collapse text-left">
          <thead>
            <tr className="text-xs text-ink-2">
              <th scope="col" className="py-1.5 pr-3 font-medium">階段</th>
              <th scope="col" className="py-1.5 pr-3 text-right font-medium">呼叫次數</th>
              <th scope="col" className="py-1.5 pr-3 text-right font-medium">輸入 Token</th>
              <th scope="col" className="py-1.5 pr-3 text-right font-medium">輸出 Token</th>
              <th scope="col" className="py-1.5 pr-3 text-right font-medium">成本</th>
              <th scope="col" className="py-1.5 text-right font-medium">占比</th>
            </tr>
          </thead>
          <tbody>
            {stages.map((item) => (
              <tr key={item.stage} data-testid={`stage-cost-${item.stage}`} className="border-t border-dashed border-rule hover:bg-copy4">
                <th scope="row" className="py-1.5 pr-3 text-left font-medium">
                  {STAGE_LABEL[item.stage] ?? item.stage} <span className="data text-ink-3">{item.stage}</span>
                </th>
                <td className="data py-1.5 pr-3 text-right">{integer.format(item.calls)}</td>
                <td className="data py-1.5 pr-3 text-right">{integer.format(item.input_tokens)}</td>
                <td className="data py-1.5 pr-3 text-right">{integer.format(item.output_tokens)}</td>
                <td className="data py-1.5 pr-3 text-right">{formatTwd(item.cost_twd)}</td>
                <td className="data py-1.5 text-right">{total > 0 ? `${((item.cost_twd / total) * 100).toFixed(1)}%` : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Copy>
      <p className="mt-1 text-xs text-ink-3">只統計帶有階段標籤的模型呼叫（程式碼生成與各階段 Agent）；金額僅供顯示。</p>
    </section>
  );
}

function Providers({ canManage }: { canManage: boolean }) {
  const { state, reload } = useLoader(() => listAiProviders(), []);
  if (state.status === "loading") return <LoadingState label="正在載入模型供應商…" />;
  if (state.status === "error") {
    return <ErrorState title="無法載入模型供應商">{describeFailure(state.result)}</ErrorState>;
  }
  return (
    <section aria-labelledby="providers-title">
      <h2 id="providers-title" className="mb-2">
        模型供應商
      </h2>
      <div className="grid gap-3 md:grid-cols-3">
        {state.data.map((provider) => (
          <ProviderCard key={provider.name} provider={provider} canManage={canManage} onTested={reload} />
        ))}
      </div>
      <p className="mt-2 text-xs text-ink-3">
        API key 只在伺服器的環境變數設定（<span className="data">ANTHROPIC_API_KEY</span>），畫面與 API 都不會顯示。
      </p>
    </section>
  );
}

type TestState =
  | { phase: "idle" }
  | { phase: "running" }
  | { phase: "done"; result: AiProviderTestResult }
  | { phase: "failed"; message: string };

function ProviderStatus({ provider }: { provider: AiProvider }) {
  if (!provider.implemented) return <Pill tone="gray">尚未提供（預留）</Pill>;
  if (!provider.configured) return <Pill tone="warn">未設定</Pill>;
  if (provider.circuit_open) {
    return <Pill tone="bad">暫停呼叫（{provider.circuit_retry_after_seconds} 秒後恢復）</Pill>;
  }
  return <Pill tone="ok">已設定</Pill>;
}

function ProviderCard({
  provider,
  canManage,
  onTested,
}: {
  provider: AiProvider;
  canManage: boolean;
  onTested: () => void;
}) {
  const [test, setTest] = React.useState<TestState>({ phase: "idle" });
  const titleId = `provider-${provider.name}`;

  const run = async () => {
    setTest({ phase: "running" });
    const result = await testAiProvider(provider.name);
    if (result.ok) {
      setTest({ phase: "done", result: result.data });
    } else {
      setTest({ phase: "failed", message: describeFailure(result) });
    }
    onTested();
  };

  return (
    <Copy aria-labelledby={titleId} data-testid={`provider-${provider.name}`}>
      <div className="mb-2 flex items-start justify-between gap-2">
        <h3 id={titleId}>{provider.label}</h3>
        <ProviderStatus provider={provider} />
      </div>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
        <dt className="text-ink-2">代碼</dt>
        <dd className="data">{provider.name}</dd>
        <dt className="text-ink-2">預設模型</dt>
        <dd className="data">{provider.default_model ?? "—"}</dd>
      </dl>
      {!provider.implemented ? (
        <p className="mt-2 text-xs text-ink-3">第一版只使用 Anthropic（ADR-0014），這裡只預留介面。</p>
      ) : null}
      {provider.implemented && !provider.configured ? (
        <p className="mt-2 text-xs text-ink-3">尚未設定 API key，模型呼叫會被拒絕。請在伺服器設定後重新啟動 api。</p>
      ) : null}

      {provider.implemented && canManage ? (
        <div className="mt-3 border-t border-dashed border-rule pt-3">
          <Button
            variant="secondary"
            onClick={() => void run()}
            disabled={!provider.configured || test.phase === "running"}
          >
            {test.phase === "running" ? "測試中…" : "測試連線"}
          </Button>
          <p className="mt-1 text-xs text-ink-3">送出固定訊息「請回覆 OK」，會產生一次模型呼叫與少量成本。</p>
          {test.phase === "running" ? <LoadingState label="正在等候模型回應…" className="mt-2" /> : null}
          {test.phase === "done" ? <TestResult result={test.result} /> : null}
          {test.phase === "failed" ? (
            <ErrorState title="測試連線失敗" className="mt-2">
              {test.message}
            </ErrorState>
          ) : null}
        </div>
      ) : null}
    </Copy>
  );
}

function TestResult({ result }: { result: AiProviderTestResult }) {
  return (
    <div role="status" aria-label="測試結果" className="mt-2">
      <p className="mb-1">
        <Pill tone="ok">連線成功</Pill>
      </p>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
        <dt className="text-ink-2">回應</dt>
        <dd className="break-all">{result.reply || "（沒有文字回應）"}</dd>
        <dt className="text-ink-2">模型</dt>
        <dd className="data">{result.model}</dd>
        <dt className="text-ink-2">Token</dt>
        <dd className="data">
          輸入 {integer.format(result.input_tokens)}／輸出 {integer.format(result.output_tokens)}
        </dd>
        <dt className="text-ink-2">延遲</dt>
        <dd className="data">{integer.format(result.latency_ms)} ms</dd>
        <dt className="text-ink-2">成本</dt>
        <dd className="data">{result.cost_twd === null ? "未設定價格" : formatTwd(result.cost_twd, true)}</dd>
      </dl>
    </div>
  );
}
