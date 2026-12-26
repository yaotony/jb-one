"use client";

import {
  INTEGRATIONS_NOT_CONFIGURED,
  type ConnectionItem,
  type ConnectionStatus,
  type ConnectionType,
} from "@jb-one/shared-types";
import * as React from "react";

import { formatDateTime } from "@/components/admin/users-admin";
import { ConfirmBar, FailureNotice, Select } from "@/components/admin/form-bits";
import { RowActions, Table, Td, Th, Tr } from "@/components/admin/table";
import { useCan } from "@/components/admin/use-can";
import { useLoader } from "@/components/admin/use-loader";
import { useAuth } from "@/components/auth/auth-provider";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/field";
import { Pill } from "@/components/ui/pill";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/admin-api";
import type { ApiResult } from "@/lib/api-client";
import { deleteConnection, listAllProjects, listConnections, testConnection } from "@/lib/integrations-api";

import { ConnectionForm, TYPE_LABELS } from "./connection-form";

type Failure = Extract<ApiResult<unknown>, { ok: false }>;
type PanelState = { kind: "create" } | { kind: "edit"; connection: ConnectionItem } | null;
type Banner = { tone: "ok" | "bad"; text: string } | null;

const NOT_CONFIGURED_MESSAGE = "尚未設定憑證加密金鑰，請 IT Admin 設定 INTEGRATIONS_ENCRYPTION_KEY 後重新啟動";

const isNotConfigured = (result: Failure) =>
  result.kind === "http" && result.status === 503 && result.error.code === INTEGRATIONS_NOT_CONFIGURED;

/** API 整合頁：需要 `integrations.manage`（System Admin、IT Admin）；沒有權限時完全不呼叫 API。 */
export function IntegrationsAdmin() {
  const { status } = useAuth();
  const canManage = useCan("integrations.manage");
  if (status === "loading") return <LoadingState />;
  if (!canManage) {
    return (
      <ErrorState title="沒有權限管理 API 整合">
        只有 System Admin 與 IT Admin 可以管理外部連線。
      </ErrorState>
    );
  }
  return <ConnectionTable />;
}

