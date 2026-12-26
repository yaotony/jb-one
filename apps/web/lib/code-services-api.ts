import type {
  Application,
  Build,
  BuildDiff,
  BuildLog,
  BuildSummary,
  CodeService,
  PullRequestCommentResult,
  TriggerBuildRequest,
} from "@jb-one/shared-types";

import { authFetch, type ApiResult } from "./api-client";
import type { AuthedClientOptions } from "./projects-api";

function authedFetch<T>(
  path: string,
  init: RequestInit = {},
  options: AuthedClientOptions = {},
): Promise<ApiResult<T>> {
  const headers = init.body !== undefined ? { "Content-Type": "application/json" } : undefined;
  return authFetch<T>(path, { ...init, headers }, options);
}

const enc = encodeURIComponent;

/** Project 的 Application（應用程式中心靠它找到 application id）。 */
export function getProjectApplication(projectId: string, options?: AuthedClientOptions) {
  return authedFetch<Application>(`/api/v1/projects/${enc(projectId)}/application`, {}, options);
}

export function listServices(applicationId: string, options?: AuthedClientOptions) {
  return authedFetch<CodeService[]>(`/api/v1/applications/${enc(applicationId)}/services`, {}, options);
}

export function getService(serviceId: string, options?: AuthedClientOptions) {
  return authedFetch<CodeService>(`/api/v1/services/${enc(serviceId)}`, {}, options);
}

export interface ListBuildsParams {
  page?: number;
  pageSize?: number;
}

export function listBuilds(serviceId: string, params: ListBuildsParams = {}, options?: AuthedClientOptions) {
  const query = new URLSearchParams();
  query.set("page", String(params.page ?? 1));
  query.set("page_size", String(params.pageSize ?? 20));
  return authedFetch<BuildSummary[]>(`/api/v1/services/${enc(serviceId)}/builds?${query.toString()}`, {}, options);
}

/** 手動建置：回 202 與新建置。 */
export function triggerBuild(serviceId: string, body: TriggerBuildRequest, options?: AuthedClientOptions) {
  return authedFetch<Build>(
    `/api/v1/services/${enc(serviceId)}/builds`,
    { method: "POST", body: JSON.stringify(body) },
    options,
  );
}

export function getBuild(buildId: string, options?: AuthedClientOptions) {
  return authedFetch<Build>(`/api/v1/builds/${enc(buildId)}`, {}, options);
}

export function getBuildLog(buildId: string, options?: AuthedClientOptions) {
  return authedFetch<BuildLog>(`/api/v1/builds/${enc(buildId)}/log`, {}, options);
}

export function getBuildDiff(buildId: string, options?: AuthedClientOptions) {
  return authedFetch<BuildDiff>(`/api/v1/builds/${enc(buildId)}/diff`, {}, options);
}

/** 重試失敗的建置：只有 status=failed 可以，否則 409；回 202 與新建置。 */
export function retryBuild(buildId: string, options?: AuthedClientOptions) {
  return authedFetch<Build>(`/api/v1/builds/${enc(buildId)}/retry`, { method: "POST" }, options);
}

/** 對 AI 開的 PR 留意見：回 202，意見交給程式碼階段 Agent 重跑（#53）；需 `can_manage`。 */
export function commentPullRequest(serviceId: string, prNumber: number, body: string, options?: AuthedClientOptions) {
  return authedFetch<PullRequestCommentResult>(
    `/api/v1/services/${enc(serviceId)}/pull-requests/${enc(String(prNumber))}/comments`,
    { method: "POST", body: JSON.stringify({ body }) },
    options,
  );
}
