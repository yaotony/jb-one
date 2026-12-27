"use client";

import type { Application, Project, ProjectMember } from "@jb-one/shared-types";
import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";

import { DeploymentPill, versionLabel } from "@/components/applications/application-status";
import { appHref } from "@/components/runtime/navigation";
import { PageHeader } from "@/components/layout/page-header";
import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Input, Label } from "@/components/ui/field";
import { Pill } from "@/components/ui/pill";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { getProjectApplication } from "@/lib/applications-api";
import {
  addMember,
  archiveProject,
  describeFailure,
  getProject,
  listMembers,
  removeMember,
  updateProject,
  type AuthedClientOptions,
} from "@/lib/projects-api";
import { formatDate, ROLE_LABEL, StatusPill } from "./project-status";
import { VisibilityPanel } from "./visibility-panel";

type LoadState =
  | { phase: "loading" }
  | { phase: "ready"; project: Project; members: ProjectMember[] }
  | { phase: "error"; status: number | null; message: string };

async function fetchDetail(projectId: string, options?: AuthedClientOptions): Promise<LoadState> {
  const [project, members] = await Promise.all([getProject(projectId, options), listMembers(projectId, options)]);
  if (!project.ok) {
    return {
      phase: "error",
      status: project.kind === "http" ? project.status : null,
      message: describeFailure(project),
    };
  }
  if (!members.ok) {
    return { phase: "error", status: members.kind === "http" ? members.status : null, message: describeFailure(members) };
  }
  return { phase: "ready", project: project.data, members: members.data };
}

