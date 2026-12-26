"use client";

import type { Build, BuildSummary, CodeService } from "@jb-one/shared-types";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Input, Label } from "@/components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { listBuilds, listServices, triggerBuild } from "@/lib/code-services-api";
import { describeFailure, type AuthedClientOptions } from "@/lib/projects-api";
import { ServiceStatePill, TestDeploySection, proxyPath, useTestDeployInfo } from "./service-deploy-status";
import { BuildDetail } from "./build-detail";
import {
  BuildStatusPill,
  formatDateTime,
  formatDuration,
  shortCommit,
  TRIGGER_LABEL,
} from "./build-status";

type Loadable<T> =
  | { phase: "loading" }
  | { phase: "ready"; data: T }
  | { phase: "error"; message: string };

const KIND_LABEL: Record<CodeService["kind"], string> = { api: "api", page: "page" };

/** 程式碼服務分頁：服務列表 → 建置列表 → 建置詳情，另有手動建置與重試。 */
export function CodeServicesTab({
  applicationId,
  clientOptions,
  initialServiceId = null,
  initialBuildId = null,
  applicationCode,
  onOpenSecrets,
}: {
  applicationId: string;
  /** 應用代碼：用來組出預覽（代理）路徑；沒給就不顯示預覽欄 */
  applicationCode?: string;
  /** 等待憑證時「前往憑證設定」；沒給就不顯示連結 */
  onOpenSecrets?: () => void;
  clientOptions?: AuthedClientOptions;
  /** 從工作區右欄的建置連結進來時，直接選到這個服務與建置 */
  initialServiceId?: string | null;
  initialBuildId?: string | null;
}) {
  const [services, setServices] = useState<Loadable<CodeService[]>>({ phase: "loading" });
  const [serviceId, setServiceId] = useState<string | null>(initialServiceId);
  /** `serviceId` 記錄這份列表屬於哪個服務；換服務時列表視為載入中。 */
  const [buildsState, setBuilds] = useState<Loadable<BuildSummary[]> & { serviceId?: string }>({ phase: "loading" });
  const builds: Loadable<BuildSummary[]> =
    buildsState.serviceId === serviceId ? buildsState : { phase: "loading" };
  const [buildId, setBuildId] = useState<string | null>(initialBuildId);
  const [branch, setBranch] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [triggerError, setTriggerError] = useState<string | null>(null);
  const deployState = useTestDeployInfo(applicationId, clientOptions);

  useEffect(() => {
    let cancelled = false;
    void listServices(applicationId, clientOptions).then((result) => {
      if (cancelled) return;
      setServices(
        result.ok ? { phase: "ready", data: result.data } : { phase: "error", message: describeFailure(result) },
      );
    });
    return () => {
      cancelled = true;
    };
  }, [applicationId, clientOptions]);

  useEffect(() => {
    if (!serviceId) return;
    let cancelled = false;
    void listBuilds(serviceId, {}, clientOptions).then((result) => {
      if (cancelled) return;
      setBuilds(
        result.ok
          ? { phase: "ready", data: result.data, serviceId }
          : { phase: "error", message: describeFailure(result), serviceId },
      );
    });
    return () => {
      cancelled = true;
    };
  }, [serviceId, clientOptions]);

  /** 新建置（手動、重試）放到列表最前面，並同步服務的「最新建置」。 */
  const addBuild = useCallback((build: Build) => {
    setBuilds((prev) =>
      prev.phase === "ready"
        ? { ...prev, data: [build, ...prev.data.filter((b) => b.id !== build.id)] }
        : prev,
    );
    setServices((prev) =>
      prev.phase === "ready"
        ? {
            phase: "ready",
            data: prev.data.map((s) => (s.id === build.service_id ? { ...s, current_build: build } : s)),
          }
        : prev,
    );
  }, []);

  /** 詳情輪詢到新狀態時，列表與服務的最新建置跟著更新。 */
  const syncBuild = useCallback((build: Build) => {
    setBuilds((prev) =>
      prev.phase === "ready" ? { ...prev, data: prev.data.map((b) => (b.id === build.id ? build : b)) } : prev,
    );
    setServices((prev) =>
      prev.phase === "ready"
        ? {
            phase: "ready",
            data: prev.data.map((s) => (s.current_build?.id === build.id ? { ...s, current_build: build } : s)),
          }
        : prev,
    );
  }, []);

  const selectService = (id: string) => {
    if (id === serviceId) return;
    setServiceId(id);
    setBuildId(null);
    setTriggerError(null);
    setBranch("");
  };

  const submitBuild = async (event: FormEvent) => {
    event.preventDefault();
    if (!serviceId) return;
    const value = branch.trim();
    if (!value) {
      setTriggerError("請輸入要建置的分支。");
      return;
    }
    setSubmitting(true);
    setTriggerError(null);
    const result = await triggerBuild(serviceId, { branch: value }, clientOptions);
    setSubmitting(false);
    if (!result.ok) {
      setTriggerError(describeFailure(result));
      return;
    }
    addBuild(result.data);
    setBuildId(result.data.id);
    setBranch("");
  };

  if (services.phase === "loading") return <LoadingState label="正在載入程式碼服務…" />;
  if (services.phase === "error") return <ErrorState title="無法載入程式碼服務">{services.message}</ErrorState>;
  if (services.data.length === 0) {
    return (
      <EmptyState title="還沒有程式碼服務">
        應用 repo 的 jb-one.manifest.json 還沒有服務；AI 產生程式碼服務後會出現在這裡。
      </EmptyState>
    );
  }

  const selected = services.data.find((s) => s.id === serviceId) ?? null;

  return (
    <div className="space-y-5">
      <TestDeploySection state={deployState} onOpenSecrets={onOpenSecrets} />
      <Copy paper="white" aria-labelledby="services-title">
        <h2 id="services-title" className="mb-3">
          程式碼服務 <span className="data text-ink-3">{services.data.length}</span>
        </h2>
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left">
            <thead>
              <tr className="text-xs text-ink-2">
                <th scope="col" className="py-1.5 pr-3 font-medium">名稱</th>
                <th scope="col" className="py-1.5 pr-3 font-medium">種類</th>
                <th scope="col" className="py-1.5 pr-3 font-medium">用途</th>
                <th scope="col" className="py-1.5 pr-3 font-medium">最新建置</th>
                <th scope="col" className="py-1.5 pr-3 font-medium">分支@commit</th>
                <th scope="col" className="py-1.5 pr-3 font-medium">測試環境狀態</th>
                {applicationCode ? <th scope="col" className="py-1.5 font-medium">預覽路徑</th> : null}
              </tr>
            </thead>
            <tbody>
              {services.data.map((service) => (
                <tr key={service.id} className="border-t border-dashed border-rule hover:bg-copy4">
                  <td className="py-2 pr-3">
                    <button
                      type="button"
                      aria-pressed={service.id === serviceId}
                      onClick={() => selectService(service.id)}
                      className="data font-bold underline-offset-2 hover:underline"
                    >
                      {service.name}
                    </button>
                  </td>
                  <td className="data py-2 pr-3">{KIND_LABEL[service.kind]}</td>
                  <td className="py-2 pr-3">{service.purpose ?? <span className="text-ink-3">—</span>}</td>
                  <td className="py-2 pr-3">
                    {service.current_build ? (
                      <BuildStatusPill status={service.current_build.status} />
                    ) : (
                      <span className="text-ink-3">尚未建置</span>
                    )}
                  </td>
                  <td className="data py-2 pr-3">
                    {service.current_build
                      ? `${service.current_build.git_branch}@${shortCommit(service.current_build.git_commit)}`
                      : "—"}
                  </td>
                  <td className="py-2 pr-3">
                    {deployState.phase === "ready" && deployState.info.services[service.name] ? (
                      <ServiceStatePill status={deployState.info.services[service.name]!.status} />
                    ) : (
                      <span className="text-ink-3">尚未部署</span>
                    )}
                  </td>
                  {applicationCode ? (
                    <td className="data py-2">
                      {deployState.phase === "ready" && deployState.info.services[service.name] ? (
                        <code title="服務在內部網路，瀏覽器不能直連；經平台代理並帶登入權杖呼叫">
                          {proxyPath(applicationCode, service.name)}
                        </code>
                      ) : (
                        <span className="text-ink-3">—</span>
                      )}
                    </td>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {applicationCode ? (
          <p className="mt-2 text-ink-3">
            預覽路徑是平台代理：服務在內部網路，沒有對外網址；後端目前沒有提供預覽網址端點，這裡顯示代理路徑，呼叫時要帶登入權杖。
          </p>
        ) : null}
      </Copy>

      {selected ? (
        <Copy paper="white" aria-labelledby="builds-title">
          <h2 id="builds-title" className="mb-3">
            建置紀錄・<span className="data">{selected.name}</span>
          </h2>

          {selected.can_manage ? (
            <form
              className="mb-4 flex flex-wrap items-end gap-3"
              aria-label="手動建置"
              onSubmit={(e) => void submitBuild(e)}
              noValidate
            >
              <div className="min-w-[200px] flex-1">
                <Label htmlFor="build-branch">分支</Label>
                <Input
                  id="build-branch"
                  value={branch}
                  maxLength={200}
                  required
                  autoComplete="off"
                  onChange={(e) => setBranch(e.target.value)}
                />
              </div>
              <Button type="submit" disabled={submitting}>開始建置</Button>
            </form>
          ) : null}
          {triggerError ? <ErrorState title="無法開始建置" className="mb-4">{triggerError}</ErrorState> : null}

          {builds.phase === "loading" ? <LoadingState label="正在載入建置…" /> : null}
          {builds.phase === "error" ? <ErrorState title="無法載入建置">{builds.message}</ErrorState> : null}
          {builds.phase === "ready" && builds.data.length === 0 ? (
            <EmptyState title="還沒有建置">這個服務還沒有建置紀錄。</EmptyState>
          ) : null}
          {builds.phase === "ready" && builds.data.length > 0 ? (
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left">
                <thead>
                  <tr className="text-xs text-ink-2">
                    <th scope="col" className="py-1.5 pr-3 font-medium">狀態</th>
                    <th scope="col" className="py-1.5 pr-3 font-medium">觸發來源</th>
                    <th scope="col" className="py-1.5 pr-3 font-medium">分支</th>
                    <th scope="col" className="py-1.5 pr-3 font-medium">commit</th>
                    <th scope="col" className="py-1.5 pr-3 text-right font-medium">第幾次</th>
                    <th scope="col" className="py-1.5 pr-3 text-right font-medium">耗時</th>
                    <th scope="col" className="py-1.5 text-right font-medium">建立時間</th>
                  </tr>
                </thead>
                <tbody>
                  {builds.data.map((build) => (
                    <tr
                      key={build.id}
                      onClick={() => setBuildId(build.id)}
                      className="cursor-pointer border-t border-dashed border-rule hover:bg-copy4"
                    >
                      <td className="py-2 pr-3">
                        <button
                          type="button"
                          aria-label={`開啟建置 ${shortCommit(build.git_commit)} 第 ${build.attempt} 次`}
                          aria-pressed={build.id === buildId}
                          onClick={() => setBuildId(build.id)}
                        >
                          <BuildStatusPill status={build.status} />
                        </button>
                      </td>
                      <td className="py-2 pr-3">{TRIGGER_LABEL[build.trigger]}</td>
                      <td className="data py-2 pr-3">{build.git_branch}</td>
                      <td className="data py-2 pr-3">{shortCommit(build.git_commit)}</td>
                      <td className="data py-2 pr-3 text-right">{build.attempt}</td>
                      <td className="data py-2 pr-3 text-right">{formatDuration(build.duration_ms)}</td>
                      <td className="data py-2 text-right">{formatDateTime(build.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
        </Copy>
      ) : null}

      {buildId ? (
        <Copy paper="white" aria-labelledby="build-detail-title">
          <h2 id="build-detail-title" className="mb-3">建置詳情</h2>
          <BuildDetail
            key={buildId}
            buildId={buildId}
            clientOptions={clientOptions}
            onBuildUpdate={syncBuild}
            onRetried={(build) => {
              addBuild(build);
              setBuildId(build.id);
            }}
          />
        </Copy>
      ) : null}
    </div>
  );
}
