import { Button } from "@/components/ui/button";
import { Copy, type CopyPaper } from "@/components/ui/copy";
import { Order, type OrderStep } from "@/components/ui/order";
import { Pill, type PillTone } from "@/components/ui/pill";
import { Stamp, type StampTone } from "@/components/ui/stamp";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";

const PILLS: PillTone[] = ["ok", "warn", "bad", "info", "gray"];
const STAMPS: { tone: StampTone; label: string }[] = [
  { tone: "ok", label: "已完成" },
  { tone: "warn", label: "待核准" },
  { tone: "bad", label: "測試失敗" },
  { tone: "red", label: "處理中" },
  { tone: "flat", label: "已歸檔" },
];
const PAPERS: { paper: CopyPaper; label: string }[] = [
  { paper: "white", label: "第 1 聯 白" },
  { paper: "pink", label: "第 2 聯 粉" },
  { paper: "yellow", label: "第 3 聯 黃" },
  { paper: "blue", label: "第 4 聯 藍" },
];
// 元件範例用的示意資料，非真實流程
const SAMPLE_STEPS: OrderStep[] = [
  { id: "1", who: "sample-a", what: "示意步驟一", stage: "done" },
  { id: "2", who: "sample-b", what: "示意步驟二", stage: "doing" },
  { id: "3", who: "sample-c", what: "示意步驟三", stage: "pending" },
];

/** 設計系統元件範例（示意資料，非真實資料）。之後的票直接取用這些元件。 */
export function DesignShowcase() {
  return (
    <section aria-labelledby="design-system-title" className="mt-8">
      <h2 id="design-system-title">設計系統</h2>
      <p className="mt-1 text-ink-3">以下為元件範例，內容皆為示意，不是真實資料。</p>

      <div className="mt-4 space-y-5">
        <div>
          <h3 className="mb-2">按鈕</h3>
          <div className="flex flex-wrap gap-2">
            <Button variant="primary">主要</Button>
            <Button variant="secondary">次要</Button>
            <Button variant="text">文字</Button>
            <Button variant="danger">危險</Button>
            <Button disabled>停用</Button>
          </div>
        </div>

        <div>
          <h3 className="mb-2">膠囊 pill</h3>
          <div className="flex flex-wrap gap-2">
            {PILLS.map((tone) => (
              <Pill key={tone} tone={tone}>
                {tone}
              </Pill>
            ))}
          </div>
        </div>

        <div>
          <h3 className="mb-2">印章 stamp</h3>
          <div className="flex flex-wrap gap-3">
            {STAMPS.map(({ tone, label }) => (
              <Stamp key={tone} tone={tone}>
                {label}
              </Stamp>
            ))}
          </div>
        </div>

        <div>
          <h3 className="mb-2">紙色區域 .copy</h3>
          <div className="grid gap-3 sm:grid-cols-2 wide:grid-cols-4">
            {PAPERS.map(({ paper, label }) => (
              <Copy key={paper} paper={paper}>
                {label}
              </Copy>
            ))}
          </div>
        </div>

        <div>
          <h3 className="mb-2">工單 .order</h3>
          <Order steps={SAMPLE_STEPS} aria-label="工單範例" />
        </div>

        <div>
          <h3 className="mb-2">載入、錯誤、空狀態</h3>
          <div className="space-y-3">
            <LoadingState />
            <ErrorState title="發生錯誤的範例">說明發生什麼事，以及可以怎麼處理。</ErrorState>
            <EmptyState />
          </div>
        </div>
      </div>
    </section>
  );
}
