"use client";

import type {
  DepartmentItem,
  RoleItem,
  UserItem,
  UserSortKey,
  UserStatus,
} from "@jb-one/shared-types";
import { Upload, UserPlus } from "lucide-react";
import * as React from "react";

import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { Pill } from "@/components/ui/pill";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import {
  createUser,
  describeFailure,
  importUsers,
  listDepartments,
  listRoles,
  listUsers,
  unbindSso,
  updateUser,
  type ListUsersQuery,
} from "@/lib/admin-api";
import type { ApiResult } from "@/lib/api-client";

import { ConfirmBar, Checkbox, FailureNotice, Select } from "./form-bits";
import { useCan } from "./use-can";
import { SidePanel } from "./side-panel";
import { RowActions, Table, Td, Th, Tr } from "./table";
import { useLoader } from "./use-loader";

const PAGE_SIZE = 20;

export function formatDateTime(value: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function departmentLabel(department: DepartmentItem): string {
  return `${"　".repeat(department.depth)}${department.name}（${department.code}）`;
}

type PanelState = { kind: "create" } | { kind: "edit"; user: UserItem } | { kind: "import" } | null;
type Confirm =
  | { kind: "disable"; user: UserItem }
  | { kind: "unbind"; user: UserItem }
  | null;

export function UsersAdmin() {
  const canManage = useCan("users.manage");
  const [q, setQ] = React.useState("");
  const [appliedQ, setAppliedQ] = React.useState("");
  const [departmentId, setDepartmentId] = React.useState("");
  const [status, setStatus] = React.useState<UserStatus | "">("");
  const [page, setPage] = React.useState(1);
  const [sort, setSort] = React.useState<UserSortKey>("employee_no");
  const [descending, setDescending] = React.useState(false);
  const [panel, setPanel] = React.useState<PanelState>(null);
  const [confirm, setConfirm] = React.useState<Confirm>(null);
  const [confirmBusy, setConfirmBusy] = React.useState(false);
  const [notice, setNotice] = React.useState<string | null>(null);
  const [actionError, setActionError] = React.useState<string | null>(null);

  const departments = useLoader(() => listDepartments(), []);
  const roles = useLoader(() => listRoles(), []);
  const query: ListUsersQuery = {
    page,
    pageSize: PAGE_SIZE,
    sort,
    descending,
    q: appliedQ,
    departmentId,
    status,
  };
  const users = useLoader(
    () => listUsers(query),
    [page, sort, descending, appliedQ, departmentId, status],
  );

  const departmentList = departments.state.status === "ready" ? departments.state.data : [];
  const roleList = roles.state.status === "ready" ? roles.state.data : [];

  function toggleSort(key: UserSortKey) {
    if (sort === key) setDescending((value) => !value);
    else {
      setSort(key);
      setDescending(false);
    }
    setPage(1);
  }

  function onSearch(event: React.FormEvent) {
    event.preventDefault();
    setAppliedQ(q);
    setPage(1);
  }

  async function runConfirm() {
    if (!confirm) return;
    setConfirmBusy(true);
    setActionError(null);
    const result =
      confirm.kind === "disable"
        ? await updateUser(confirm.user.id, { status: "disabled" })
        : await unbindSso(confirm.user.id);
    setConfirmBusy(false);
    if (!result.ok) {
      setActionError(describeFailure(result));
      setConfirm(null);
      return;
    }
    setNotice(
      confirm.kind === "disable"
        ? `已停用 ${confirm.user.username}`
        : `已解除 ${confirm.user.username} 的 SSO 綁定`,
    );
    setConfirm(null);
    users.reload();
  }

  async function enable(user: UserItem) {
    setActionError(null);
    const result = await updateUser(user.id, { status: "active" });
    if (!result.ok) {
      setActionError(describeFailure(result));
      return;
    }
    setNotice(`已啟用 ${user.username}`);
    users.reload();
  }

  function saved(message: string) {
    setPanel(null);
    setNotice(message);
    users.reload();
  }

  const total = users.state.status === "ready" ? users.state.data.meta.total : 0;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
        <form onSubmit={onSearch} role="search" aria-label="搜尋使用者" className="flex flex-wrap items-end gap-2">
          <div>
            <Label htmlFor="user-q">搜尋</Label>
            <Input
              id="user-q"
              type="search"
              placeholder="姓名、員工編號、email"
              value={q}
              onChange={(event) => setQ(event.target.value)}
              className="w-60"
            />
          </div>
          <div>
            <Label htmlFor="user-department">部門</Label>
            <Select
              id="user-department"
              value={departmentId}
              onChange={(event) => {
                setDepartmentId(event.target.value);
                setPage(1);
              }}
            >
              <option value="">全部部門</option>
              {departmentList.map((department) => (
                <option key={department.id} value={department.id}>
                  {departmentLabel(department)}
                </option>
              ))}
            </Select>
          </div>
          <div>
            <Label htmlFor="user-status">狀態</Label>
            <Select
              id="user-status"
              value={status}
              onChange={(event) => {
                setStatus(event.target.value as UserStatus | "");
                setPage(1);
              }}
            >
              <option value="">全部狀態</option>
              <option value="active">啟用</option>
              <option value="disabled">停用</option>
            </Select>
          </div>
          <Button type="submit" variant="secondary">
            搜尋
          </Button>
        </form>
        {canManage ? (
        <div className="flex gap-2">
          <Button variant="secondary" onClick={() => setPanel({ kind: "import" })}>
            <Upload aria-hidden="true" />
            匯入 CSV
          </Button>
          <Button onClick={() => setPanel({ kind: "create" })}>
            <UserPlus aria-hidden="true" />
            新增使用者
          </Button>
        </div>
        ) : null}
      </div>

      {notice ? (
        <p role="status" className="mb-3 rounded-[var(--radius)] bg-ok-bg px-3 py-2 text-ok">
          {notice}
        </p>
      ) : null}
      {actionError ? (
        <ErrorState title="操作失敗" className="mb-3">
          {actionError}
        </ErrorState>
      ) : null}
      {confirm ? (
        <ConfirmBar
          title={
            confirm.kind === "disable"
              ? `確定要停用 ${confirm.user.username}（${confirm.user.employee_no}）嗎？`
              : `確定要解除 ${confirm.user.username}（${confirm.user.employee_no}）的 SSO 綁定嗎？`
          }
          confirmLabel={confirm.kind === "disable" ? "確認停用" : "確認解除綁定"}
          busy={confirmBusy}
          onConfirm={runConfirm}
          onCancel={() => setConfirm(null)}
        >
          {confirm.kind === "disable"
            ? "停用後這位使用者會立即被登出，也無法再登入。可以隨時重新啟用。"
            : "解除後，下次用 Microsoft 帳號登入時會重新以 email 綁定。這個動作會寫入稽核紀錄。"}
        </ConfirmBar>
      ) : null}

      {users.state.status === "loading" ? <LoadingState /> : null}
      {users.state.status === "error" ? (
        <ErrorState title="無法載入使用者">{describeFailure(users.state.result)}</ErrorState>
      ) : null}
      {users.state.status === "ready" ? (
        users.state.data.items.length === 0 ? (
          <EmptyState title="沒有符合條件的使用者">
            {appliedQ || departmentId || status
              ? "換個搜尋條件，或清除篩選再試一次。"
              : "尚未建立任何使用者。可以新增，或匯入 CSV。"}
          </EmptyState>
        ) : (
          <>
            <Table aria-label="使用者列表">
              <thead>
                <tr>
                  <SortableTh label="員工編號" sortKey="employee_no" {...{ sort, descending, toggleSort }} />
                  <SortableTh label="姓名" sortKey="username" {...{ sort, descending, toggleSort }} />
                  <SortableTh label="Email" sortKey="email" {...{ sort, descending, toggleSort }} />
                  <SortableTh label="部門" sortKey="department" {...{ sort, descending, toggleSort }} />
                  <Th>角色</Th>
                  <SortableTh label="狀態" sortKey="status" {...{ sort, descending, toggleSort }} />
                  <SortableTh label="最後登入" sortKey="last_login_at" {...{ sort, descending, toggleSort }} />
                  {canManage ? <Th className="text-right">操作</Th> : null}
                </tr>
              </thead>
              <tbody>
                {users.state.data.items.map((user) => (
                  <Tr key={user.id}>
                    <Td className="data">{user.employee_no}</Td>
                    <Td>{user.username}</Td>
                    <Td className="break-all">{user.email}</Td>
                    <Td>{user.department.name}</Td>
                    <Td>
                      <div className="flex flex-wrap gap-1">
                        {user.roles.length === 0 ? <span className="text-ink-3">—</span> : null}
                        {user.roles.map((role) => (
                          <Pill key={role.code} tone="gray">
                            {role.name}
                          </Pill>
                        ))}
                      </div>
                    </Td>
                    <Td>
                      <div className="flex flex-wrap gap-1">
                        <Pill tone={user.status === "active" ? "ok" : "gray"}>
                          {user.status === "active" ? "啟用" : "停用"}
                        </Pill>
                        {user.sso_bound ? <Pill tone="info">SSO</Pill> : null}
                      </div>
                    </Td>
                    <Td className="data whitespace-nowrap">{formatDateTime(user.last_login_at)}</Td>
                    {canManage ? (
                    <Td>
                      <RowActions>
                        <Button variant="text" onClick={() => setPanel({ kind: "edit", user })}>
                          編輯
                        </Button>
                        {user.status === "active" ? (
                          <Button variant="text" onClick={() => setConfirm({ kind: "disable", user })}>
                            停用
                          </Button>
                        ) : (
                          <Button variant="text" onClick={() => enable(user)}>
                            啟用
                          </Button>
                        )}
                        {user.sso_bound ? (
                          <Button variant="text" onClick={() => setConfirm({ kind: "unbind", user })}>
                            解除 SSO
                          </Button>
                        ) : null}
                      </RowActions>
                    </Td>
                    ) : null}
                  </Tr>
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

      {canManage && (panel?.kind === "create" || panel?.kind === "edit") ? (
        <UserFormPanel
          user={panel.kind === "edit" ? panel.user : null}
          departments={departmentList}
          roles={roleList}
          onClose={() => setPanel(null)}
          onSaved={saved}
        />
      ) : null}
      {canManage && panel?.kind === "import" ? (
        <ImportPanel
          onClose={() => setPanel(null)}
          onImported={(count) => saved(`已匯入 ${count} 位使用者`)}
        />
      ) : null}
    </div>
  );
}

function SortableTh({
  label,
  sortKey,
  sort,
  descending,
  toggleSort,
}: {
  label: string;
  sortKey: UserSortKey;
  sort: UserSortKey;
  descending: boolean;
  toggleSort: (key: UserSortKey) => void;
}) {
  const active = sort === sortKey;
  return (
    <Th aria-sort={active ? (descending ? "descending" : "ascending") : "none"}>
      <button
        type="button"
        className="inline-flex items-center gap-1 hover:text-ink"
        onClick={() => toggleSort(sortKey)}
      >
        {label}
        <span aria-hidden="true">{active ? (descending ? "▼" : "▲") : ""}</span>
      </button>
    </Th>
  );
}

function UserFormPanel({
  user,
  departments,
  roles,
  onClose,
  onSaved,
}: {
  user: UserItem | null;
  departments: DepartmentItem[];
  roles: RoleItem[];
  onClose: () => void;
  onSaved: (message: string) => void;
}) {
  const editing = user !== null;
  const [employeeNo, setEmployeeNo] = React.useState(user?.employee_no ?? "");
  const [username, setUsername] = React.useState(user?.username ?? "");
  const [email, setEmail] = React.useState(user?.email ?? "");
  const [departmentId, setDepartmentId] = React.useState(user?.department.id ?? "");
  const [roleCodes, setRoleCodes] = React.useState<string[]>(user?.roles.map((role) => role.code) ?? []);
  const [passwordLogin, setPasswordLogin] = React.useState(user?.password_login_enabled ?? false);
  const [password, setPassword] = React.useState("");
  const [saving, setSaving] = React.useState(false);
  const [failure, setFailure] = React.useState<Extract<ApiResult<unknown>, { ok: false }> | null>(null);

  function toggleRole(code: string, checked: boolean) {
    setRoleCodes((current) => (checked ? [...current, code] : current.filter((c) => c !== code)));
  }

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    setSaving(true);
    setFailure(null);
    const result = user
      ? await updateUser(user.id, {
          username,
          email,
          department_id: departmentId,
          role_codes: roleCodes,
          password_login_enabled: passwordLogin,
          ...(password ? { password } : {}),
        })
      : await createUser({
          employee_no: employeeNo,
          username,
          email,
          department_id: departmentId,
          role_codes: roleCodes,
          password_login_enabled: passwordLogin,
          ...(password ? { password } : {}),
        });
    setSaving(false);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    onSaved(user ? `已更新 ${result.data.username}` : `已建立 ${result.data.username}`);
  }

  return (
    <SidePanel title={editing ? "編輯使用者" : "新增使用者"} onClose={onClose}>
      <form onSubmit={onSubmit} className="space-y-3" aria-label={editing ? "編輯使用者" : "新增使用者"}>
        <div>
          <Label htmlFor="uf-employee-no">員工編號</Label>
          <Input
            id="uf-employee-no"
            value={employeeNo}
            onChange={(event) => setEmployeeNo(event.target.value)}
            readOnly={editing}
            required
            className="data"
          />
        </div>
        <div>
          <Label htmlFor="uf-username">姓名</Label>
          <Input id="uf-username" value={username} onChange={(e) => setUsername(e.target.value)} required />
        </div>
        <div>
          <Label htmlFor="uf-email">Email</Label>
          <Input id="uf-email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
        </div>
        <div>
          <Label htmlFor="uf-department">部門</Label>
          <Select
            id="uf-department"
            value={departmentId}
            onChange={(event) => setDepartmentId(event.target.value)}
            required
          >
            <option value="" disabled>
              請選擇部門
            </option>
            {departments.map((department) => (
              <option key={department.id} value={department.id}>
                {departmentLabel(department)}
              </option>
            ))}
          </Select>
        </div>
        <fieldset>
          <legend className="mb-1 text-[12.5px] text-ink-2">角色（可複選）</legend>
          <div className="space-y-1">
            {roles.length === 0 ? <p className="text-ink-3">沒有可指派的角色。</p> : null}
            {roles.map((role) => (
              <Checkbox
                key={role.code}
                label={role.name}
                checked={roleCodes.includes(role.code)}
                onChange={(event) => toggleRole(role.code, event.target.checked)}
              />
            ))}
          </div>
        </fieldset>
        <Checkbox
          label="允許帳號密碼登入"
          checked={passwordLogin}
          onChange={(event) => setPasswordLogin(event.target.checked)}
        />
        <div>
          <Label htmlFor="uf-password">{editing ? "重設密碼（不改請留空）" : "初始密碼"}</Label>
          <Input
            id="uf-password"
            type="password"
            autoComplete="new-password"
            minLength={12}
            maxLength={128}
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            placeholder="至少 12 個字元"
          />
        </div>
        {failure ? <FailureNotice result={failure} /> : null}
        <div className="flex justify-end gap-2 border-t border-dashed border-rule pt-3">
          <Button variant="secondary" onClick={onClose}>
            取消
          </Button>
          <Button type="submit" disabled={saving}>
            {saving ? "儲存中…" : "儲存"}
          </Button>
        </div>
      </form>
    </SidePanel>
  );
}

function ImportPanel({
  onClose,
  onImported,
}: {
  onClose: () => void;
  onImported: (count: number) => void;
}) {
  const [file, setFile] = React.useState<File | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [failure, setFailure] = React.useState<Extract<ApiResult<unknown>, { ok: false }> | null>(null);

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!file) return;
    setBusy(true);
    setFailure(null);
    const result = await importUsers(await file.text());
    setBusy(false);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    onImported(result.data.created);
  }

  return (
    <SidePanel title="匯入 CSV" onClose={onClose}>
      <form onSubmit={onSubmit} className="space-y-3" aria-label="匯入 CSV">
        <p className="text-ink-2">
          檔案需為 UTF-8 的 CSV，第一列是欄位名稱：
          <code className="data block py-1">employee_no,username,email,department_code,roles</code>
          roles 可填多個，用分號分隔（例如 <span className="data">developer;general_user</span>），留空為一般使用者。
          整批成功或整批失敗；重複的員工編號或 email 會列出行號。匯入的帳號沒有密碼，等 SSO 首次登入綁定。
        </p>
        <div>
          <Label htmlFor="import-file">CSV 檔案</Label>
          <input
            id="import-file"
            type="file"
            accept=".csv,text/csv"
            className="field-input"
            onChange={(event) => setFile(event.target.files?.[0] ?? null)}
          />
        </div>
        {failure ? <FailureNotice result={failure} /> : null}
        <div className="flex justify-end gap-2 border-t border-dashed border-rule pt-3">
          <Button variant="secondary" onClick={onClose}>
            取消
          </Button>
          <Button type="submit" disabled={!file || busy}>
            {busy ? "匯入中…" : "匯入"}
          </Button>
        </div>
      </form>
    </SidePanel>
  );
}
