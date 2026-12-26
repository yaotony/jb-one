"use client";

import type { FlowData, VersionDetail } from "@jb-one/shared-types";
import * as React from "react";

import { FailureNotice } from "@/components/admin/form-bits";
import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { Pill } from "@/components/ui/pill";
import { ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiResult } from "@/lib/api-client";
import { describeFailure } from "@/lib/admin-api";
import { createVersion, getVersion, listVersions } from "@/lib/automation-api";

import { DefinitionEditor, DefinitionErrors, parseDefinition } from "./definition-editor";
import { formatTime } from "./flow-bits";

type Failure = Extract<ApiResult<unknown>, { ok: false }>;

/** 版本清單：可唯讀檢視任一版的定義；可管理時能「儲存為新版本」。 */
export function FlowVersions({ flow, onSaved }: { flow: FlowData; onSaved: () => void }) {
  const versions = useLoader(() => listVersions(flow.id), [flow.id, flow.current_version]);
  const [viewing, setViewing] = React.useState<VersionDetail | null>(null);
  const [viewError, setViewError] = React.useState<Failure | null>(null);
  const [editing, setEditing] = React.useState(false);
  const [text, setText] = React.useState("");
  const [note, setNote] = React.useState("");
  const [parseError, setParseError] = React.useState<string | null>(null);
  const [failure, setFailure] = React.useState<Failure | null>(null);
  const [busy, setBusy] = React.useState(false);

  async function view(version: number) {
    setViewError(null);
    const result = await getVersion(flow.id, version);
    if (result.ok) setViewing(result.data);
    else setViewError(result);
  }

  async function startEditing() {
    setEditing(true);
    setParseError(null);
    setFailure(null);
    const result = await getVersion(flow.id, flow.current_version);
    if (result.ok) setText(JSON.stringify(result.data.definition, null, 2));
  }

  async function save(event: React.FormEvent) {
    event.preventDefault();
    setFailure(null);
    const parsed = parseDefinition(text);
    if (!parsed.ok) {
      setParseError(parsed.error);
      return;
    }
    setParseError(null);
    setBusy(true);
    const result = await createVersion(flow.id, { definition: parsed.value, note: note.trim() || null });
    setBusy(false);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    setEditing(false);
    setNote("");
    setViewing(result.data);
    onSaved();
  }

  return (
    <section aria-labelledby="flow-versions-heading" className="mt-6">
      <div className="mb-2 flex items-center justify-between">
        <h2 id="flow-versions-heading">版本</h2>
        {flow.can_manage && !editing ? (
          <Button variant="secondary" onClick={() => void startEditing()}>
            儲存為新版本
          </Button>
        ) : null}
      </div>
      {editing ? (
        <form aria-label="儲存為新版本" className="mb-4 space-y-3" noValidate onSubmit={(event) => void save(event)}>
          <DefinitionEditor id="version-definition" value={text} onChange={setText} />
          <DefinitionErrors
            parseError={parseError}
            failure={
              failure?.kind === "http" && failure.error.code.startsWith("AUTOMATION_") ? failure : null
            }
          />
          {failure && !(failure.kind === "http" && failure.error.code.startsWith("AUTOMATION_")) ? (
            <FailureNotice result={failure} />
          ) : null}
          <div>
            <Label htmlFor="version-note">版本備註（選填）</Label>
            <Input id="version-note" value={note} maxLength={500} onChange={(event) => setNote(event.target.value)} />
          </div>
          {flow.status === "active" ? (
            <p className="text-ink-3">流程啟用中：存新版本不會自動推送，要再按「重新啟用」才會套用。</p>
          ) : null}
          <div className="flex gap-2">
            <Button type="submit" disabled={busy}>
              {busy ? "儲存中…" : `儲存為 v${flow.current_version + 1}`}
            </Button>
            <Button variant="text" disabled={busy} onClick={() => setEditing(false)}>
              取消
            </Button>
          </div>
        </form>
      ) : null}

      {versions.state.status === "loading" ? <LoadingState label="正在載入版本…" /> : null}
      {versions.state.status === "error" ? (
        <ErrorState title="無法載入版本">{describeFailure(versions.state.result)}</ErrorState>
      ) : null}
      {versions.state.status === "ready" ? (
        <Table aria-label="版本清單">
          <thead>
            <tr>
              <Th>版本</Th>
              <Th numeric>節點數</Th>
              <Th>備註</Th>
              <Th>建立者</Th>
              <Th>建立時間</Th>
              <Th>
                <span className="sr-only">檢視</span>
              </Th>
            </tr>
          </thead>
          <tbody>
            {versions.state.data.map((version) => (
              <Tr key={version.id} data-testid={`version-${version.version}`}>
                <Td>
                  <span className="data">v{version.version}</span>
                  {version.version === flow.active_version ? (
                    <Pill tone="ok" className="ml-2">
                      目前啟用
                    </Pill>
                  ) : null}
                </Td>
                <Td numeric>{version.node_count}</Td>
                <Td>{version.note ?? <span className="text-ink-3">—</span>}</Td>
                <Td>{version.created_by?.username ?? <span className="text-ink-3">—</span>}</Td>
                <Td className="data whitespace-nowrap">{formatTime(version.created_at)}</Td>
                <Td>
                  <Button variant="text" onClick={() => void view(version.version)}>
                    檢視 v{version.version}
                  </Button>
                </Td>
              </Tr>
            ))}
          </tbody>
        </Table>
      ) : null}
      {viewError ? <FailureNotice result={viewError} /> : null}
      {viewing ? (
        <div className="mt-3">
          <div className="mb-1 flex items-center justify-between">
            <h3>
              v{viewing.version} 的定義（唯讀）
              {viewing.version === flow.active_version ? "：目前啟用" : ""}
            </h3>
            <Button variant="text" onClick={() => setViewing(null)}>
              關閉
            </Button>
          </div>
          <pre
            aria-label={`v${viewing.version} 定義`}
            className="data max-h-96 overflow-auto rounded-[var(--radius)] border border-rule bg-copy4 p-3"
          >
            {JSON.stringify(viewing.definition, null, 2)}
          </pre>
        </div>
      ) : null}
    </section>
  );
}
