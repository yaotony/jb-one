import type { FlowData, Project, RunData, VersionData } from "@jb-one/shared-types";

export const flow = (over: Partial<FlowData> = {}): FlowData => ({
  id: "f-1",
  project: { id: "p-1", name: "設備管理" },
  name: "確認通知",
  description: "文件確認後通知 PM",
  trigger_event_type: "specification.confirmed",
  cron: null,
  status: "draft",
  source: "manual",
  source_task_id: null,
  agent: null,
  current_version: 1,
  active_version: null,
  n8n_workflow_id: null,
  next_run_at: null,
  last_run: null,
  can_manage: true,
  created_by: { id: "u-1", username: "王小明" },
  activated_at: null,
  created_at: "2026-12-20T01:00:00Z",
  updated_at: "2026-12-20T01:00:00Z",
  ...over,
});

export const version = (over: Partial<VersionData> = {}): VersionData => ({
  id: "v-1",
  flow_id: "f-1",
  version: 1,
  node_types: ["n8n-nodes-base.webhook"],
  node_count: 2,
  note: null,
  created_by: { id: "u-1", username: "王小明" },
  created_at: "2026-12-20T01:00:00Z",
  ...over,
});

export const run = (over: Partial<RunData> = {}): RunData => ({
  id: "r-1",
  flow_id: "f-1",
  flow_version: 1,
  event_id: "e-1",
  event_type: "specification.confirmed",
  n8n_execution_id: "101",
  status: "succeeded",
  started_at: "2026-12-21T01:00:00Z",
  finished_at: "2026-12-21T01:00:05Z",
  error: null,
  rerun_of: null,
  created_at: "2026-12-21T01:00:00Z",
  ...over,
});

export const project = (over: Partial<Project> = {}): Project => ({
  id: "p-1",
  name: "設備管理",
  description: null,
  status: "active",
  department: { id: "d-1", code: "it", name: "資訊部" },
  owner: { id: "u-1", employee_no: "E001", username: "王小明" },
  member_count: 2,
  my_role: "owner",
  can_write: true,
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
  ...over,
});
