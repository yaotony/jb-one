"use client";

import type { Application } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { formatDateTime } from "@/components/admin/users-admin";
import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Input, Label } from "@/components/ui/field";
import { ErrorState } from "@/components/ui/state";
import { updateApplication } from "@/lib/applications-api";
import { describeFailure } from "@/lib/projects-api";

import { ApplicationStatusPill, DeploymentPill, RepoPill, versionLabel } from "./application-status";

/** 概覽：基本資料；`can_manage` 時可改名稱與負責人（員工編號，留空＝不改）。 */
export function ApplicationOverview({
  application,
  onUpdated,
}: {
  application: Application;
  onUpdated: (application: Application) => void;
}) {
  const [name, setName] = React.useState(application.name);
  const [ownerEmployeeNo, setOwnerEmployeeNo] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [notice, setNotice] = React.useState<string | null>(null);

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    setNotice(null);
    const trimmedName = name.trim();
    if (!trimmedName) {
      setError("應用名稱不可空白。");
      return;
    }
    const body: { name?: string; owner_employee_no?: string } = {};
    if (trimmedName !== application.name) body.name = trimmedName;
    if (ownerEmployeeNo.trim()) body.owner_employee_no = ownerEmployeeNo.trim();
    if (Object.keys(body).length === 0) {
      setNotice("沒有需要儲存的變更。");
      return;
    }
    setBusy(true);
    const result = await updateApplication(application.id, body);
    setBusy(false);
    if (!result.ok) {
      setError(describeFailure(result));
      return;
    }
    onUpdated(result.data);
    setName(result.data.name);
    setOwnerEmployeeNo("");
    setNotice("已儲存");
  }

  return (
    <div className="space-y-5">
      <Copy paper="white" aria-labelledby="app-overview-title">
        <h2 id="app-overview-title" className="mb-3">
          基本資料
        </h2>
        <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2">
          <dt className="text-ink-3">所屬專案</dt>
          <dd>
            <Link href={`/projects/${application.project_id}`} className="text-ink-2 underline">
              開啟專案
            </Link>
          </dd>
          <dt className="text-ink-3">所屬部門</dt>
          <dd>{application.department.name}</dd>
          <dt className="text-ink-3">負責人</dt>
          <dd>
            {application.owner.username}
            <span className="data ml-2 text-ink-3">{application.owner.employee_no}</span>
          </dd>
          <dt className="text-ink-3">狀態</dt>
          <dd>
            <ApplicationStatusPill status={application.status} />
          </dd>
          <dt className="text-ink-3">目前測試版本</dt>
          <dd className="data">{versionLabel(application.test_version)}</dd>
          <dt className="text-ink-3">最新版本</dt>
          <dd className="data">{versionLabel(application.latest_version)}</dd>
          <dt className="text-ink-3">測試環境狀態</dt>
          <dd>
            <DeploymentPill status={application.test_environment_status} />
          </dd>
          <dt className="text-ink-3">應用 repo</dt>
          <dd>
            <RepoPill status={application.repo.status} />
            {application.gitea_repo ? <span className="data ml-2 text-ink-3">{application.gitea_repo}</span> : null}
          </dd>
          <dt className="text-ink-3">建立時間</dt>
          <dd className="data">{formatDateTime(application.created_at)}</dd>
          <dt className="text-ink-3">最後更新</dt>
          <dd className="data">{formatDateTime(application.updated_at)}</dd>
        </dl>
      </Copy>

      <Copy paper="white" aria-labelledby="app-production-title">
        <h2 id="app-production-title" className="mb-3">
          正式環境
        </h2>
        <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2">
          <dt className="text-ink-3">正式版本</dt>
          <dd className="data">
            {application.current_version === null ? (
              <span className="font-sans text-ink-3">尚未發布</span>
            ) : (
              versionLabel(application.current_version)
            )}
          </dd>
          <dt className="text-ink-3">正式環境狀態</dt>
          <dd>
            <DeploymentPill status={application.production_environment_status} />
          </dd>
          <dt className="text-ink-3">最後部署時間</dt>
          <dd className="data">{formatDateTime(application.production_deployed_at)}</dd>
          <dt className="text-ink-3">首次發布時間</dt>
          <dd className="data">{formatDateTime(application.published_at)}</dd>
        </dl>
      </Copy>

      {application.can_manage ? (
        <Copy paper="white" aria-labelledby="app-edit-title">
          <h2 id="app-edit-title" className="mb-3">
            修改應用
          </h2>
          <form onSubmit={onSubmit} aria-label="修改應用" className="space-y-3" noValidate>
            <div>
              <Label htmlFor="app-name">應用名稱</Label>
              <Input id="app-name" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />
            </div>
            <div>
              <Label htmlFor="app-owner">負責人員工編號</Label>
              <Input
                id="app-owner"
                value={ownerEmployeeNo}
                placeholder="留空＝不更換負責人"
                autoComplete="off"
                className="data"
                onChange={(e) => setOwnerEmployeeNo(e.target.value)}
              />
            </div>
            {error ? <ErrorState title="儲存失敗">{error}</ErrorState> : null}
            {notice ? (
              <p role="status" className="rounded-[var(--radius)] bg-ok-bg px-3 py-2 text-ok">
                {notice}
              </p>
            ) : null}
            <Button type="submit" disabled={busy}>
              {busy ? "儲存中…" : "儲存"}
            </Button>
          </form>
        </Copy>
      ) : null}
    </div>
  );
}
