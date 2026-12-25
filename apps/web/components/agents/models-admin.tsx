"use client";

import type { AiProvider, AiProviderTestResult, AiUsage } from "@jb-one/shared-types";
import * as React from "react";

import { useLoader } from "@/components/admin/use-loader";
import { useAuth } from "@/components/auth/auth-provider";
import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Pill, type PillTone } from "@/components/ui/pill";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/admin-api";
import { getAiUsage, listAiProviders, testAiProvider } from "@/lib/ai-api";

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
      {permissions.includes("ai.usage.read") ? <UsageFigures /> : null}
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
