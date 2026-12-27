"use client";

import type { AppSecretItem, AppSecretsData, DeploymentEnvironment } from "@jb-one/shared-types";
import * as React from "react";

import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useCan } from "@/components/admin/use-can";
import { useLoader } from "@/components/admin/use-loader";
import { formatDateTime } from "@/components/admin/users-admin";
import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Input, Label } from "@/components/ui/field";
import { Pill } from "@/components/ui/pill";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { getAppSecrets, updateAppSecrets } from "@/lib/applications-api";
import { describeFailure } from "@/lib/projects-api";

import { DASH } from "./application-status";

/** 只有 IT Admin、System Admin 有這個權限碼（`GET|PUT /applications/{id}/secrets`）。 */
export const SECRETS_PERMISSION = "app_secrets.manage";

/**
 * 應用憑證設定（P4-g 第二部分）：列出程式碼服務 manifest 宣告的憑證名稱與是否已設定。
 * 值只進不出：輸入框是 password、送出後清空，API 與畫面都不會回顯明文；刪除要在頁內二次確認。
 */
export function ApplicationSecrets({ applicationId }: { applicationId: string }) {
  const allowed = useCan(SECRETS_PERMISSION);
  if (!allowed) {
    return (
      <ErrorState title="你沒有權限查看應用憑證">
        只有 IT Admin 或系統管理員可以設定應用憑證；需要的話請洽 IT Admin。
      </ErrorState>
    );
  }
  return (
    <div className="space-y-4">
      <p className="text-ink-3">測試環境與正式環境的憑證各自獨立；正式環境的憑證只注入正式環境的服務。</p>
      <div className="grid grid-cols-2 items-start gap-5 max-tablet:grid-cols-1">
        <SecretsPanel applicationId={applicationId} environment="test" />
        <SecretsPanel applicationId={applicationId} environment="production" />
      </div>
    </div>
  );
}

const ENV_TITLE: Record<DeploymentEnvironment, string> = { test: "測試環境", production: "正式環境" };

/** 單一環境的憑證區塊：各自載入、各自編輯與送出，互不影響。 */
function SecretsPanel({
  applicationId,
  environment,
}: {
  applicationId: string;
  environment: DeploymentEnvironment;
}) {
  const title = ENV_TITLE[environment];
  return (
    <Copy paper="white" aria-label={`${title}憑證`} className="min-w-0 space-y-3">
      <h2>{title}</h2>
      <SecretsBody applicationId={applicationId} environment={environment} title={title} />
    </Copy>
  );
}

function SecretsBody({
  applicationId,
  environment,
  title,
}: {
  applicationId: string;
  environment: DeploymentEnvironment;
  title: string;
}) {
  const loader = useLoader(() => getAppSecrets(applicationId, environment), [applicationId, environment]);
  const [saved, setSaved] = React.useState<AppSecretsData | null>(null);
  const [drafts, setDrafts] = React.useState<Record<string, string>>({});
  const [busyName, setBusyName] = React.useState<string | null>(null);
  const [removing, setRemoving] = React.useState<string | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [notice, setNotice] = React.useState<string | null>(null);

  const state = loader.state;
  if (state.status === "loading") return <LoadingState label={`正在載入${title}憑證…`} />;
  if (state.status === "error") return <ErrorState title={`無法載入${title}憑證`}>{describeFailure(state.result)}</ErrorState>;
  const data = saved ?? state.data;

  async function submit(name: string, value: string | null) {
    setBusyName(name);
    setError(null);
    setNotice(null);
    const result = await updateAppSecrets(applicationId, environment, { secrets: { [name]: value } });
    setBusyName(null);
    if (!result.ok) {
      setError(describeFailure(result));
      return;
    }
    setSaved(result.data);
    setDrafts((current) => ({ ...current, [name]: "" }));
    setRemoving(null);
    setNotice(
      value === null
        ? `已清除 ${name}`
        : result.data.missing.length === 0
          ? `已設定 ${name}；憑證已補齊，等待中的部署會自動重新部署`
          : `已設定 ${name}`,
    );
  }

  if (data.items.length === 0) {
    return (
      <EmptyState title={`這個應用在${title}沒有需要設定的憑證`}>
        程式碼服務的 jb-one.manifest.json 宣告 required_secrets 之後，名稱會列在這裡。
      </EmptyState>
    );
  }

  return (
    <div className="space-y-4">
      {data.missing.length > 0 ? (
        <Copy paper="pink" aria-label={`${title}缺少的憑證`} role="status" className="p-3">
          <p>
            還缺 <span className="data">{data.missing.length}</span> 個憑證：
            <span className="data">{data.missing.join("、")}</span>。補齊後，等待憑證的部署會自動重新部署。
          </p>
        </Copy>
      ) : null}
      {error ? (
        <ErrorState title={`無法儲存${title}憑證`}>{error}</ErrorState>
      ) : null}
      {notice ? (
        <p role="status" className="text-ok">
          {notice}
        </p>
      ) : null}

      <Table aria-label={`${title}應用憑證`}>
        <thead>
          <tr>
            <Th>名稱</Th>
            <Th>使用的服務</Th>
            <Th>狀態</Th>
            <Th>更新</Th>
            <Th>設定新值</Th>
          </tr>
        </thead>
        <tbody>
          {data.items.map((item) => (
            <SecretRow
              key={item.name}
              environment={environment}
              item={item}
              canEdit={data.can_edit}
              draft={drafts[item.name] ?? ""}
              busy={busyName === item.name}
              disabled={busyName !== null}
              removing={removing === item.name}
              onDraft={(value) => setDrafts((current) => ({ ...current, [item.name]: value }))}
              onSave={() => void submit(item.name, drafts[item.name] ?? "")}
              onAskRemove={() => setRemoving(item.name)}
              onCancelRemove={() => setRemoving(null)}
              onRemove={() => void submit(item.name, null)}
            />
          ))}
        </tbody>
      </Table>
      <p className="text-ink-3">憑證值以加密方式儲存，儲存後不會再顯示；要更換就直接輸入新值。</p>
    </div>
  );
}

