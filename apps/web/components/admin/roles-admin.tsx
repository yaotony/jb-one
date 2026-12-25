"use client";

import type { PermissionItem, RoleItem } from "@jb-one/shared-types";
import { Plus } from "lucide-react";
import * as React from "react";

import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { Pill } from "@/components/ui/pill";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import {
  createRole,
  deleteRole,
  describeFailure,
  listPermissions,
  listRoles,
  setRolePermissions,
  updateRole,
} from "@/lib/admin-api";
import type { ApiResult } from "@/lib/api-client";

import { Checkbox, ConfirmBar, FailureNotice } from "./form-bits";
import { SidePanel } from "./side-panel";
import { RowActions, Table, Td, Th, Tr } from "./table";
import { useCan } from "./use-can";
import { useLoader } from "./use-loader";

type Panel = { kind: "create" } | { kind: "edit"; role: RoleItem } | null;

export function RolesAdmin() {
  const canManage = useCan("roles.manage");
  const roles = useLoader(() => listRoles(), []);
  const permissions = useLoader(() => listPermissions(), []);
  const [panel, setPanel] = React.useState<Panel>(null);
  const [confirmDelete, setConfirmDelete] = React.useState<RoleItem | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [notice, setNotice] = React.useState<string | null>(null);
  const [actionError, setActionError] = React.useState<string | null>(null);

  const permissionList = permissions.state.status === "ready" ? permissions.state.data : [];

  async function runDelete() {
    if (!confirmDelete) return;
    setBusy(true);
    setActionError(null);
    const result = await deleteRole(confirmDelete.id);
    setBusy(false);
    if (!result.ok) {
      setActionError(describeFailure(result));
    } else {
      setNotice(`已刪除角色 ${confirmDelete.name}`);
      roles.reload();
    }
    setConfirmDelete(null);
  }

  return (
    <div>
      <div className="mb-3 flex items-center justify-between gap-3">
        <p className="text-ink-3">七個內建角色唯讀、不可刪除；自訂角色可以調整權限。</p>
        {canManage ? (
          <Button onClick={() => setPanel({ kind: "create" })}>
            <Plus aria-hidden="true" />
            新增自訂角色
          </Button>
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
      {confirmDelete ? (
        <ConfirmBar
          title={`確定要刪除角色 ${confirmDelete.name} 嗎？`}
          confirmLabel="確認刪除"
          busy={busy}
          onConfirm={runDelete}
          onCancel={() => setConfirmDelete(null)}
        >
          刪除後無法復原。如果還有使用者被指派這個角色，系統會拒絕刪除。
        </ConfirmBar>
      ) : null}
      {roles.state.status === "loading" ? <LoadingState /> : null}
      {roles.state.status === "error" ? (
        <ErrorState title="無法載入角色">{describeFailure(roles.state.result)}</ErrorState>
      ) : null}
      {roles.state.status === "ready" ? (
        roles.state.data.length === 0 ? (
          <EmptyState title="尚未有任何角色">請先執行 seed 建立內建角色。</EmptyState>
        ) : (
          <Table aria-label="角色列表">
            <thead>
              <tr>
                <Th>角色</Th>
                <Th>代碼</Th>
                <Th>類型</Th>
                <Th numeric>權限數</Th>
                <Th numeric>使用者</Th>
                <Th className="text-right">操作</Th>
              </tr>
            </thead>
            <tbody>
              {roles.state.data.map((role) => (
                <Tr key={role.id}>
                  <Td>{role.name}</Td>
                  <Td className="data">{role.code}</Td>
                  <Td>
                    <Pill tone={role.builtin ? "info" : "gray"}>{role.builtin ? "內建・唯讀" : "自訂"}</Pill>
                  </Td>
                  <Td numeric>{role.permissions.length}</Td>
                  <Td numeric>{role.user_count}</Td>
                  <Td>
                    <RowActions>
                      <Button variant="text" onClick={() => setPanel({ kind: "edit", role })}>
                        {role.builtin || !canManage ? "檢視權限" : "編輯"}
                      </Button>
                      {!role.builtin && canManage ? (
                        <Button variant="text" onClick={() => setConfirmDelete(role)}>
                          刪除
                        </Button>
                      ) : null}
                    </RowActions>
                  </Td>
                </Tr>
              ))}
            </tbody>
          </Table>
        )
      ) : null}
      {panel ? (
        <RoleFormPanel
          role={panel.kind === "edit" ? panel.role : null}
          permissions={permissionList}
          canManage={canManage}
          onClose={() => setPanel(null)}
          onSaved={(message) => {
            setPanel(null);
            setNotice(message);
            roles.reload();
          }}
        />
      ) : null}
    </div>
  );
}

/** 權限碼依資源（`.` 前面）分組顯示。 */
function groupPermissions(list: PermissionItem[]): [string, PermissionItem[]][] {
  const groups = new Map<string, PermissionItem[]>();
  for (const permission of list) {
    const resource = permission.code.split(".").slice(0, -1).join(".") || permission.code;
    groups.set(resource, [...(groups.get(resource) ?? []), permission]);
  }
  return [...groups.entries()];
}

function RoleFormPanel({
  role,
  permissions,
  canManage,
  onClose,
  onSaved,
}: {
  role: RoleItem | null;
  permissions: PermissionItem[];
  canManage: boolean;
  onClose: () => void;
  onSaved: (message: string) => void;
}) {
  const readOnly = (role?.builtin ?? false) || !canManage;
  const [code, setCode] = React.useState(role?.code ?? "");
  const [name, setName] = React.useState(role?.name ?? "");
  const [selected, setSelected] = React.useState<string[]>(role?.permissions ?? []);
  const [saving, setSaving] = React.useState(false);
  const [failure, setFailure] = React.useState<Extract<ApiResult<unknown>, { ok: false }> | null>(null);

  function toggle(permissionCode: string, checked: boolean) {
    setSelected((current) =>
      checked ? [...current, permissionCode] : current.filter((c) => c !== permissionCode),
    );
  }

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (readOnly) return;
    setSaving(true);
    setFailure(null);
    let result: ApiResult<RoleItem>;
    if (role) {
      result = role.name !== name ? await updateRole(role.id, name) : { ok: true, status: 200, data: role, meta: {} };
      if (result.ok) result = await setRolePermissions(role.id, selected);
    } else {
      result = await createRole({ code, name, permission_codes: selected });
    }
    setSaving(false);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    onSaved(role ? `已更新角色 ${result.data.name}` : `已建立角色 ${result.data.name}`);
  }

  return (
    <SidePanel title={role ? (role.builtin ? "內建角色權限" : readOnly ? "角色權限" : "編輯角色") : "新增自訂角色"} onClose={onClose}>
      <form onSubmit={onSubmit} className="space-y-3" aria-label={role ? "編輯角色" : "新增自訂角色"}>
        {readOnly ? (
          <p className="rounded-[var(--radius)] bg-copy3 px-3 py-2 text-ink">
            {role?.builtin ? "內建角色唯讀，不能修改名稱或權限，也不能刪除。" : "你沒有管理角色的權限，只能檢視。"}
          </p>
        ) : null}
        <div>
          <Label htmlFor="rf-name">角色名稱</Label>
          <Input id="rf-name" value={name} onChange={(e) => setName(e.target.value)} readOnly={readOnly} required />
        </div>
        <div>
          <Label htmlFor="rf-code">角色代碼</Label>
          <Input
            id="rf-code"
            value={code}
            onChange={(e) => setCode(e.target.value)}
            readOnly={role !== null}
            pattern="[a-z][a-z0-9_]{1,48}"
            title="小寫英文字母開頭，可含數字與底線，2～49 字元；建立後不能修改"
            required
            className="data"
          />
        </div>
        <fieldset>
          <legend className="mb-1 text-[12.5px] text-ink-2">權限</legend>
          {permissions.length === 0 ? <p className="text-ink-3">沒有可用的權限碼。</p> : null}
          <div className="space-y-3">
            {groupPermissions(permissions).map(([resource, items]) => (
              <div key={resource}>
                <p className="data text-ink-3">{resource}</p>
                <div className="space-y-1">
                  {items.map((permission) => (
                    <Checkbox
                      key={permission.code}
                      checked={selected.includes(permission.code)}
                      disabled={readOnly}
                      onChange={(event) => toggle(permission.code, event.target.checked)}
                      label={
                        <>
                          <span className="data">{permission.code}</span>
                          {permission.description ? (
                            <span className="ml-2 text-ink-3">{permission.description}</span>
                          ) : null}
                        </>
                      }
                    />
                  ))}
                </div>
              </div>
            ))}
          </div>
        </fieldset>
        {failure ? <FailureNotice result={failure} /> : null}
        <div className="flex justify-end gap-2 border-t border-dashed border-rule pt-3">
          <Button variant="secondary" onClick={onClose}>
            {readOnly ? "關閉" : "取消"}
          </Button>
          {readOnly ? null : (
            <Button type="submit" disabled={saving}>
              {saving ? "儲存中…" : "儲存"}
            </Button>
          )}
        </div>
      </form>
    </SidePanel>
  );
}
