"use client";

import type {
  AppRoleAssignment,
  AppRoleAssignmentInput,
  AppRoleAssignmentsData,
  AppRoleTargetType,
} from "@jb-one/shared-types";
import * as React from "react";

import { Checkbox, Select } from "@/components/admin/form-bits";
import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { Pill } from "@/components/ui/pill";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiResult } from "@/lib/api-client";
import { getRoleAssignments, replaceRoleAssignments } from "@/lib/applications-api";
import { describeFailure } from "@/lib/projects-api";

const TARGET_LABEL: Record<AppRoleTargetType, string> = {
  user: "使用者",
  department: "部門",
  platform_role: "平台角色",
};

/** 編輯中的一筆指派：送出用的欄位加上畫面顯示用的名稱。 */
interface DraftRow {
  key: string;
  input: AppRoleAssignmentInput;
  target_type: AppRoleTargetType;
  /** 應用角色是否還在 DSL 裡。 */
  role_known: boolean;
  /** 對象的顯示文字。 */
  target_label: string;
  target_code: string | null;
}

let draftSeq = 0;
const nextKey = () => `new-${(draftSeq += 1)}`;

function rowFromAssignment(assignment: AppRoleAssignment): DraftRow {
  const base = { key: assignment.id, role_known: assignment.role_known, target_type: assignment.target_type };
  if (assignment.target_type === "user" && assignment.user) {
    return {
      ...base,
      input: { role_code: assignment.role_code, user_id: assignment.user.id },
      target_label: assignment.user.username,
      target_code: assignment.user.employee_no,
    };
  }
  if (assignment.target_type === "department" && assignment.department) {
    return {
      ...base,
      input: {
        role_code: assignment.role_code,
        department_id: assignment.department.id,
        include_descendants: assignment.include_descendants,
      },
      target_label: assignment.department.name + (assignment.include_descendants ? "（含下層）" : ""),
      target_code: assignment.department.code,
    };
  }
  const platform = assignment.platform_role;
  return {
    ...base,
    input: { role_code: assignment.role_code, platform_role_code: platform?.code ?? "" },
    target_label: platform?.name ?? "—",
    target_code: platform?.code ?? null,
  };
}

async function load(id: string): Promise<ApiResult<AppRoleAssignmentsData>> {
  return getRoleAssignments(id);
}

/** 應用角色指派：角色來源（測試版本或最新版本）、指派表格；有管理權限時可整組編輯並儲存。 */
export function ApplicationRoles({ applicationId }: { applicationId: string }) {
  const loader = useLoader(() => load(applicationId), [applicationId]);
  const state = loader.state;
  if (state.status === "loading") return <LoadingState label="正在載入應用角色…" />;
  if (state.status === "error") return <ErrorState title="無法載入應用角色">{describeFailure(state.result)}</ErrorState>;
  return <RolesEditor key={applicationId} applicationId={applicationId} initial={state.data} />;
}

