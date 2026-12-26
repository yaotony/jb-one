"use client";

import type { DslChange, DslChangeKind, FileChangeStatus, ServiceCompare, ServiceCompareStatus } from "@jb-one/shared-types";

import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { Pill, type PillTone } from "@/components/ui/pill";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { compareVersions } from "@/lib/applications-api";
import { describeFailure } from "@/lib/projects-api";
import { cn } from "@/lib/utils";

import { DASH } from "./application-status";
import { lineClass } from "./diff-viewer";

const SERVICE_LABEL: Record<ServiceCompareStatus, string> = {
  added: "新增",
  removed: "移除",
  changed: "有變更",
  unchanged: "沒有變更",
};
const SERVICE_TONE: Record<ServiceCompareStatus, PillTone> = {
  added: "ok",
  removed: "bad",
  changed: "warn",
  unchanged: "gray",
};
const FILE_LABEL: Record<FileChangeStatus, string> = { added: "新增", modified: "修改", deleted: "刪除" };
const DSL_LABEL: Record<DslChangeKind, string> = { added: "新增", removed: "移除", changed: "修改" };

/** image digest 太長，只顯示 `sha256:` 之後的前 12 碼；沒有就顯示「—」。 */
export function shortDigest(digest: string | null | undefined): string {
  if (!digest) return DASH;
  const hash = digest.replace(/^sha256:/, "");
  return `sha256:${hash.slice(0, 12)}`;
}

function jsonText(value: unknown): string {
  if (value === undefined) return DASH;
  const text = JSON.stringify(value);
  return text === undefined ? DASH : text;
}

function FileDiffBlock({ file }: { file: ServiceCompare["files"][number] }) {
  const lines = file.diff ? file.diff.replace(/\n$/, "").split("\n") : [];
  // 第一個 @@ 之前是檔頭，用淡色；之後才依 +/- 上色
  const firstHunk = lines.findIndex((line) => line.startsWith("@@"));
  return (
    <section aria-label={`檔案差異：${file.path}`} className="overflow-hidden rounded-[var(--radius)] border border-rule">
      <h5 className="data flex items-center justify-between gap-2 border-b border-dashed border-rule bg-copy4 px-3 py-1.5 font-bold">
        <span>{file.path}</span>
        <span className="font-normal text-ink-2">{FILE_LABEL[file.status] ?? file.status}</span>
      </h5>
      {lines.length ? (
        <pre className="data m-0 overflow-x-auto py-1 text-xs leading-5">
          {lines.map((line, index) => {
            return (
              <span
                key={index}
                className={cn("block min-w-full whitespace-pre px-3", lineClass(line, firstHunk !== -1 && index >= firstHunk))}
              >
                {line === "" ? " " : line}
              </span>
            );
          })}
        </pre>
      ) : (
        <p className="px-3 py-2 text-ink-3">{file.truncated ? "檔案太大，只列出狀態。" : "沒有內容差異。"}</p>
      )}
    </section>
  );
}

function ServiceBlock({ service }: { service: ServiceCompare }) {
  return (
    <section aria-label={`服務：${service.name}`} className="border-t border-dashed border-rule py-3 first:border-t-0">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <h4 className="data font-bold">{service.name}</h4>
        <Pill tone={SERVICE_TONE[service.status] ?? "gray"}>{SERVICE_LABEL[service.status] ?? service.status}</Pill>
      </div>
      <p className="data mb-2 text-ink-2">
        image digest {shortDigest(service.from_image_digest)} → {shortDigest(service.to_image_digest)}
      </p>
      {service.files.length === 0 ? (
        <p className="text-ink-3">{service.status === "unchanged" ? "兩版的程式碼相同。" : "沒有檔案差異。"}</p>
      ) : (
        <div className="space-y-3">
          {service.files.map((file) => (
            <FileDiffBlock key={file.path} file={file} />
          ))}
        </div>
      )}
      {service.truncated ? (
        <p role="note" className="mt-2 rounded-[var(--radius)] bg-warn-bg px-3 py-2">
          檔案太多，只列出前面部分。
        </p>
      ) : null}
    </section>
  );
}

function DslChanges({ changes, truncated }: { changes: DslChange[]; truncated: boolean }) {
  if (changes.length === 0) return <p className="text-ink-3">兩版的 DSL 沒有差異。</p>;
  return (
    <>
      <Table aria-label="DSL 差異">
        <thead>
          <tr>
            <Th>路徑</Th>
            <Th>變更</Th>
            <Th>原本</Th>
            <Th>改成</Th>
          </tr>
        </thead>
        <tbody>
          {changes.map((change, index) => (
            <Tr key={`${change.path}-${index}`}>
              <Td className="data">{change.path}</Td>
              <Td>{DSL_LABEL[change.change] ?? change.change}</Td>
              <Td className="data break-all">{jsonText(change.before)}</Td>
              <Td className="data break-all">{jsonText(change.after)}</Td>
            </Tr>
          ))}
        </tbody>
      </Table>
      {truncated ? (
        <p role="note" className="mt-2 rounded-[var(--radius)] bg-warn-bg px-3 py-2">
          差異太多，只列出前 500 筆。
        </p>
      ) : null}
    </>
  );
}

/** 兩版比較：每個服務的 image digest 與檔案差異，加上 DSL 差異（`GET …/versions/compare`）。 */
export function VersionCompare({
  applicationId,
  fromId,
  toId,
  onClose,
}: {
  applicationId: string;
  fromId: string;
  toId: string;
  onClose: () => void;
}) {
  const loader = useLoader(() => compareVersions(applicationId, fromId, toId), [applicationId, fromId, toId]);
  const state = loader.state;

  return (
    <section aria-label="版本比較" className="mt-4 rounded-[var(--radius)] border border-rule bg-paper p-3">
      {state.status === "loading" ? <LoadingState label="正在比較版本…" /> : null}
      {state.status === "error" ? (
        <ErrorState
          title="無法比較這兩個版本"
          action={
            <Button variant="text" onClick={onClose}>
              關閉
            </Button>
          }
        >
          {describeFailure(state.result)}
        </ErrorState>
      ) : null}
      {state.status === "ready" ? (
        <>
          <div className="mb-3 flex items-center justify-between gap-3">
            <h3>
              <span className="data">v{state.data.from_version.version}</span> →{" "}
              <span className="data">v{state.data.to_version.version}</span> 的差異
            </h3>
            <Button variant="text" onClick={onClose}>
              關閉
            </Button>
          </div>
          <h4 className="mb-1">服務程式碼</h4>
          {state.data.services.length === 0 ? (
            <EmptyState title="兩版都沒有程式碼服務" />
          ) : (
            state.data.services.map((service) => <ServiceBlock key={service.name} service={service} />)
          )}
          <h4 className="mb-1 mt-4">DSL</h4>
          <DslChanges changes={state.data.dsl_changes} truncated={state.data.dsl_changes_truncated} />
        </>
      ) : null}
    </section>
  );
}