function SecretRow({
  environment,
  item,
  canEdit,
  draft,
  busy,
  disabled,
  removing,
  onDraft,
  onSave,
  onAskRemove,
  onCancelRemove,
  onRemove,
}: {
  environment: DeploymentEnvironment;
  item: AppSecretItem;
  canEdit: boolean;
  draft: string;
  busy: boolean;
  disabled: boolean;
  removing: boolean;
  onDraft: (value: string) => void;
  onSave: () => void;
  onAskRemove: () => void;
  onCancelRemove: () => void;
  onRemove: () => void;
}) {
  const inputId = `secret-${environment}-${item.name}`;
  return (
    <Tr>
      <Td className="data font-bold">{item.name}</Td>
      <Td className="data">{item.required_by.length ? item.required_by.join("、") : DASH}</Td>
      <Td>
        <Pill tone={item.is_set ? "ok" : "warn"}>{item.is_set ? "已設定" : "尚未設定"}</Pill>
      </Td>
      <Td className="data whitespace-nowrap">
        {item.updated_at ? (
          <>
            {formatDateTime(item.updated_at)}
            {item.updated_by ? <span className="text-ink-3">・{item.updated_by.username}</span> : null}
          </>
        ) : (
          <span className="text-ink-3">{DASH}</span>
        )}
      </Td>
      <Td>
        {canEdit ? (
          removing ? (
            <div role="group" aria-label={`確認清除 ${item.name}`} className="flex flex-wrap items-center gap-2">
              <span>確定清除 {item.name}？使用它的服務下次部署會因缺少憑證而等待。</span>
              <Button variant="danger" disabled={disabled} onClick={onRemove}>
                確認清除
              </Button>
              <Button variant="secondary" disabled={disabled} onClick={onCancelRemove}>
                取消
              </Button>
            </div>
          ) : (
            <form
              className="flex flex-wrap items-end gap-2"
              onSubmit={(event) => {
                event.preventDefault();
                if (draft !== "") onSave();
              }}
            >
              <div className="min-w-[180px] flex-1">
                <Label htmlFor={inputId} className="sr-only">
                  {item.name} 的新值
                </Label>
                <Input
                  id={inputId}
                  type="password"
                  autoComplete="new-password"
                  value={draft}
                  maxLength={8192}
                  placeholder={item.is_set ? "已設定；輸入新值可更換" : "輸入值"}
                  onChange={(event) => onDraft(event.target.value)}
                />
              </div>
              <Button type="submit" disabled={disabled || draft === ""}>
                {busy ? "儲存中…" : item.is_set ? "更換" : "設定"}
              </Button>
              {item.is_set ? (
                <Button variant="text" disabled={disabled} onClick={onAskRemove} aria-label={`清除 ${item.name}`}>
                  清除
                </Button>
              ) : null}
            </form>
          )
        ) : (
          <span className="text-ink-3">沒有編輯權限</span>
        )}
      </Td>
    </Tr>
  );
}