function ConnectionTable() {
  const [type, setType] = React.useState<ConnectionType | "">("");
  const [connectionStatus, setConnectionStatus] = React.useState<ConnectionStatus | "">("");
  const [projectId, setProjectId] = React.useState("");
  const connections = useLoader(
    () => listConnections({ type, status: connectionStatus, projectId }),
    [type, connectionStatus, projectId],
  );
  const projects = useLoader(() => listAllProjects(), []);
  const projectList = projects.state.status === "ready" ? projects.state.data : [];

  const [panel, setPanel] = React.useState<PanelState>(null);
  const [deleting, setDeleting] = React.useState<ConnectionItem | null>(null);
  const [busy, setBusy] = React.useState<string | null>(null);
  const [banner, setBanner] = React.useState<Banner>(null);
  const [failure, setFailure] = React.useState<Failure | null>(null);

  async function runTest(connection: ConnectionItem) {
    setBusy(connection.id);
    setBanner(null);
    setFailure(null);
    const result = await testConnection(connection.id);
    setBusy(null);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    setBanner({
      tone: result.data.ok ? "ok" : "bad",
      text: `「${connection.name}」${result.data.ok ? "測試成功" : "測試失敗"}：${result.data.message}`,
    });
    connections.reload();
  }

  async function confirmDelete(connection: ConnectionItem) {
    setBusy(connection.id);
    setBanner(null);
    setFailure(null);
    const result = await deleteConnection(connection.id);
    setBusy(null);
    setDeleting(null);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    setBanner({ tone: "ok", text: `已刪除連線「${connection.name}」` });
    connections.reload();
  }

  const projectName = (id: string) => projectList.find((project) => project.id === id)?.name ?? id;

  if (connections.state.status === "error" && isNotConfigured(connections.state.result)) {
    return <ErrorState title="外部連線尚未啟用">{NOT_CONFIGURED_MESSAGE}</ErrorState>;
  }

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
        <div className="flex flex-wrap items-end gap-3">
          <div>
            <Label htmlFor="if-type">類型</Label>
            <Select id="if-type" value={type} onChange={(e) => setType(e.target.value as ConnectionType | "")}>
              <option value="">全部類型</option>
              {(Object.keys(TYPE_LABELS) as ConnectionType[]).map((key) => (
                <option key={key} value={key}>
                  {TYPE_LABELS[key]}
                </option>
              ))}
            </Select>
          </div>
          <div>
            <Label htmlFor="if-status">狀態</Label>
            <Select
              id="if-status"
              value={connectionStatus}
              onChange={(e) => setConnectionStatus(e.target.value as ConnectionStatus | "")}
            >
              <option value="">全部狀態</option>
              <option value="active">啟用中</option>
              <option value="disabled">已停用</option>
            </Select>
          </div>
          <div>
            <Label htmlFor="if-project">Project</Label>
            <Select id="if-project" value={projectId} onChange={(e) => setProjectId(e.target.value)}>
              <option value="">全部 Project</option>
              {projectList.map((project) => (
                <option key={project.id} value={project.id}>
                  {project.name}
                </option>
              ))}
            </Select>
          </div>
        </div>
        <Button onClick={() => setPanel({ kind: "create" })}>新增連線</Button>
      </div>

      {banner ? (
        <p
          role={banner.tone === "ok" ? "status" : "alert"}
          className={`mb-3 rounded-[var(--radius)] px-3 py-2 ${banner.tone === "ok" ? "bg-ok-bg text-ok" : "bg-bad-bg text-bad"}`}
        >
          {banner.text}
        </p>
      ) : null}
      {failure ? (
        <div className="mb-3">
          <FailureNotice result={failure} />
        </div>
      ) : null}
      {deleting ? (
        <ConfirmBar
          title={`刪除連線「${deleting.name}」？`}
          confirmLabel="確定刪除"
          busy={busy === deleting.id}
          onConfirm={() => void confirmDelete(deleting)}
          onCancel={() => setDeleting(null)}
        >
          刪除後憑證一併銷毀、無法復原。
        </ConfirmBar>
      ) : null}

      {connections.state.status === "loading" ? <LoadingState label="正在載入連線…" /> : null}
      {connections.state.status === "error" ? (
        <ErrorState title="無法載入連線">{describeFailure(connections.state.result)}</ErrorState>
      ) : null}
      {connections.state.status === "ready" ? (
        connections.state.data.length === 0 ? (
          <EmptyState title="沒有符合的連線">
            {type || connectionStatus || projectId
              ? "換個篩選條件，或新增一條連線。"
              : "按「新增連線」建立第一條外部連線。"}
          </EmptyState>
        ) : (
          <Table aria-label="外部連線清單">
            <thead>
              <tr>
                <Th>名稱</Th>
                <Th>類型</Th>
                <Th>狀態</Th>
                <Th numeric>允許 Project</Th>
                <Th>最後測試</Th>
                <Th className="text-right">操作</Th>
              </tr>
            </thead>
            <tbody>
              {connections.state.data.map((connection) => (
                <Tr key={connection.id} data-testid={`connection-${connection.name}`}>
                  <Td>
                    <span className="font-bold">{connection.name}</span>
                    {connection.credentials_set ? (
                      <span className="data block text-xs text-ink-3">憑證 {connection.credential_hint}</span>
                    ) : null}
                  </Td>
                  <Td>{TYPE_LABELS[connection.type]}</Td>
                  <Td>
                    {connection.status === "active" ? (
                      <Pill tone="ok">啟用中</Pill>
                    ) : (
                      <Pill tone="warn">已停用</Pill>
                    )}
                  </Td>
                  <Td numeric title={connection.allowed_project_ids.map(projectName).join("、") || undefined}>
                    {connection.allowed_project_ids.length}
                  </Td>
                  <Td>
                    {connection.last_tested_at === null ? (
                      <span className="text-ink-3">尚未測試</span>
                    ) : (
                      <span className="flex items-center gap-2" title={connection.last_test_message ?? undefined}>
                        <span className="data whitespace-nowrap">{formatDateTime(connection.last_tested_at)}</span>
                        {connection.last_test_ok ? (
                          <Pill tone="ok">成功</Pill>
                        ) : (
                          <Pill tone="bad">失敗</Pill>
                        )}
                      </span>
                    )}
                  </Td>
                  <Td>
                    <RowActions>
                      <Button
                        variant="text"
                        disabled={busy === connection.id}
                        aria-label={`測試連線 ${connection.name}`}
                        onClick={() => void runTest(connection)}
                      >
                        測試連線
                      </Button>
                      <Button
                        variant="text"
                        aria-label={`編輯 ${connection.name}`}
                        onClick={() => setPanel({ kind: "edit", connection })}
                      >
                        編輯
                      </Button>
                      <Button
                        variant="text"
                        aria-label={`刪除 ${connection.name}`}
                        onClick={() => setDeleting(connection)}
                      >
                        刪除
                      </Button>
                    </RowActions>
                  </Td>
                </Tr>
              ))}
            </tbody>
          </Table>
        )
      ) : null}

      {panel ? (
        <ConnectionForm
          // 換一條連線就重建表單狀態
          key={panel.kind === "edit" ? panel.connection.id : "create"}
          connection={panel.kind === "edit" ? panel.connection : null}
          projects={projectList}
          projectsFailed={projects.state.status === "error"}
          onClose={() => setPanel(null)}
          onSaved={(message) => {
            setPanel(null);
            setFailure(null);
            setBanner({ tone: "ok", text: message });
            connections.reload();
          }}
        />
      ) : null}
    </div>
  );
}