function RolesEditor({ applicationId, initial }: { applicationId: string; initial: AppRoleAssignmentsData }) {
  const [data, setData] = React.useState(initial);
  const [rows, setRows] = React.useState<DraftRow[]>(() => initial.assignments.map(rowFromAssignment));
  const [saving, setSaving] = React.useState(false);
  const [failure, setFailure] = React.useState<Extract<ApiResult<unknown>, { ok: false }> | null>(null);
  const [formError, setFormError] = React.useState<string | null>(null);
  const [notice, setNotice] = React.useState<string | null>(null);

  const [roleCode, setRoleCode] = React.useState(initial.roles[0]?.code ?? "");
  const [targetType, setTargetType] = React.useState<AppRoleTargetType>("user");
  const [employeeNo, setEmployeeNo] = React.useState("");
  const [departmentId, setDepartmentId] = React.useState("");
  const [includeDescendants, setIncludeDescendants] = React.useState(false);
  const [platformRoleCode, setPlatformRoleCode] = React.useState("");

  if (data.role_source === null) {
    return <EmptyState title="這個應用還沒有版本，無法指派應用角色" />;
  }

  const roleName = new Map(data.roles.map((role) => [role.code, role.name]));
  const canManage = data.can_manage;

  function addRow(event: React.FormEvent) {
    event.preventDefault();
    setFormError(null);
    setNotice(null);
    if (!roleCode) {
      setFormError("請先選擇應用角色。");
      return;
    }
    if (targetType === "user") {
      const value = employeeNo.trim();
      if (!value) {
        setFormError("請輸入要指派的員工編號。");
        return;
      }
      setRows((current) => [
        ...current,
        {
          key: nextKey(),
          input: { role_code: roleCode, employee_no: value },
          target_type: "user",
          role_known: true,
          target_label: "員工編號",
          target_code: value,
        },
      ]);
      setEmployeeNo("");
    } else if (targetType === "department") {
      const option = data.department_options.find((d) => d.id === departmentId);
      if (!option) {
        setFormError("請選擇部門。");
        return;
      }
      setRows((current) => [
        ...current,
        {
          key: nextKey(),
          input: { role_code: roleCode, department_id: option.id, include_descendants: includeDescendants },
          target_type: "department",
          role_known: true,
          target_label: option.name + (includeDescendants ? "（含下層）" : ""),
          target_code: option.code,
        },
      ]);
      setIncludeDescendants(false);
    } else {
      const option = data.platform_role_options.find((r) => r.code === platformRoleCode);
      if (!option) {
        setFormError("請選擇平台角色。");
        return;
      }
      setRows((current) => [
        ...current,
        {
          key: nextKey(),
          input: { role_code: roleCode, platform_role_code: option.code },
          target_type: "platform_role",
          role_known: true,
          target_label: option.name,
          target_code: option.code,
        },
      ]);
    }
  }

  async function save() {
    setSaving(true);
    setFailure(null);
    setFormError(null);
    setNotice(null);
    const result = await replaceRoleAssignments(applicationId, { assignments: rows.map((row) => row.input) });
    setSaving(false);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    setData(result.data);
    setRows(result.data.assignments.map(rowFromAssignment));
    setNotice("已儲存");
  }

  const source = data.role_source;
  const problems =
    failure && failure.kind === "http"
      ? failure.error.details.filter(
          (d): d is { path: string; message: string } =>
            typeof d === "object" && d !== null && typeof (d as { path?: unknown }).path === "string",
        )
      : [];

  return (
    <div className="space-y-4">
      <p className="text-ink-2">
        角色來源：{source.kind === "test" ? "測試版本" : "最新版本"} <span className="data">v{source.version}</span>
      </p>

      {rows.length === 0 ? (
        <EmptyState title="還沒有任何指派">
          {canManage ? "用下方表單加入，再按「儲存指派」。" : "管理者指派後會出現在這裡。"}
        </EmptyState>
      ) : (
        <Table aria-label="應用角色指派">
          <thead>
            <tr>
              <Th>應用角色</Th>
              <Th>對象類型</Th>
              <Th>對象</Th>
              {canManage ? <Th className="text-right">操作</Th> : null}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <Tr key={row.key}>
                <Td>
                  {roleName.get(row.input.role_code) ?? row.input.role_code}
                  <span className="data ml-2 text-[12px] text-ink-3">{row.input.role_code}</span>
                  {!row.role_known ? (
                    <Pill tone="warn" className="ml-2">
                      DSL 已無此角色
                    </Pill>
                  ) : null}
                </Td>
                <Td>{TARGET_LABEL[row.target_type]}</Td>
                <Td>
                  {row.target_label}
                  {row.target_code ? <span className="data ml-2 text-[12px] text-ink-3">{row.target_code}</span> : null}
                </Td>
                {canManage ? (
                  <Td className="text-right">
                    <Button
                      variant="text"
                      aria-label={`移除 ${row.input.role_code} ${row.target_label}`}
                      onClick={() => {
                        setNotice(null);
                        setRows((current) => current.filter((r) => r.key !== row.key));
                      }}
                    >
                      移除
                    </Button>
                  </Td>
                ) : null}
              </Tr>
            ))}
          </tbody>
        </Table>
      )}

      {canManage ? (
        <form
          onSubmit={addRow}
          aria-label="加入應用角色指派"
          className="space-y-3 border border-rule bg-copy4 p-3 rounded-[var(--radius)]"
          noValidate
        >
          <div>
            <Label htmlFor="ar-role">應用角色</Label>
            <Select id="ar-role" value={roleCode} onChange={(e) => setRoleCode(e.target.value)}>
              {data.roles.map((role) => (
                <option key={role.code} value={role.code}>
                  {role.name}（{role.code}）
                </option>
              ))}
            </Select>
          </div>
          <fieldset>
            <legend className="mb-1 text-[12.5px] text-ink-2">對象類型</legend>
            <div className="flex flex-wrap gap-4">
              {(Object.keys(TARGET_LABEL) as AppRoleTargetType[]).map((type) => (
                <label key={type} className="flex items-center gap-1.5">
                  <input
                    type="radio"
                    name="ar-target-type"
                    value={type}
                    checked={targetType === type}
                    onChange={() => setTargetType(type)}
                    className="size-4 accent-[var(--ink)]"
                  />
                  {TARGET_LABEL[type]}
                </label>
              ))}
            </div>
          </fieldset>
          {targetType === "user" ? (
            <div>
              <Label htmlFor="ar-employee">員工編號</Label>
              <Input
                id="ar-employee"
                value={employeeNo}
                autoComplete="off"
                className="data"
                onChange={(e) => setEmployeeNo(e.target.value)}
              />
            </div>
          ) : null}
          {targetType === "department" ? (
            <div className="space-y-2">
              <div>
                <Label htmlFor="ar-department">選擇部門</Label>
                <Select id="ar-department" value={departmentId} onChange={(e) => setDepartmentId(e.target.value)}>
                  <option value="">請選擇部門</option>
                  {data.department_options.map((department) => (
                    <option key={department.id} value={department.id}>
                      {"　".repeat(department.depth)}
                      {department.name}（{department.code}）
                    </option>
                  ))}
                </Select>
              </div>
              <Checkbox
                label="含下層部門"
                checked={includeDescendants}
                onChange={(e) => setIncludeDescendants(e.target.checked)}
              />
            </div>
          ) : null}
          {targetType === "platform_role" ? (
            <div>
              <Label htmlFor="ar-platform">選擇平台角色</Label>
              <Select id="ar-platform" value={platformRoleCode} onChange={(e) => setPlatformRoleCode(e.target.value)}>
                <option value="">請選擇平台角色</option>
                {data.platform_role_options.map((role) => (
                  <option key={role.code} value={role.code}>
                    {role.name}（{role.code}）
                  </option>
                ))}
              </Select>
            </div>
          ) : null}
          {formError ? (
            <p role="alert" className="text-bad">
              {formError}
            </p>
          ) : null}
          <Button type="submit" variant="secondary">
            加入
          </Button>
        </form>
      ) : null}

      {failure ? (
        <div role="alert" className="rounded-[var(--radius)] border border-stamp/60 bg-bad-bg p-3">
          <p className="font-bold text-bad">{describeFailure(failure)}</p>
          {problems.length > 0 ? (
            <ul className="mt-2 max-h-48 overflow-y-auto">
              {problems.map((problem, index) => (
                <li key={`${problem.path}-${index}`}>
                  <span className="data">{problem.path}</span>：{problem.message}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      {notice ? (
        <p role="status" className="rounded-[var(--radius)] bg-ok-bg px-3 py-2 text-ok">
          {notice}
        </p>
      ) : null}
      {canManage ? (
        <div className="flex justify-end">
          <Button onClick={() => void save()} disabled={saving}>
            {saving ? "儲存中…" : "儲存指派"}
          </Button>
        </div>
      ) : null}
    </div>
  );
}
