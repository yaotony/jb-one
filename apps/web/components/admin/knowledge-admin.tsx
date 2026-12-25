"use client";

import {
  KNOWLEDGE_CLASSIFICATION_LABELS,
  KNOWLEDGE_PROCESSING_LABELS,
  KNOWLEDGE_STATUS_LABELS,
  type KnowledgeClassification,
  type KnowledgeDocument,
  type KnowledgeOptions,
  type KnowledgeProcessingStatus,
  type KnowledgeStats,
} from "@jb-one/shared-types";
import { Plus } from "lucide-react";
import * as React from "react";

import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { Pill, type PillTone } from "@/components/ui/pill";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/admin-api";
import type { ApiResult } from "@/lib/api-client";
import {
  deleteKnowledgeDocument,
  getKnowledgeDocument,
  getKnowledgeOptions,
  getKnowledgeStats,
  listKnowledgeDocuments,
  reprocessKnowledgeDocument,
  updateKnowledgeDocument,
  uploadKnowledgeDocument,
  uploadKnowledgeVersion,
} from "@/lib/knowledge-api";

import { formatTimestamp } from "./audit-admin";
import { ConfirmBar, FailureNotice, Select } from "./form-bits";
import { SidePanel } from "./side-panel";
import { RowActions, Table, Td, Th, Tr } from "./table";
import { useCan } from "./use-can";
import { useLoader } from "./use-loader";

/** 有文件在等待處理或處理中時，列表自動重新整理的間隔（毫秒）。 */
export const KNOWLEDGE_POLL_MS = 5000;

type Failure = Extract<ApiResult<unknown>, { ok: false }>;

type Panel =
  | { kind: "upload" }
  | { kind: "edit"; doc: KnowledgeDocument }
  | { kind: "version"; doc: KnowledgeDocument }
  | null;

const PAGE_SIZE = 20;

function isBusy(doc: KnowledgeDocument): boolean {
  return doc.processing_status === "pending" || doc.processing_status === "processing";
}

function processingTone(status: KnowledgeProcessingStatus): PillTone {
  if (status === "ready") return "ok";
  if (status === "failed") return "bad";
  return "warn";
}

