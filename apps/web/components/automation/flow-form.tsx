"use client";

import type { FlowData, FlowUpdate, Project } from "@jb-one/shared-types";
import { useRouter } from "next/navigation";
import * as React from "react";

import { FailureNotice, Select } from "@/components/admin/form-bits";
import { useCan } from "@/components/admin/use-can";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Input, Label } from "@/components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiResult } from "@/lib/api-client";
import { describeFailure } from "@/lib/admin-api";
import { createFlow, getFlow, updateFlow } from "@/lib/automation-api";
import { describeCron } from "@/lib/cron-describe";
import { listProjects } from "@/lib/projects-api";

import { DefinitionEditor, DefinitionErrors, parseDefinition } from "./definition-editor";
import { RequireAutomationRead, SCHEDULE_TICK, TRIGGER_LABEL } from "./flow-bits";
import { creatableProjects } from "./flows-list";

type Failure = Extract<ApiResult<unknown>, { ok: false }>;

const DEFINITION_CODES = new Set(["AUTOMATION_NODE_NOT_ALLOWED", "AUTOMATION_DEFINITION_INVALID"]);

interface BasicFields {
  name: string;
  description: string;
  trigger: string;
  cron: string;
}

/** 名稱、說明、觸發、cron（新增與編輯共用）。 */
function BasicFieldset({
  value,
  onChange,
}: {
  value: BasicFields;
  onChange: (value: BasicFields) => void;
}) {
  const set = (key: keyof BasicFields, next: string) => onChange({ ...value, [key]: next });
  const preview = value.cron.trim() ? describeCron(value.cron) : null;
  return (
    <>
      <div>
        <Label htmlFor="flow-name">名稱</Label>
        <Input id="flow-name" value={value.name} maxLength={200} onChange={(event) => set("name", event.target.value)} />
      </div>
      <div>
        <Label htmlFor="flow-description">說明（選填）</Label>
        <textarea
          id="flow-description"
          rows={2}
          maxLength={5000}
          className="field-input w-full"
          value={value.description}
          onChange={(event) => set("description", event.target.value)}
        />
      </div>
      <div>
        <Label htmlFor="flow-trigger-type">觸發事件</Label>
        <Select id="flow-trigger-type" value={value.trigger} onChange={(event) => set("trigger", event.target.value)}>
          {Object.entries(TRIGGER_LABEL).map(([code, label]) => (
            <option key={code} value={code}>
              {label}（{code}）
            </option>
          ))}
        </Select>
      </div>
      {value.trigger === SCHEDULE_TICK ? (
        <div>
          <Label htmlFor="flow-cron">cron（分 時 日 月 週，以 Asia/Taipei 解讀）</Label>
          <Input
            id="flow-cron"
            className="data"
            placeholder="0 9 * * 1-5"
            value={value.cron}
            onChange={(event) => set("cron", event.target.value)}
          />
          {preview ? (
            <p className={preview.ok ? "mt-1 text-[12.5px] text-ink-3" : "mt-1 text-[12.5px] text-bad"}>
              {preview.ok ? preview.text : preview.error}
            </p>
          ) : null}
        </div>
      ) : null}
    </>
  );
}

const cronOf = (fields: BasicFields) => (fields.trigger === SCHEDULE_TICK ? fields.cron.trim() || null : null);

/** 新增流程：選專案、填基本資料與定義（版本 1，草稿）。 */
export function FlowCreateForm() {
  return (
    <RequireAutomationRead>
      <CreateForm />
    </RequireAutomationRead>
  );
}

