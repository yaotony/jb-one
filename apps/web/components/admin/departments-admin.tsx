"use client";

import type { DepartmentItem } from "@jb-one/shared-types";
import { Plus } from "lucide-react";
import * as React from "react";

import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { createDepartment, describeFailure, listDepartments, updateDepartment } from "@/lib/admin-api";
import type { ApiResult } from "@/lib/api-client";

import { FailureNotice, Select } from "./form-bits";
import { SidePanel } from "./side-panel";
import { RowActions, Table, Td, Th, Tr } from "./table";
import { useCan } from "./use-can";
import { useLoader } from "./use-loader";

type Panel = { kind: "create"; parentId: string } | { kind: "edit"; department: DepartmentItem } | null;

/** 自己與所有下層（清單是深度優先排序，往後走到深度不再大於自己為止）。 */
function selfAndDescendants(list: DepartmentItem[], id: string): Set<string> {
  const start = list.findIndex((d) => d.id === id);
  const result = new Set<string>();
  if (start < 0) return result;
  const base = list[start]!.depth;
  result.add(id);
  for (let i = start + 1; i < list.length && list[i]!.depth > base; i += 1) result.add(list[i]!.id);
  return result;
}

export function DepartmentsAdmin() {
  const canManage = useCan("departments.manage");
  const departments = useLoader(() => listDepartments(), []);
  const [panel, setPanel] = React.useState<Panel>(null);
  const [notice, setNotice] = React.useState<string | null>(null);

  const list = departments.state.status === "ready" ? departments.state.data : [];

  return (
    <div>
      {canManage ? (
        <div className="mb-3 flex justify-end">
          <Button onClick={() => setPanel({ kind: "create", parentId: "" })}>
            <Plus aria-hidden="true" />
            新增部門
          </Button>
        </div>
      ) : null}
      {notice ? (
        <p role="status" className="mb-3 rounded-[var(--radius)] bg-ok-bg px-3 py-2 text-ok">
          {notice}
        </p>
      ) : null}
      {departments.state.status === "loading" ? <LoadingState /> : null}
      {departments.state.status === "error" ? (
        <ErrorState title="無法載入部門">{describeFailure(departments.state.result)}</ErrorState>
      ) : null}
      {departments.state.status === "ready" ? (
        list.length === 0 ? (
          <EmptyState title="尚未建立任何部門">用「新增部門」建立第一個部門。</EmptyState>
        ) : (
          <Table aria-label="部門階層">
            <thead>
              <tr>
                <Th>部門</Th>
                <Th>代碼</Th>
                <Th numeric>人數</Th>
                <Th numeric>下層</Th>
                {canManage ? <Th className="text-right">操作</Th> : null}
              </tr>
            </thead>
            <tbody>
              {list.map((department) => (
                <Tr key={department.id}>
                  <Td>
                    <span style={{ paddingLeft: `${department.depth * 20}px` }} className="inline-flex items-center gap-1">
                      {department.depth > 0 ? (
                        <span aria-hidden="true" className="text-ink-3">
                          └
                        </span>
                      ) : null}
                      {department.name}
                    </span>
                  </Td>
                  <Td className="data">{department.code}</Td>
                  <Td numeric>{department.user_count}</Td>
                  <Td numeric>{department.child_count}</Td>
                  {canManage ? (
                  <Td>
                    <RowActions>
                      <Button variant="text" onClick={() => setPanel({ kind: "edit", department })}>
                        編輯
                      </Button>
                      <Button
                        variant="text"
                        onClick={() => setPanel({ kind: "create", parentId: department.id })}
                      >
                        新增下層
                      </Button>
                    </RowActions>
                  </Td>
                  ) : null}
                </Tr>
              ))}
            </tbody>
          </Table>
        )
      ) : null}
      {canManage && panel ? (
        <DepartmentFormPanel
          panel={panel}
          list={list}
          onClose={() => setPanel(null)}
          onSaved={(message) => {
            setPanel(null);
            setNotice(message);
            departments.reload();
          }}
        />
      ) : null}
    </div>
  );
}

function DepartmentFormPanel({
  panel,
  list,
  onClose,
  onSaved,
}: {
  panel: NonNullable<Panel>;
  list: DepartmentItem[];
  onClose: () => void;
  onSaved: (message: string) => void;
}) {
  const department = panel.kind === "edit" ? panel.department : null;
  const [code, setCode] = React.useState(department?.code ?? "");
  const [name, setName] = React.useState(department?.name ?? "");
  const [parentId, setParentId] = React.useState(
    department ? (department.parent_id ?? "") : panel.kind === "create" ? panel.parentId : "",
  );
  const [saving, setSaving] = React.useState(false);
  const [failure, setFailure] = React.useState<Extract<ApiResult<unknown>, { ok: false }> | null>(null);
  const hiddenParentId =
    department?.parent_id && !list.some((d) => d.id === department.parent_id) ? department.parent_id : null;
  const blocked = department ? selfAndDescendants(list, department.id) : new Set<string>();

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    setSaving(true);
    setFailure(null);
    const result = department
      ? await updateDepartment(department.id, {
          code,
          name,
          // 上層沒改就不送（受限的管理者看不到自己部門的上層，不能誤送成「移到頂層」）
          ...(parentId !== (department.parent_id ?? "") ? { parent_id: parentId || null } : {}),
        })
      : await createDepartment({ code, name, parent_id: parentId || null });
    setSaving(false);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    onSaved(department ? `已更新部門 ${result.data.name}` : `已建立部門 ${result.data.name}`);
  }

  return (
    <SidePanel title={department ? "編輯部門" : "新增部門"} onClose={onClose}>
      <form onSubmit={onSubmit} className="space-y-3" aria-label={department ? "編輯部門" : "新增部門"}>
        <div>
          <Label htmlFor="df-name">部門名稱</Label>
          <Input id="df-name" value={name} onChange={(e) => setName(e.target.value)} required />
        </div>
        <div>
          <Label htmlFor="df-code">部門代碼</Label>
          <Input
            id="df-code"
            value={code}
            onChange={(e) => setCode(e.target.value)}
            pattern="[A-Za-z0-9][A-Za-z0-9_.\-]{0,49}"
            title="英數字、底線、點、連字號，最長 50 字元"
            required
            className="data"
          />
        </div>
        <div>
          <Label htmlFor="df-parent">上層部門</Label>
          <Select id="df-parent" value={parentId} onChange={(e) => setParentId(e.target.value)}>
            <option value="">（頂層）</option>
            {hiddenParentId ? (
              <option value={hiddenParentId}>（上層不在你的範圍內，維持不變）</option>
            ) : null}
            {list
              .filter((d) => !blocked.has(d.id))
              .map((d) => (
                <option key={d.id} value={d.id}>
                  {"　".repeat(d.depth)}
                  {d.name}（{d.code}）
                </option>
              ))}
          </Select>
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