function formatBytes(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${bytes} B`;
}

function extensionOf(filename: string): string {
  const index = filename.lastIndexOf(".");
  return index < 0 ? "" : filename.slice(index).toLowerCase();
}

/** 前端先擋：檔案太大或副檔名不支援；回傳錯誤說明，沒問題回 null。 */
export function validateKnowledgeFile(file: File, options: KnowledgeOptions): string | null {
  const accepted = options.accepted_extensions.map((ext) => ext.toLowerCase());
  if (!accepted.includes(extensionOf(file.name))) {
    return `不支援這種檔案格式（${extensionOf(file.name) || "無副檔名"}），可上傳：${accepted.join("、")}。`;
  }
  if (file.size > options.max_upload_bytes) {
    return `檔案 ${formatBytes(file.size)} 超過上限 ${formatBytes(options.max_upload_bytes)}，請縮小後再上傳。`;
  }
  return null;
}

function stripExtension(filename: string): string {
  const index = filename.lastIndexOf(".");
  return index > 0 ? filename.slice(0, index) : filename;
}

export function KnowledgeAdmin({ pollMs = KNOWLEDGE_POLL_MS }: { pollMs?: number }) {
  const canManage = useCan("knowledge.manage");
  const [page, setPage] = React.useState(1);
  const [q, setQ] = React.useState("");
  const [status, setStatus] = React.useState("");
  const [classification, setClassification] = React.useState("");
  const [processing, setProcessing] = React.useState("");
  const [panel, setPanel] = React.useState<Panel>(null);
  const [notice, setNotice] = React.useState<string | null>(null);
  const [actionFailure, setActionFailure] = React.useState<Failure | null>(null);
  const [pendingDelete, setPendingDelete] = React.useState<KnowledgeDocument | null>(null);
  const [busyId, setBusyId] = React.useState<string | null>(null);

  const documents = useLoader(
    () =>
      listKnowledgeDocuments({
        page,
        pageSize: PAGE_SIZE,
        status: status as "active" | "disabled" | "",
        classification: classification as KnowledgeClassification | "",
        processingStatus: processing as KnowledgeProcessingStatus | "",
        q,
      }),
    [page, status, classification, processing, q],
  );
  const stats = useLoader(() => getKnowledgeStats(), []);
  const options = useLoader(() => getKnowledgeOptions(), []);

  // 從任務日誌、文件預覽的「引用來源」連過來（`?document=<id>`）：直接打開該文件的編輯面板（#64）。
  React.useEffect(() => {
    if (!canManage) return;
    const id = new URLSearchParams(window.location.search).get("document");
    if (!id) return;
    let cancelled = false;
    void getKnowledgeDocument(id).then((result) => {
      if (!cancelled && result.ok) setPanel({ kind: "edit", doc: result.data });
    });
    return () => {
      cancelled = true;
    };
  }, [canManage]);

  const reloadDocuments = documents.reload;
  const reloadStats = stats.reload;
  const items = documents.state.status === "ready" ? documents.state.data.items : [];
  const hasBusy = items.some(isBusy);

  // 有文件還在處理就定時重新整理；卸載或都處理完就清掉 timer。
  React.useEffect(() => {
    if (!hasBusy) return;
    const timer = setInterval(() => {
      reloadDocuments();
      reloadStats();
    }, pollMs);
    return () => clearInterval(timer);
  }, [hasBusy, pollMs, reloadDocuments, reloadStats]);

  function refreshAll() {
    reloadDocuments();
    reloadStats();
  }

  async function run(doc: KnowledgeDocument, action: () => Promise<ApiResult<KnowledgeDocument>>, message: string) {
    setBusyId(doc.id);
    setActionFailure(null);
    setNotice(null);
    const result = await action();
    setBusyId(null);
    if (!result.ok) {
      setActionFailure(result);
      return false;
    }
    setNotice(message);
    refreshAll();
    return true;
  }

  async function confirmDelete() {
    if (!pendingDelete) return;
    const doc = pendingDelete;
    const done = await run(doc, () => deleteKnowledgeDocument(doc.id), `已刪除「${doc.title}」，向量已清除。`);
    if (done) setPendingDelete(null);
  }

  const optionsData = options.state.status === "ready" ? options.state.data : null;
  const total = documents.state.status === "ready" ? documents.state.data.meta.total : 0;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));

  return (
    <div>
      <KnowledgeStatsView state={stats.state} />

      <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
        <form
          role="search"
          aria-label="篩選文件"
          className="flex flex-wrap items-end gap-2"
          onSubmit={(event) => event.preventDefault()}
        >
          <div>
            <Label htmlFor="kb-q">搜尋標題或檔名</Label>
            <Input
              id="kb-q"
              value={q}
              onChange={(e) => {
                setQ(e.target.value);
                setPage(1);
              }}
            />
          </div>
          <div>
            <Label htmlFor="kb-status">狀態</Label>
            <Select
              id="kb-status"
              value={status}
              onChange={(e) => {
                setStatus(e.target.value);
                setPage(1);
              }}
            >
              <option value="">全部</option>
              <option value="active">{KNOWLEDGE_STATUS_LABELS.active}</option>
              <option value="disabled">{KNOWLEDGE_STATUS_LABELS.disabled}</option>
            </Select>
          </div>
          <div>
            <Label htmlFor="kb-class">分級</Label>
            <Select
              id="kb-class"
              value={classification}
              onChange={(e) => {
                setClassification(e.target.value);
                setPage(1);
              }}
            >
              <option value="">全部</option>
              {(["public", "internal", "confidential"] as const).map((c) => (
                <option key={c} value={c}>
                  {KNOWLEDGE_CLASSIFICATION_LABELS[c]}
                </option>
              ))}
            </Select>
          </div>
          <div>
            <Label htmlFor="kb-proc">處理狀態</Label>
            <Select
              id="kb-proc"
              value={processing}
              onChange={(e) => {
                setProcessing(e.target.value);
                setPage(1);
              }}
            >
              <option value="">全部</option>
              {(["pending", "processing", "ready", "failed"] as const).map((p) => (
                <option key={p} value={p}>
                  {KNOWLEDGE_PROCESSING_LABELS[p]}
                </option>
              ))}
            </Select>
          </div>
        </form>
        {canManage ? (
          <Button disabled={!optionsData} onClick={() => setPanel({ kind: "upload" })}>
            <Plus aria-hidden="true" />
            上傳文件
          </Button>
        ) : null}
      </div>

      {notice ? (
        <p role="status" className="mb-3 rounded-[var(--radius)] bg-ok-bg px-3 py-2 text-ok">
          {notice}
        </p>
      ) : null}
      {actionFailure ? (
        <div className="mb-3">
          <FailureNotice result={actionFailure} />
        </div>
      ) : null}
      {pendingDelete ? (
        <ConfirmBar
          title={`確定刪除「${pendingDelete.title}」？`}
          confirmLabel="確定刪除"
          busy={busyId === pendingDelete.id}
          onConfirm={confirmDelete}
          onCancel={() => setPendingDelete(null)}
        >
          刪除後這份文件的向量會一併清除，AI 不會再引用它，且無法復原。
        </ConfirmBar>
      ) : null}

      {documents.state.status === "loading" ? <LoadingState /> : null}
      {documents.state.status === "error" ? (
        <ErrorState title="無法載入知識庫文件">{describeFailure(documents.state.result)}</ErrorState>
      ) : null}
      {documents.state.status === "ready" ? (
        items.length === 0 ? (
          <EmptyState title="沒有符合條件的文件">
            {canManage ? "用「上傳文件」加入第一份知識文件。" : "目前沒有文件。"}
          </EmptyState>
        ) : (
          <>
            <Table aria-label="知識庫文件">
              <thead>
                <tr>
                  <Th>標題</Th>
                  <Th>部門</Th>
                  <Th>分級</Th>
                  <Th>狀態</Th>
                  <Th>處理狀態</Th>
                  <Th numeric>命中次數</Th>
                  <Th>最後命中</Th>
                  <Th numeric>版本</Th>
                  {canManage ? <Th className="text-right">操作</Th> : null}
                </tr>
              </thead>
              <tbody>
                {items.map((doc) => (
                  <DocumentRow
                    key={doc.id}
                    doc={doc}
                    canManage={canManage}
                    busy={busyId === doc.id}
                    onEdit={() => setPanel({ kind: "edit", doc })}
                    onVersion={() => setPanel({ kind: "version", doc })}
                    onReprocess={() =>
                      run(doc, () => reprocessKnowledgeDocument(doc.id), `已重新送出「${doc.title}」的處理。`)
                    }
                    onToggle={() => {
                      const next = doc.status === "active" ? "disabled" : "active";
                      void run(
                        doc,
                        () => updateKnowledgeDocument(doc.id, { status: next }),
                        next === "active" ? `已啟用「${doc.title}」。` : `已停用「${doc.title}」。`,
                      );
                    }}
                    onDelete={() => {
                      setActionFailure(null);
                      setPendingDelete(doc);
                    }}
                  />
                ))}
              </tbody>
            </Table>
            <nav aria-label="分頁" className="mt-3 flex items-center justify-between">
              <span className="text-ink-3">
                共 <span className="data">{total}</span> 筆，第 <span className="data">{page}</span> /{" "}
                <span className="data">{pageCount}</span> 頁
              </span>
              <div className="flex gap-2">
                <Button variant="secondary" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                  上一頁
                </Button>
                <Button variant="secondary" disabled={page >= pageCount} onClick={() => setPage(page + 1)}>
                  下一頁
                </Button>
              </div>
            </nav>
          </>
        )
      ) : null}

      {canManage && optionsData && panel?.kind === "upload" ? (
        <UploadPanel
          options={optionsData}
          onClose={() => setPanel(null)}
          onSaved={(message) => {
            setPanel(null);
            setNotice(message);
            refreshAll();
          }}
        />
      ) : null}
      {canManage && optionsData && panel?.kind === "edit" ? (
        <EditPanel
          doc={panel.doc}
          options={optionsData}
          onClose={() => setPanel(null)}
          onSaved={(message) => {
            setPanel(null);
            setNotice(message);
            refreshAll();
          }}
        />
      ) : null}
      {canManage && optionsData && panel?.kind === "version" ? (
        <VersionPanel
          doc={panel.doc}
          options={optionsData}
          onClose={() => setPanel(null)}
          onSaved={(message) => {
            setPanel(null);
            setNotice(message);
            refreshAll();
          }}
        />
      ) : null}
    </div>
  );
}

function Figure({ label, value, testId }: { label: string; value: number; testId: string }) {
  return (
    <div className="figure" data-testid={testId}>
      <dt className="text-ink-2">{label}</dt>
      <dd className="data figure-value">{value}</dd>
    </div>
  );
}

function KnowledgeStatsView({ state }: { state: ReturnType<typeof useLoader<KnowledgeStats>>["state"] }) {
  if (state.status === "loading") return <LoadingState label="正在載入統計…" className="mb-4" />;
  if (state.status === "error") {
    return (
      <ErrorState title="無法載入統計" className="mb-4">
        {describeFailure(state.result)}
      </ErrorState>
    );
  }
  const s = state.data;
  return (
    <section aria-label="知識庫統計" className="mb-4">
      <dl className="figures mb-3">
        <Figure label="文件數" value={s.total_documents} testId="kb-total" />
        <Figure label="可用" value={s.by_processing_status.ready} testId="kb-ready" />
        <Figure label="失敗" value={s.by_processing_status.failed} testId="kb-failed" />
        <Figure label="從未命中" value={s.never_hit_documents} testId="kb-never-hit" />
        <Figure label="不可被 AI 使用" value={s.ai_unusable_documents} testId="kb-ai-unusable" />
      </dl>
      {s.top_documents.length > 0 ? (
        <div className="rounded-[var(--radius)] border border-rule bg-paper p-3">
          <h2 className="mb-2 text-[14px]">最常被引用</h2>
          <ol aria-label="最常被引用" className="space-y-1">
            {s.top_documents.map((doc, index) => (
              <li key={doc.id} className="flex items-baseline justify-between gap-3">
                <span>
                  <span className="data text-ink-3">{index + 1}.</span> {doc.title}
                </span>
                <span className="data text-ink-2">{doc.hit_count} 次</span>
              </li>
            ))}
          </ol>
        </div>
      ) : null}
    </section>
  );
}

function DocumentRow({
  doc,
  canManage,
  busy,
  onEdit,
  onVersion,
  onReprocess,
  onToggle,
  onDelete,
}: {
  doc: KnowledgeDocument;
  canManage: boolean;
  busy: boolean;
  onEdit: () => void;
  onVersion: () => void;
  onReprocess: () => void;
  onToggle: () => void;
  onDelete: () => void;
}) {
  return (
    <Tr>
      <Td>
        <div className="font-medium">{doc.title}</div>
        <div className="data text-[11.5px] text-ink-3">{doc.filename}</div>
        {!doc.ai_usable ? (
          <Pill tone="warn" className="mt-1">
            不可被 AI 使用
          </Pill>
        ) : null}
      </Td>
      <Td>{doc.department_id === null ? "全公司" : (doc.department_name ?? "—")}</Td>
      <Td>{KNOWLEDGE_CLASSIFICATION_LABELS[doc.classification]}</Td>
      <Td>
        <Pill tone={doc.status === "active" ? "ok" : "gray"}>{KNOWLEDGE_STATUS_LABELS[doc.status]}</Pill>
      </Td>
      <Td>
        <Pill tone={processingTone(doc.processing_status)}>
          {KNOWLEDGE_PROCESSING_LABELS[doc.processing_status]}
        </Pill>
        {isBusy(doc) ? (
          <span className="ml-1 inline-block size-3 animate-spin rounded-full border-2 border-rule border-t-ink align-middle motion-reduce:animate-none" aria-hidden="true" />
        ) : null}
        {doc.processing_status === "failed" && doc.processing_error ? (
          <p className="mt-1 max-w-[280px] text-[12px] text-bad">{doc.processing_error}</p>
        ) : null}
      </Td>
      <Td numeric>{doc.hit_count}</Td>
      <Td className="data">{doc.last_hit_at ? formatTimestamp(doc.last_hit_at) : "—"}</Td>
      <Td numeric>{doc.version}</Td>
      {canManage ? (
        <Td>
          <RowActions>
            <Button variant="text" disabled={busy} onClick={onEdit} aria-label={`編輯 ${doc.title}`}>
              編輯
            </Button>
            <Button variant="text" disabled={busy} onClick={onVersion} aria-label={`上傳 ${doc.title} 的新版本`}>
              新版本
            </Button>
            <Button variant="text" disabled={busy} onClick={onReprocess} aria-label={`重試處理 ${doc.title}`}>
              重試處理
            </Button>
            <Button
              variant="text"
              disabled={busy}
              onClick={onToggle}
              aria-label={`${doc.status === "active" ? "停用" : "啟用"} ${doc.title}`}
            >
              {doc.status === "active" ? "停用" : "啟用"}
            </Button>
            <Button variant="text" disabled={busy} onClick={onDelete} aria-label={`刪除 ${doc.title}`}>
              刪除
            </Button>
          </RowActions>
        </Td>
      ) : null}
    </Tr>
  );
}

function DepartmentSelect({
  id,
  options,
  value,
  onChange,
  extra,
}: {
  id: string;
  options: KnowledgeOptions;
  value: string;
  onChange: (value: string) => void;
  extra?: React.ReactNode;
}) {
  return (
    <Select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
      {options.allow_company_wide ? <option value="">全公司</option> : null}
      {extra}
      {options.departments.map((d) => (
        <option key={d.id} value={d.id}>
          {"　".repeat(d.depth)}
          {d.name}
        </option>
      ))}
    </Select>
  );
}

function ClassificationSelect({
  id,
  options,
  value,
  onChange,
}: {
  id: string;
  options: KnowledgeOptions;
  value: KnowledgeClassification;
  onChange: (value: KnowledgeClassification) => void;
}) {
  return (
    <Select id={id} value={value} onChange={(e) => onChange(e.target.value as KnowledgeClassification)}>
      {options.classifications.map((c) => (
        <option key={c} value={c}>
          {KNOWLEDGE_CLASSIFICATION_LABELS[c]}
        </option>
      ))}
    </Select>
  );
}

function CloudBlockedHint({ options, classification }: { options: KnowledgeOptions; classification: string }) {
  if (!options.cloud_blocked_classifications.includes(classification)) return null;
  return (
    <p role="note" className="mt-1 rounded-[var(--radius)] bg-copy2 px-2 py-1 text-[12.5px] text-ink">
      這個分級設定為不送雲端，上傳後不會產生向量、不可被 AI 使用。
    </p>
  );
}

function FormActions({ onClose, saving, label }: { onClose: () => void; saving: boolean; label: string }) {
  return (
    <div className="flex justify-end gap-2 border-t border-dashed border-rule pt-3">
      <Button variant="secondary" onClick={onClose}>
        取消
      </Button>
      <Button type="submit" disabled={saving}>
        {saving ? "處理中…" : label}
      </Button>
    </div>
  );
}

function FileHint({ options }: { options: KnowledgeOptions }) {
  return (
    <p className="mt-1 text-[12px] text-ink-3">
      可上傳 {options.accepted_extensions.join("、")}，單檔上限 {formatBytes(options.max_upload_bytes)}。
    </p>
  );
}

function UploadPanel({
  options,
  onClose,
  onSaved,
}: {
  options: KnowledgeOptions;
  onClose: () => void;
  onSaved: (message: string) => void;
}) {
  const [file, setFile] = React.useState<File | null>(null);
  const [title, setTitle] = React.useState("");
  const [departmentId, setDepartmentId] = React.useState(
    options.allow_company_wide ? "" : (options.departments[0]?.id ?? ""),
  );
  const [classification, setClassification] = React.useState<KnowledgeClassification>(
    options.classifications.includes("internal") ? "internal" : (options.classifications[0] ?? "internal"),
  );
  const [fileError, setFileError] = React.useState<string | null>(null);
  const [saving, setSaving] = React.useState(false);
  const [failure, setFailure] = React.useState<Failure | null>(null);

  function onPick(event: React.ChangeEvent<HTMLInputElement>) {
    const picked = event.target.files?.[0] ?? null;
    setFailure(null);
    if (!picked) {
      setFile(null);
      setFileError(null);
      return;
    }
    const problem = validateKnowledgeFile(picked, options);
    setFileError(problem);
    setFile(problem ? null : picked);
    if (!problem && !title.trim()) setTitle(stripExtension(picked.name));
  }

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!file) {
      setFileError("請先選擇要上傳的檔案。");
      return;
    }
    setSaving(true);
    setFailure(null);
    const result = await uploadKnowledgeDocument({
      file,
      title: title.trim() || stripExtension(file.name),
      departmentId,
      classification,
    });
    setSaving(false);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    onSaved(`已上傳「${result.data.title}」，正在處理中。`);
  }

  return (
    <SidePanel title="上傳文件" onClose={onClose}>
      <form onSubmit={onSubmit} className="space-y-3" aria-label="上傳文件">
        <div>
          <Label htmlFor="kb-file">檔案</Label>
          <input id="kb-file" type="file" className="field-input" onChange={onPick} />
          <FileHint options={options} />
          {fileError ? (
            <p role="alert" className="mt-1 text-bad">
              {fileError}
            </p>
          ) : null}
        </div>
        <div>
          <Label htmlFor="kb-title">標題</Label>
          <Input id="kb-title" value={title} onChange={(e) => setTitle(e.target.value)} required />
        </div>
        <div>
          <Label htmlFor="kb-dept">部門</Label>
          <DepartmentSelect id="kb-dept" options={options} value={departmentId} onChange={setDepartmentId} />
        </div>
        <div>
          <Label htmlFor="kb-cls">分級</Label>
          <ClassificationSelect id="kb-cls" options={options} value={classification} onChange={setClassification} />
          <CloudBlockedHint options={options} classification={classification} />
        </div>
        {failure ? <FailureNotice result={failure} /> : null}
        <FormActions onClose={onClose} saving={saving} label="上傳" />
      </form>
    </SidePanel>
  );
}

function EditPanel({
  doc,
  options,
  onClose,
  onSaved,
}: {
  doc: KnowledgeDocument;
  options: KnowledgeOptions;
  onClose: () => void;
  onSaved: (message: string) => void;
}) {
  const [title, setTitle] = React.useState(doc.title);
  const [departmentId, setDepartmentId] = React.useState(doc.department_id ?? "");
  const [classification, setClassification] = React.useState<KnowledgeClassification>(doc.classification);
  const [status, setStatus] = React.useState<"active" | "disabled">(doc.status === "disabled" ? "disabled" : "active");
  const [saving, setSaving] = React.useState(false);
  const [failure, setFailure] = React.useState<Failure | null>(null);
  // 部門不在自己可指定的範圍內（例如全公司文件、Department Admin 看到）：維持不變。
  const outOfScope =
    (doc.department_id === null && !options.allow_company_wide) ||
    (doc.department_id !== null && !options.departments.some((d) => d.id === doc.department_id));

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    setSaving(true);
    setFailure(null);
    const body: Parameters<typeof updateKnowledgeDocument>[1] = {};
    if (title.trim() !== doc.title) body.title = title.trim();
    if (departmentId !== (doc.department_id ?? "")) body.department_id = departmentId || null;
    if (classification !== doc.classification) body.classification = classification;
    if (status !== doc.status) body.status = status;
    const result = await updateKnowledgeDocument(doc.id, body);
    setSaving(false);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    onSaved(`已更新「${result.data.title}」。`);
  }

  return (
    <SidePanel title="編輯文件" onClose={onClose}>
      <form onSubmit={onSubmit} className="space-y-3" aria-label="編輯文件">
        <div>
          <Label htmlFor="ke-title">標題</Label>
          <Input id="ke-title" value={title} onChange={(e) => setTitle(e.target.value)} required />
        </div>
        <div>
          <Label htmlFor="ke-dept">部門</Label>
          <DepartmentSelect
            id="ke-dept"
            options={options}
            value={departmentId}
            onChange={setDepartmentId}
            extra={
              outOfScope ? (
                <option value={doc.department_id ?? ""}>
                  {doc.department_id === null ? "全公司（維持不變）" : `${doc.department_name ?? "原部門"}（維持不變）`}
                </option>
              ) : null
            }
          />
        </div>
        <div>
          <Label htmlFor="ke-cls">分級</Label>
          <ClassificationSelect id="ke-cls" options={options} value={classification} onChange={setClassification} />
          <CloudBlockedHint options={options} classification={classification} />
        </div>
        <div>
          <Label htmlFor="ke-status">狀態</Label>
          <Select id="ke-status" value={status} onChange={(e) => setStatus(e.target.value as "active" | "disabled")}>
            <option value="active">{KNOWLEDGE_STATUS_LABELS.active}</option>
            <option value="disabled">{KNOWLEDGE_STATUS_LABELS.disabled}</option>
          </Select>
        </div>
        {failure ? <FailureNotice result={failure} /> : null}
        <FormActions onClose={onClose} saving={saving} label="儲存" />
      </form>
    </SidePanel>
  );
}

function VersionPanel({
  doc,
  options,
  onClose,
  onSaved,
}: {
  doc: KnowledgeDocument;
  options: KnowledgeOptions;
  onClose: () => void;
  onSaved: (message: string) => void;
}) {
  const [file, setFile] = React.useState<File | null>(null);
  const [fileError, setFileError] = React.useState<string | null>(null);
  const [saving, setSaving] = React.useState(false);
  const [failure, setFailure] = React.useState<Failure | null>(null);

  function onPick(event: React.ChangeEvent<HTMLInputElement>) {
    const picked = event.target.files?.[0] ?? null;
    const problem = picked ? validateKnowledgeFile(picked, options) : null;
    setFileError(problem);
    setFile(problem ? null : picked);
  }

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!file) {
      setFileError("請先選擇要上傳的檔案。");
      return;
    }
    setSaving(true);
    setFailure(null);
    const result = await uploadKnowledgeVersion(doc.id, file);
    setSaving(false);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    onSaved(`已上傳「${result.data.title}」第 ${result.data.version} 版，正在重新處理。`);
  }

  return (
    <SidePanel title="上傳新版本" onClose={onClose}>
      <form onSubmit={onSubmit} className="space-y-3" aria-label="上傳新版本">
        <p>
          「{doc.title}」目前為第 <span className="data">{doc.version}</span> 版；上傳後版本加一並重新處理。
        </p>
        <div>
          <Label htmlFor="kv-file">新版本檔案</Label>
          <input id="kv-file" type="file" className="field-input" onChange={onPick} />
          <FileHint options={options} />
          {fileError ? (
            <p role="alert" className="mt-1 text-bad">
              {fileError}
            </p>
          ) : null}
        </div>
        {failure ? <FailureNotice result={failure} /> : null}
        <FormActions onClose={onClose} saving={saving} label="上傳新版本" />
      </form>
    </SidePanel>
  );
}