function CreateForm() {
  const router = useRouter();
  const manageAll = useCan("automation.manage");
  const projects = useLoader(() => listProjects({ pageSize: 100 }), []);
  const [projectId, setProjectId] = React.useState("");
  const [fields, setFields] = React.useState<BasicFields>({
    name: "",
    description: "",
    trigger: "specification.confirmed",
    cron: "",
  });
  const [definition, setDefinition] = React.useState("");
  const [note, setNote] = React.useState("");
  const [parseError, setParseError] = React.useState<string | null>(null);
  const [failure, setFailure] = React.useState<Failure | null>(null);
  const [busy, setBusy] = React.useState(false);

  if (projects.state.status === "loading") return <LoadingState />;
  if (projects.state.status === "error") {
    return <ErrorState title="無法載入專案">{describeFailure(projects.state.result)}</ErrorState>;
  }
  const choices: Project[] = creatableProjects(projects.state.data, manageAll);
  if (choices.length === 0) {
    return (
      <EmptyState title="沒有可以建立流程的專案">只有專案 owner 或 IT Admin 可以為專案建立自動化流程。</EmptyState>
    );
  }
  const selected = projectId || choices[0]!.id;

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setFailure(null);
    const parsed = parseDefinition(definition);
    if (!parsed.ok) {
      setParseError(parsed.error);
      return;
    }
    setParseError(null);
    setBusy(true);
    const result = await createFlow(selected, {
      name: fields.name.trim(),
      description: fields.description.trim() || null,
      trigger_event_type: fields.trigger,
      cron: cronOf(fields),
      definition: parsed.value,
      note: note.trim() || null,
    });
    setBusy(false);
    if (result.ok) {
      router.push(`/automation/flows/${result.data.id}`);
      return;
    }
    setFailure(result);
  }

  const definitionFailure = failure?.kind === "http" && DEFINITION_CODES.has(failure.error.code) ? failure : null;
  return (
    <Copy paper="white" className="max-w-3xl">
      <form aria-label="新增流程" className="space-y-4" noValidate onSubmit={(event) => void submit(event)}>
        <div>
          <Label htmlFor="flow-project-id">專案</Label>
          <Select id="flow-project-id" value={selected} onChange={(event) => setProjectId(event.target.value)}>
            {choices.map((project) => (
              <option key={project.id} value={project.id}>
                {project.name}
              </option>
            ))}
          </Select>
        </div>
        <BasicFieldset value={fields} onChange={setFields} />
        <div>
          <DefinitionEditor id="flow-definition" value={definition} onChange={setDefinition} />
          <DefinitionErrors parseError={parseError} failure={definitionFailure} />
        </div>
        <div>
          <Label htmlFor="flow-note">版本備註（選填）</Label>
          <Input id="flow-note" value={note} maxLength={500} onChange={(event) => setNote(event.target.value)} />
        </div>
        {failure && !definitionFailure ? <FailureNotice result={failure} /> : null}
        <p className="text-ink-3">建立後是草稿，要在流程頁按「啟用」才會推送到 n8n。</p>
        <div className="flex gap-2">
          <Button type="submit" disabled={busy}>
            {busy ? "建立中…" : "建立流程"}
          </Button>
          <Button variant="text" disabled={busy} onClick={() => router.push("/automation/flows")}>
            取消
          </Button>
        </div>
      </form>
    </Copy>
  );
}

/** 編輯基本資料（不含定義；定義在流程頁「儲存為新版本」）。只送有變更的欄位。 */
export function FlowEditForm({ flowId }: { flowId: string }) {
  return (
    <RequireAutomationRead>
      <EditLoader flowId={flowId} />
    </RequireAutomationRead>
  );
}

function EditLoader({ flowId }: { flowId: string }) {
  const flow = useLoader(() => getFlow(flowId), [flowId]);
  if (flow.state.status === "loading") return <LoadingState />;
  if (flow.state.status === "error") {
    return <ErrorState title="無法載入流程">{describeFailure(flow.state.result)}</ErrorState>;
  }
  if (!flow.state.data.can_manage) {
    return <ErrorState title="沒有權限編輯這條流程">只有專案 owner 或 IT Admin 可以管理自動化流程。</ErrorState>;
  }
  return <EditForm flow={flow.state.data} />;
}

function EditForm({ flow }: { flow: FlowData }) {
  const router = useRouter();
  const initial: BasicFields = {
    name: flow.name,
    description: flow.description ?? "",
    trigger: flow.trigger_event_type,
    cron: flow.cron ?? "",
  };
  const [fields, setFields] = React.useState<BasicFields>(initial);
  const [failure, setFailure] = React.useState<Failure | null>(null);
  const [busy, setBusy] = React.useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    const body: FlowUpdate = {};
    if (fields.name.trim() !== flow.name) body.name = fields.name.trim();
    if ((fields.description.trim() || null) !== flow.description) body.description = fields.description.trim() || null;
    if (fields.trigger !== flow.trigger_event_type) body.trigger_event_type = fields.trigger;
    if (cronOf(fields) !== flow.cron) body.cron = cronOf(fields);
    if (Object.keys(body).length === 0) {
      router.push(`/automation/flows/${flow.id}`);
      return;
    }
    setBusy(true);
    setFailure(null);
    const result = await updateFlow(flow.id, body);
    setBusy(false);
    if (result.ok) {
      router.push(`/automation/flows/${flow.id}`);
      return;
    }
    setFailure(result);
  }

  return (
    <Copy paper="white" className="max-w-3xl">
      <form aria-label="編輯流程" className="space-y-4" noValidate onSubmit={(event) => void submit(event)}>
        <p className="text-ink-3">
          專案：{flow.project.name}。流程定義要在流程頁「儲存為新版本」；已啟用的流程改了觸發或 cron 會立即生效。
        </p>
        <BasicFieldset value={fields} onChange={setFields} />
        {failure ? <FailureNotice result={failure} /> : null}
        <div className="flex gap-2">
          <Button type="submit" disabled={busy}>
            {busy ? "儲存中…" : "儲存"}
          </Button>
          <Button variant="text" disabled={busy} onClick={() => router.push(`/automation/flows/${flow.id}`)}>
            取消
          </Button>
        </div>
      </form>
    </Copy>
  );
}