/** 專案明細：資訊（可編輯）、成員表格（加入／移除）、封存（頁面內二次確認）、右側可見範圍說明。 */
export function ProjectDetail({
  projectId,
  clientOptions,
}: {
  projectId: string;
  clientOptions?: AuthedClientOptions;
}) {
  const [state, setState] = useState<LoadState>({ phase: "loading" });
  // 專案對應的應用；取不到（404、403、其他）就不顯示「應用」區塊，不影響其他內容。
  const [application, setApplication] = useState<Application | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirmingArchive, setConfirmingArchive] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draftName, setDraftName] = useState("");
  const [draftDescription, setDraftDescription] = useState("");
  const [employeeNo, setEmployeeNo] = useState("");

  useEffect(() => {
    let cancelled = false;
    void fetchDetail(projectId, clientOptions).then((next) => {
      if (!cancelled) setState(next);
    });
    return () => {
      cancelled = true;
    };
  }, [projectId, clientOptions]);

  useEffect(() => {
    let cancelled = false;
    void getProjectApplication(projectId, clientOptions).then((result) => {
      if (!cancelled) setApplication(result.ok ? result.data : null);
    });
    return () => {
      cancelled = true;
    };
  }, [projectId, clientOptions]);

  const run = async (action: () => Promise<string | null>) => {
    setBusy(true);
    setActionError(null);
    setNotice(null);
    const failure = await action();
    if (failure) setActionError(failure);
    setBusy(false);
  };

  const reloadMembers = async (project: Project) => {
    const members = await listMembers(projectId, clientOptions);
    if (members.ok) setState({ phase: "ready", project, members: members.data });
  };

  if (state.phase === "loading") {
    return (
      <>
        <PageHeader title="專案明細" />
        <LoadingState label="正在載入專案…" />
      </>
    );
  }

  if (state.phase === "error") {
    const notFound = state.status === 404;
    return (
      <>
        <PageHeader title="專案明細" />
        <ErrorState title={notFound ? "找不到這個專案" : "無法載入專案"}>
          {notFound
            ? "專案不存在，或你不是它的成員、也不在管理範圍內。"
            : state.message}{" "}
          <Link href="/projects" className="text-ink-2 underline">
            回到專案列表
          </Link>
        </ErrorState>
      </>
    );
  }

  const { project, members } = state;
  const archived = project.status === "archived";
  const canWrite = project.can_write && !archived;

  const startEdit = () => {
    setDraftName(project.name);
    setDraftDescription(project.description ?? "");
    setEditing(true);
    setActionError(null);
  };

  const saveEdit = (event: FormEvent) => {
    event.preventDefault();
    if (!draftName.trim()) {
      setActionError("專案名稱不可空白。");
      return;
    }
    void run(async () => {
      const result = await updateProject(
        projectId,
        { name: draftName.trim(), description: draftDescription.trim() || null },
        clientOptions,
      );
      if (!result.ok) return describeFailure(result);
      setState({ phase: "ready", project: result.data, members });
      setEditing(false);
      setNotice("專案資訊已更新。");
      return null;
    });
  };

  const confirmArchive = () =>
    void run(async () => {
      const result = await archiveProject(projectId, clientOptions);
      if (!result.ok) return describeFailure(result);
      setState({ phase: "ready", project: result.data, members });
      setConfirmingArchive(false);
      setNotice("專案已封存。它不會出現在預設列表，到列表選「已封存」可以查看。");
      return null;
    });

  const submitMember = (event: FormEvent) => {
    event.preventDefault();
    const value = employeeNo.trim();
    if (!value) {
      setActionError("請輸入要加入的員工編號。");
      return;
    }
    void run(async () => {
      const result = await addMember(projectId, { employee_no: value }, clientOptions);
      if (!result.ok) return describeFailure(result);
      setEmployeeNo("");
      setNotice(`已加入 ${result.data.username}。`);
      await reloadMembers({ ...project, member_count: project.member_count + 1 });
      return null;
    });
  };

  const remove = (member: ProjectMember) =>
    void run(async () => {
      const result = await removeMember(projectId, member.user_id, clientOptions);
      if (!result.ok) return describeFailure(result);
      setNotice(`已將 ${member.username} 移出專案。`);
      await reloadMembers({ ...project, member_count: Math.max(project.member_count - 1, 0) });
      return null;
    });

  return (
    <>
      <PageHeader title={project.name} />
      <div className="-mt-2 mb-5 flex flex-wrap gap-2">
        <Button asChild>
          <Link href={`/projects/${encodeURIComponent(project.id)}/workspace`}>開啟 AI 開發工作區</Link>
        </Button>
        <Button variant="secondary" asChild>
          <Link href={`/projects/${encodeURIComponent(project.id)}/application`}>應用程式中心</Link>
        </Button>
      </div>
      {actionError ? <ErrorState title="操作失敗" className="mb-4">{actionError}</ErrorState> : null}
      {notice ? (
        <p role="status" className="mb-4 rounded-[var(--radius)] bg-ok-bg px-3 py-2 text-ok">
          {notice}
        </p>
      ) : null}

      <div className="grid items-start gap-5 wide:grid-cols-[minmax(0,1fr)_340px]">
        <div className="space-y-5">
          <Copy paper="white" aria-labelledby="project-info-title">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
              <h2 id="project-info-title">專案資訊</h2>
              <div className="flex gap-2">
                {canWrite && !editing ? (
                  <Button variant="secondary" onClick={startEdit} disabled={busy}>
                    編輯資訊
                  </Button>
                ) : null}
                {canWrite && !confirmingArchive ? (
                  <Button variant="secondary" onClick={() => setConfirmingArchive(true)} disabled={busy}>
                    封存專案
                  </Button>
                ) : null}
              </div>
            </div>

            {editing ? (
              <form className="space-y-3" aria-label="編輯專案資訊" onSubmit={saveEdit} noValidate>
                <div>
                  <Label htmlFor="edit-name">專案名稱</Label>
                  <Input id="edit-name" value={draftName} maxLength={200} onChange={(e) => setDraftName(e.target.value)} />
                </div>
                <div>
                  <Label htmlFor="edit-description">說明</Label>
                  <textarea
                    id="edit-description"
                    rows={4}
                    maxLength={5000}
                    className="field-input"
                    value={draftDescription}
                    onChange={(e) => setDraftDescription(e.target.value)}
                  />
                </div>
                <div className="flex gap-2">
                  <Button type="submit" disabled={busy}>儲存</Button>
                  <Button variant="text" onClick={() => setEditing(false)} disabled={busy}>取消</Button>
                </div>
              </form>
            ) : (
              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2">
                <dt className="text-ink-3">狀態</dt>
                <dd><StatusPill status={project.status} /></dd>
                <dt className="text-ink-3">所屬部門</dt>
                <dd>{project.department.name}</dd>
                <dt className="text-ink-3">擁有者</dt>
                <dd>
                  <span className="data">{project.owner.employee_no}</span>
                  <span className="ml-2">{project.owner.username}</span>
                </dd>
                <dt className="text-ink-3">建立日</dt>
                <dd className="data">{formatDate(project.created_at)}</dd>
                <dt className="text-ink-3">說明</dt>
                <dd className="whitespace-pre-wrap">{project.description || <span className="text-ink-3">（沒有說明）</span>}</dd>
              </dl>
            )}

            {confirmingArchive ? (
              <div role="alertdialog" aria-labelledby="archive-title" className="mt-4 rounded-[var(--radius)] border border-stamp/60 bg-copy2 p-3">
                <p id="archive-title" className="font-bold">確定要封存「{project.name}」？</p>
                <p className="mt-1 text-ink-2">
                  封存後專案不會出現在預設列表，也不能再修改資訊或異動成員。成員仍可在列表選「已封存」查看。
                </p>
                <div className="mt-3 flex gap-2">
                  <Button variant="danger" onClick={confirmArchive} disabled={busy}>確認封存</Button>
                  <Button variant="text" onClick={() => setConfirmingArchive(false)} disabled={busy}>取消</Button>
                </div>
              </div>
            ) : null}
          </Copy>

          {application ? (
            <Copy paper="white" aria-labelledby="project-application-title">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
                <h2 id="project-application-title">應用</h2>
                <div className="flex flex-wrap items-center gap-3">
                  <Link href={`/applications/${encodeURIComponent(application.id)}`} className="text-ink-2 underline">
                    應用資訊
                  </Link>
                  {application.test_version_id ? (
                    <Link href={appHref(application.code, "test")} className="text-ink-2 underline">
                      開啟測試環境
                    </Link>
                  ) : null}
                </div>
              </div>
              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2">
                <dt className="text-ink-3">名稱</dt>
                <dd>
                  {application.name}
                  <span className="data ml-2 text-ink-3">{application.code}</span>
                </dd>
                <dt className="text-ink-3">目前測試版本</dt>
                <dd className="data">{versionLabel(application.test_version)}</dd>
                <dt className="text-ink-3">測試環境狀態</dt>
                <dd>
                  <DeploymentPill status={application.test_environment_status} />
                </dd>
              </dl>
            </Copy>
          ) : null}

          <Copy paper="white" aria-labelledby="members-title">
            <h2 id="members-title" className="mb-3">
              專案成員 <span className="data text-ink-3">{members.length}</span>
            </h2>
            <table className="w-full border-collapse text-left">
              <thead>
                <tr className="text-xs text-ink-2">
                  <th scope="col" className="py-1.5 pr-3 font-medium">員編</th>
                  <th scope="col" className="py-1.5 pr-3 font-medium">帳號</th>
                  <th scope="col" className="py-1.5 pr-3 font-medium">Email</th>
                  <th scope="col" className="py-1.5 pr-3 font-medium">角色</th>
                  <th scope="col" className="py-1.5 pr-3 text-right font-medium">加入日</th>
                  <th scope="col" className="py-1.5 text-right font-medium"><span className="sr-only">操作</span></th>
                </tr>
              </thead>
              <tbody>
                {members.map((member) => (
                  <tr key={member.user_id} className="border-t border-dashed border-rule hover:bg-copy4">
                    <td className="data py-2 pr-3">{member.employee_no}</td>
                    <td className="py-2 pr-3">{member.username}</td>
                    <td className="data py-2 pr-3">{member.email}</td>
                    <td className="py-2 pr-3">
                      <Pill tone={member.role === "owner" ? "warn" : "gray"}>{ROLE_LABEL[member.role]}</Pill>
                    </td>
                    <td className="data py-2 pr-3 text-right">{formatDate(member.created_at)}</td>
                    <td className="py-2 text-right">
                      {canWrite && member.user_id !== project.owner.id ? (
                        <Button
                          variant="text"
                          aria-label={`移除 ${member.username}`}
                          onClick={() => remove(member)}
                          disabled={busy}
                        >
                          移除
                        </Button>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>

            {canWrite ? (
              <>
                <hr className="tear my-4" />
                <form className="flex flex-wrap items-end gap-3" aria-label="加入成員" onSubmit={submitMember} noValidate>
                  <div className="min-w-[200px] flex-1">
                    <Label htmlFor="member-employee-no">員工編號</Label>
                    <Input
                      id="member-employee-no"
                      value={employeeNo}
                      onChange={(e) => setEmployeeNo(e.target.value)}
                      autoComplete="off"
                    />
                  </div>
                  <Button type="submit" disabled={busy}>加入成員</Button>
                </form>
              </>
            ) : (
              <p className="mt-3 text-xs text-ink-3">
                {archived ? "已封存的專案不能異動成員。" : "只有專案擁有者與管理者可以異動成員。"}
              </p>
            )}
          </Copy>
        </div>

        <VisibilityPanel />
      </div>
    </>
  );
}
