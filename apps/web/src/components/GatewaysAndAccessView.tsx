import React, { useEffect, useRef, useState } from "react";
import {
  Activity,
  Check,
  Copy,
  Eye,
  KeyRound,
  Lock,
  RefreshCw,
  RotateCw,
  Server,
  Shield,
  ShieldCheck,
  Unlock,
  UserPlus,
  X,
} from "lucide-react";
import { apiFetch, copyTextSafely, formatUsd } from "../lib/api";
import type {
  AuthMigrationReceipt,
  ConnectivityProbeResult,
  FoundryResource,
  Principal,
  SecurityMode,
  Watermark,
} from "../types/api";
import { ActionButton, HelpTip, MaskedSecretInput, ModuleGuideBanner, UndoToastBar } from "./ActionPrimitives";

interface GatewayBoundModel {
  deployment_name: string;
  model_name: string;
  resource_name: string;
  region: string;
  capacity_tpm_k: number;
  is_chat: boolean;
}

interface GatewayInferenceTestResult {
  ok: boolean;
  status_code: number;
  latency_ms: number;
  model_tested: string;
  reply_preview: string;
  error_detail: string;
  curl_command: string;
}

interface GatewayNode {
  id: string;
  name: string;
  engine: string;
  target_type: string;
  host: string;
  os_family: string;
  port: number;
  endpoint: string;
  action: string;
  skipped_install: number;
  responses_api_ready: number;
  detected_version: string;
  synced_models_count: number;
  last_checked_at: string;
  has_admin_key?: number;
  callback_url?: string;
  last_polled_at?: string | null;
  last_poll_status?: string;
  ingested_count?: number;
  upstream_mode?: string;
  upstream_resource_name?: string;
  fg_bridge_url?: string;
  bind_host?: string;
  archived_at?: string;
  bound_models?: GatewayBoundModel[];
  recommended_test_model?: string;
}

export const GatewaysBootstrapView: React.FC<{
  gateways: GatewayNode[];
  archivedGateways?: GatewayNode[];
  resources?: FoundryResource[];
  onRefreshGateways: () => Promise<void>;
}> = ({ gateways, archivedGateways = [], resources = [], onRefreshGateways }) => {
  const [targetType, setTargetType] = useState<"local" | "ssh" | "external_url">("local");
  const [sshHost, setSshHost] = useState("ubuntu@10.0.1.24");
  const [sshPort, setSshPort] = useState(22);
  const [externalUrl, setExternalUrl] = useState("http://10.0.1.24:4000");
  const [adminKey, setAdminKey] = useState("");
  const [callbackBase, setCallbackBase] = useState("");
  const [engine, setEngine] = useState<"litellm" | "newapi">("litellm");
  const [upstreamMode, setUpstreamMode] = useState<"fg_bridge" | "azure_direct">("fg_bridge");
  const [upstreamResourceName, setUpstreamResourceName] = useState<string>("");
  const [fgBridgeUrl, setFgBridgeUrl] = useState<string>("http://host.docker.internal:8787/v1");
  const [bindHost, setBindHost] = useState<"127.0.0.1" | "0.0.0.0">("127.0.0.1");
  const [imageRegistry, setImageRegistry] = useState("");
  const [mode, setMode] = useState<"auto" | "check-only" | "provision">("auto");
  const [port, setPort] = useState(4000);
  const [dryRun, setDryRun] = useState(false);
  const [copiedGenKey, setCopiedGenKey] = useState(false);
  const [gwViewTab, setGwViewTab] = useState<"active" | "archived">("active");
  const [expandedGwModels, setExpandedGwModels] = useState<Record<string, boolean>>({});
  const [selectedTestModels, setSelectedTestModels] = useState<Record<string, string>>({});
  const [gwTestResults, setGwTestResults] = useState<Record<string, GatewayInferenceTestResult>>({});
  const [gwSampleCurls, setGwSampleCurls] = useState<Record<string, string>>({});
  const [deletingGwIds, setDeletingGwIds] = useState<string[]>([]);
  const [pendingDeleteGw, setPendingDeleteGw] = useState<{ gw: GatewayNode; timerId: number } | null>(null);
  const pendingDeleteRef = useRef<{ gw: GatewayNode; timerId: number } | null>(null);

  const hasProvisioningNode = gateways.some((g) => g.action === "provisioning_async");
  useEffect(() => {
    if (!hasProvisioningNode) return;
    const iv = window.setInterval(() => {
      void onRefreshGateways();
    }, 3000);
    return () => window.clearInterval(iv);
  }, [hasProvisioningNode, onRefreshGateways]);

  const commitGatewayDeleteNow = async (nodeId: string) => {
    try {
      await apiFetch(`/api/v1/gateways/${nodeId}`, { method: "DELETE" });
      await onRefreshGateways();
    } catch {
      // Ignore already-deleted or transient failure; refresh settles UI state
    } finally {
      setDeletingGwIds((prev) => prev.filter((id) => id !== nodeId));
    }
  };

  useEffect(() => {
    pendingDeleteRef.current = pendingDeleteGw;
  }, [pendingDeleteGw]);

  useEffect(() => {
    return () => {
      if (pendingDeleteRef.current) {
        window.clearTimeout(pendingDeleteRef.current.timerId);
        void apiFetch(`/api/v1/gateways/${pendingDeleteRef.current.gw.id}`, { method: "DELETE" }).catch(() => null);
      }
    };
  }, []);
  const [previewData, setPreviewData] = useState<{
    discovered_models: string[];
    effective_bridge_url?: string;
    litellm_config_yaml: string;
    docker_compose_yaml: string;
    newapi_channel_json: Record<string, unknown>;
  } | null>(null);
  const [previewTab, setPreviewTab] = useState<"config" | "compose">("config");
  const [probeMsg, setProbeMsg] = useState<string | null>(null);
  const [lastReport, setLastReport] = useState<Record<string, unknown> | null>(null);

  const buildPayload = () => ({
    target_type: targetType,
    ssh_host: targetType === "ssh" ? sshHost : null,
    ssh_port: sshPort,
    external_endpoint: targetType === "external_url" ? externalUrl : null,
    admin_key: adminKey,
    callback_base_url: callbackBase,
    engine,
    mode,
    port,
    bind_host: bindHost,
    dry_run: dryRun,
    wire_foundry_channels: true,
    upstream_mode: upstreamMode,
    upstream_resource_name: upstreamResourceName,
    fg_bridge_url: fgBridgeUrl,
    image_registry: imageRegistry,
    async_provision: !dryRun && targetType !== "external_url",
  });

  const runPreviewManifests = async () => {
    const res = await apiFetch<NonNullable<typeof previewData>>("/api/v1/gateways/preview", {
      method: "POST",
      body: JSON.stringify(buildPayload()),
    });
    setPreviewData(res);
  };

  const runBootstrap = async () => {
    try {
      const res = await apiFetch<Record<string, unknown>>("/api/v1/gateways/bootstrap", {
        method: "POST",
        body: JSON.stringify(buildPayload()),
      });
      setLastReport(res);
      await onRefreshGateways();
    } catch (err) {
      const msg = (err as Error).message || "";
      if (msg.toLowerCase().includes("failed to fetch") || msg.toLowerCase().includes("network")) {
        await new Promise((r) => window.setTimeout(r, 1500));
        await onRefreshGateways();
        setProbeMsg("网关容器正在后台拉取与启动中（公网连接抖动已自动重连恢复），请观察下方卡片状态变绿。");
        return;
      }
      throw err;
    }
  };

  const pollRemoteLogs = async () => {
    const res = await apiFetch<Record<string, unknown>>("/api/v1/gateways/poll", { method: "POST" });
    setLastReport(res);
    await onRefreshGateways();
  };

  return (
    <div className="space-y-6">
      <ModuleGuideBanner
        storageKey="gateways_bootstrap"
        title="NewAPI / LiteLLM 跨平台幂等部署舱"
        summary="支持 Ubuntu、CentOS 与 macOS：先探测环境是否已有实例，存在则自动无损纳管，绝不重复覆盖安装"
        steps={[
          { label: "① 幂等嗅探机制", detail: "自动扫描目标端口健康接口 (/health、/api/status)、Docker 容器与本地进程表。" },
          { label: "② 存在即跳过 (Adopt)", detail: "若检测到存量网关，直接跳过安装并把你的 Azure Foundry 模型同步至网关渠道。" },
          { label: "③ 安全预演模式", detail: "默认勾选预演（仅生成标准 docker-compose 与配置文件），取消勾选才拉起容器。" },
        ]}
      />

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-5">
        <div className="apple-card p-6 space-y-4 lg:col-span-2">
          <div className="flex items-center gap-2">
            <Server className="h-4 w-4 text-[#0071E3]" />
            <div>
              <h3 className="text-[15px] font-semibold text-[#1D1D1F]">网关引擎与目标主机配置</h3>
              <p className="text-[12px] text-[#86868B]">兼容 `/v1/responses` 与 Prompt Caching 透传</p>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2 rounded-xl bg-[#F5F5F7] p-1 text-[12px]">
            <button
              type="button"
              onClick={() => {
                setEngine("litellm");
                setPort(4000);
              }}
              className={`rounded-lg py-1.5 font-medium transition ${engine === "litellm" ? "bg-white shadow-sm text-[#1D1D1F]" : "text-[#86868B]"}`}
            >
              LiteLLM Proxy
            </button>
            <button
              type="button"
              onClick={() => {
                setEngine("newapi");
                setPort(3000);
              }}
              className={`rounded-lg py-1.5 font-medium transition ${engine === "newapi" ? "bg-white shadow-sm text-[#1D1D1F]" : "text-[#86868B]"}`}
            >
              NewAPI Gateway
            </button>
          </div>

          <div className="grid grid-cols-3 gap-1 rounded-xl bg-[#F5F5F7] p-1 text-[11px]">
            <button
              type="button"
              onClick={() => {
                setTargetType("local");
                if (fgBridgeUrl.includes("10.0.1.")) setFgBridgeUrl("http://host.docker.internal:8787/v1");
              }}
              className={`rounded-lg py-1.5 font-medium transition ${targetType === "local" ? "bg-white shadow-sm text-[#1D1D1F]" : "text-[#86868B]"}`}
            >
              本机部署
            </button>
            <button
              type="button"
              onClick={() => {
                setTargetType("ssh");
                if (fgBridgeUrl.includes("host.docker.internal")) setFgBridgeUrl("http://10.0.1.5:8787/v1");
              }}
              className={`rounded-lg py-1.5 font-medium transition ${targetType === "ssh" ? "bg-white shadow-sm text-[#1D1D1F]" : "text-[#86868B]"}`}
            >
              远端 SSH 部署
            </button>
            <button
              type="button"
              onClick={() => setTargetType("external_url")}
              className={`rounded-lg py-1.5 font-medium transition ${targetType === "external_url" ? "bg-white shadow-sm text-[#1D1D1F]" : "text-[#86868B]"}`}
            >
              纳管已有远端 URL
            </button>
          </div>

          {targetType === "external_url" && (
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">远端网关访问地址 (支持跨内网主动拉取日志)</label>
              <input
                value={externalUrl}
                onChange={(e) => setExternalUrl(e.target.value)}
                placeholder="http://10.0.1.24:4000"
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular text-[12px]"
              />
            </div>
          )}

          {targetType === "ssh" && (
            <div className="grid grid-cols-3 gap-2">
              <div className="col-span-2">
                <label className="block text-[11px] text-[#86868B] mb-1">SSH 目标 (user@host)</label>
                <input
                  value={sshHost}
                  onChange={(e) => setSshHost(e.target.value)}
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular text-[12px]"
                />
              </div>
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">SSH 端口</label>
                <input
                  type="number"
                  value={sshPort}
                  onChange={(e) => setSshPort(Number(e.target.value))}
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular text-[12px]"
                />
              </div>
            </div>
          )}

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">执行策略</label>
              <select
                value={mode}
                onChange={(e) => setMode(e.target.value as "auto" | "check-only" | "provision")}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 text-[12px]"
              >
                <option value="auto">Auto (存在则跳过并纳管)</option>
                <option value="check-only">仅嗅探环境不修改</option>
                <option value="provision">标准构建与渠道同步</option>
              </select>
            </div>
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">监听端口</label>
              <input
                type="number"
                value={port}
                onChange={(e) => setPort(Number(e.target.value))}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular text-[12px]"
              />
            </div>
          </div>

          <div className="space-y-2.5 text-[12px]">
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">
                绑定上游 Azure 账号 / Foundry 资源（多账号场景支持定向隔离绑定）
              </label>
              <select
                value={upstreamResourceName}
                onChange={(e) => setUpstreamResourceName(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 text-[12px]"
              >
                <option value="">全部已纳管 Foundry 资源 (自动聚合路由)</option>
                {resources
                  .filter((r) => !r.is_classic_empty_openai)
                  .map((r) => (
                    <option key={r.id} value={r.name}>
                      {r.name} ({r.region} · {r.subscription_name || r.account_alias || "Azure"})
                    </option>
                  ))}
              </select>
            </div>
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">
                上游模型接通模式（解决 Entra 禁用明文 Key 后 60m 令牌过期断流）
              </label>
              <select
                value={upstreamMode}
                onChange={(e) => setUpstreamMode(e.target.value as "fg_bridge" | "azure_direct")}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 text-[12px]"
              >
                <option value="fg_bridge">Foundry Guard 免密长效桥接 (:8787/v1 · 推荐 · 零 60m 断流)</option>
                <option value="azure_direct">直连 Azure Foundry 资源 (后台 36m 自动幂等热推令牌)</option>
              </select>
            </div>
            {upstreamMode === "fg_bridge" && (
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">
                  容器可达的 Foundry Guard 桥接地址（同机 Docker 自动走 `host.docker.internal`，跨机填内网 IP）
                </label>
                <input
                  autoComplete="off"
                  spellCheck={false}
                  value={fgBridgeUrl}
                  onChange={(e) => setFgBridgeUrl(e.target.value)}
                  placeholder="同机: http://host.docker.internal:8787/v1 | 远端VM填: http://<FG主机IP>:8787/v1"
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-1.5 font-mono-tabular text-[11px]"
                />
              </div>
            )}
            {targetType !== "external_url" && (
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">
                  Ubuntu / Linux 容器监听网卡策略（防 Docker 默认绕过 UFW 暴露公网）
                </label>
                <select
                  value={bindHost}
                  onChange={(e) => setBindHost(e.target.value as "127.0.0.1" | "0.0.0.0")}
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-1.5 text-[11.5px]"
                >
                  <option value="127.0.0.1">仅本机 / SSH 隧道安全访问 (127.0.0.1 · 推荐防裸奔)</option>
                  <option value="0.0.0.0">开放局域网 / 公网直接调用 (0.0.0.0 · 请配合 Azure NSG 白名单)</option>
                </select>
              </div>
            )}
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">
                网关 Admin / Master Key（留空自动生成强随机密钥并信封加密入库）
              </label>
              <MaskedSecretInput
                value={adminKey}
                onChange={setAdminKey}
                placeholder="留空自动生成 sk-fg-... 或粘贴已有网关 Root Token"
                ariaLabel="Gateway Admin Key"
                className="rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-1.5 text-[12px]"
              />
            </div>
            {targetType !== "external_url" && (
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">
                  企业内网私有镜像源前缀（选填 · 受限内网免连 Docker Hub/GHCR）
                </label>
                <input
                  autoComplete="off"
                  spellCheck={false}
                  value={imageRegistry}
                  onChange={(e) => setImageRegistry(e.target.value)}
                  placeholder="例如 registry.corp.internal/ai-mirrors (公网环境留空)"
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-1.5 font-mono-tabular text-[11px]"
                />
              </div>
            )}
            {engine === "litellm" && targetType !== "external_url" && (
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">
                  Foundry Guard 可达回调地址（选填 · 同网段服务器可开启实时 Webhook 推送）
                </label>
                <input
                  autoComplete="off"
                  spellCheck={false}
                  value={callbackBase}
                  onChange={(e) => setCallbackBase(e.target.value)}
                  placeholder="例如 http://10.0.1.5:8787 (本机在内网可留空，自动走 Pull 拉取)"
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-1.5 font-mono-tabular text-[11px]"
                />
              </div>
            )}
          </div>

          {targetType !== "external_url" && (
            <label className="flex items-center gap-2 text-[12px] text-[#515154]">
              <input type="checkbox" checked={dryRun} onChange={(e) => setDryRun(e.target.checked)} />
              安全预演模式（仅生成 Compose 与真实渠道清单，不拉起容器）
            </label>
          )}

          <div className="grid grid-cols-2 gap-2">
            <ActionButton
              variant="secondary"
              size="full"
              label="1. 预览真实配置"
              busyLabel="生成预览..."
              doneLabel="已生成预览"
              icon={<Eye className="h-3.5 w-3.5" />}
              onClick={runPreviewManifests}
            />
            <ActionButton
              size="full"
              label={dryRun ? "2. 仅生成预演清单" : `2. 部署 ${engine.toUpperCase()} 并注入模型`}
              busyLabel={dryRun ? "生成清单中..." : "拉起容器并注入模型 (首次约1~2m)..."}
              doneLabel="装配完成"
              onClick={runBootstrap}
            />
          </div>
        </div>

        <div className="apple-card p-6 lg:col-span-3 flex flex-col justify-between space-y-4">
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="text-[15px] font-semibold text-[#1D1D1F]">流水线执行回执与已纳管网关节点</h3>
                <div className="inline-flex rounded-xl bg-[#F5F5F7] p-0.5 text-[11.5px]">
                  <button
                    type="button"
                    onClick={() => setGwViewTab("active")}
                    className={`rounded-lg px-2.5 py-1 font-medium transition ${
                      gwViewTab === "active" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
                    }`}
                  >
                    在线纳管 ({gateways.length})
                  </button>
                  <button
                    type="button"
                    onClick={() => setGwViewTab("archived")}
                    className={`rounded-lg px-2.5 py-1 font-medium transition ${
                      gwViewTab === "archived" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
                    }`}
                  >
                    已归档 ({archivedGateways.length})
                  </button>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                {gwViewTab === "active" &&
                  gateways.some(
                    (g) =>
                      g.action === "dry_run_prepared" ||
                      Boolean(
                        g.last_poll_status &&
                          !["ok", "ready", "dry_run_preview", "missing_admin_key"].includes(g.last_poll_status)
                      )
                  ) && (
                    <ActionButton
                      size="sm"
                      variant="secondary"
                      label="一键归档预演/离线节点"
                      busyLabel="归档中..."
                      doneLabel="已归档"
                      onClick={async () => {
                        const res = await apiFetch<{ archived_count: number }>("/api/v1/gateways/archive-unreachable", {
                          method: "POST",
                        });
                        setProbeMsg(`已将 ${res.archived_count} 个预演或未就绪网关移入归档视图，停止后台无效轮询。`);
                        await onRefreshGateways();
                      }}
                    />
                  )}
                <ActionButton
                  size="sm"
                  variant="secondary"
                  label="立即拉取远端网关日志"
                  busyLabel="正在轮询远端日志..."
                  doneLabel="日志已同步至账本"
                  actionHint="主动请求已注册 LiteLLM (/spend/logs) 与 NewAPI (/api/log) 接口，穿透内网 NAT 拉回调用明细并去重入库"
                  icon={<RefreshCw className="h-3 w-3" />}
                  onClick={pollRemoteLogs}
                />
              </div>
            </div>

            {probeMsg && (
              <div className="mt-3 rounded-xl bg-emerald-50 border border-emerald-500/20 px-3.5 py-2 text-[12px] font-mono-tabular text-emerald-900 flex items-center justify-between gap-2">
                <span>{probeMsg}</span>
                <button
                  type="button"
                  onClick={() => setProbeMsg(null)}
                  className="shrink-0 rounded-full px-2 py-0.5 text-[11px] text-emerald-900 hover:bg-emerald-500/15"
                >
                  关闭 ×
                </button>
              </div>
            )}

            {/* Pure Read-Only WYSIWYG Config & Channel Mapping Previewer */}
            {previewData && (
              <div className="mt-4 rounded-2xl border border-black/10 bg-[#1D1D1F] p-4 text-white space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                  <span className="font-semibold text-emerald-400">
                    所见即所得配置预演（零落库副作用 · 已自动注入 {previewData.discovered_models.length} 个 Foundry 模型）
                  </span>
                  <div className="flex items-center gap-1.5">
                    <div className="inline-flex rounded-lg bg-white/10 p-0.5">
                      <button
                        type="button"
                        onClick={() => setPreviewTab("config")}
                        className={`rounded-md px-2.5 py-0.5 ${previewTab === "config" ? "bg-white text-[#1D1D1F] font-semibold" : "text-white/80"}`}
                      >
                        {engine === "litellm" ? "litellm_config.yaml" : "NewAPI Channel JSON"}
                      </button>
                      <button
                        type="button"
                        onClick={() => setPreviewTab("compose")}
                        className={`rounded-md px-2.5 py-0.5 ${previewTab === "compose" ? "bg-white text-[#1D1D1F] font-semibold" : "text-white/80"}`}
                      >
                        docker-compose.yml
                      </button>
                    </div>
                    <button
                      type="button"
                      onClick={() => setPreviewData(null)}
                      className="rounded-md bg-white/10 px-2 py-0.5 text-white/80 hover:bg-white/20"
                    >
                      收起 ×
                    </button>
                  </div>
                </div>
                <pre className="max-h-56 overflow-auto text-[11px] font-mono-tabular text-white/90">
                  {previewTab === "compose"
                    ? previewData.docker_compose_yaml
                    : engine === "litellm"
                    ? previewData.litellm_config_yaml
                    : JSON.stringify(previewData.newapi_channel_json, null, 2)}
                </pre>
              </div>
            )}

            {typeof lastReport?.generated_admin_key === "string" && lastReport.generated_admin_key && (
              <div className="mt-4 rounded-xl border border-emerald-500/30 bg-emerald-50/80 p-3.5 flex flex-wrap items-center justify-between gap-2 text-[12px]">
                <div>
                  <div className="font-semibold text-emerald-950">
                    {lastReport.admin_key_source === "reused_existing"
                      ? "✓ 已自动复用该网关持久加密托管的 Admin / Root Key（幂等不变更 · 不会冲掉运行中容器鉴权）："
                      : "✓ 首次自动签发并加密托管该网关 Admin / Root Key（后续重复执行将固定复用此密钥）："}
                  </div>
                  <code className="mt-1 inline-block select-all rounded bg-white px-2.5 py-0.5 font-mono-tabular text-[#1D1D1F] border border-black/10">
                    {lastReport.generated_admin_key}
                  </code>
                </div>
                <button
                  type="button"
                  onClick={async () => {
                    if (await copyTextSafely(String(lastReport.generated_admin_key))) setCopiedGenKey(true);
                  }}
                  className="inline-flex items-center gap-1 rounded-full bg-[#1D1D1F] px-3 py-1 text-[11px] font-medium text-white"
                >
                  {copiedGenKey ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
                  {copiedGenKey ? "已复制" : "复制 Admin Key"}
                </button>
              </div>
            )}

            {lastReport && (
              <div className="mt-4 rounded-xl bg-[#1D1D1F] p-4 text-[12px] text-white font-mono-tabular overflow-x-auto">
                <div className="flex items-center justify-between gap-2 mb-1">
                  <span className="text-emerald-400">
                    # Execution Result: {String(lastReport.action || "completed")} | skipped_install={String(lastReport.skipped_install)}
                  </span>
                  <button
                    type="button"
                    onClick={() => setLastReport(null)}
                    className="rounded-md bg-white/10 px-2 py-0.5 font-sans text-[11px] text-white/80 hover:bg-white/20"
                  >
                    收起回执 ×
                  </button>
                </div>
                <pre className="text-[11px] text-white/85">{JSON.stringify(lastReport, null, 2)}</pre>
              </div>
            )}

            <div className="mt-4 space-y-3">
              {(() => {
                const visibleList = (gwViewTab === "active" ? gateways : archivedGateways).filter(
                  (g) => !deletingGwIds.includes(g.id)
                );
                if (visibleList.length === 0) {
                  return (
                    <div className="rounded-xl border border-dashed border-black/10 p-6 text-center text-[13px] text-[#86868B]">
                      {gwViewTab === "active"
                        ? "尚未纳管活跃外部网关。取消勾选左侧「安全预演模式」并点击装配，即可一键部署或纳管节点。"
                        : "暂无已归档网关节点。"}
                    </div>
                  );
                }
                return visibleList.map((gw) => {
                  const isDryRunNode = gw.action === "dry_run_prepared";
                  const isProvisioning = gw.action === "provisioning_async";
                  const isFailedNode = gw.action === "provision_failed";
                  const boundModels = gw.bound_models || [];
                  const activeModelForTest =
                    selectedTestModels[gw.id] ||
                    gw.recommended_test_model ||
                    boundModels[0]?.deployment_name ||
                    "gpt-5.4";
                  const isModelsOpen = Boolean(expandedGwModels[gw.id]);
                  const testRes = gwTestResults[gw.id];
                  const pollOk =
                    !isDryRunNode &&
                    !isProvisioning &&
                    !isFailedNode &&
                    (!gw.last_poll_status || gw.last_poll_status === "ok" || gw.last_poll_status === "ready");
                  return (
                    <div key={gw.id} className="rounded-xl border border-black/[0.06] bg-[#F5F5F7]/60 p-4 space-y-3">
                      <div className="flex flex-wrap items-start justify-between gap-3">
                        <div className="min-w-0 flex-1 space-y-1.5">
                          <div className="flex flex-wrap items-center gap-2">
                            <span
                              className={`h-2 w-2 rounded-full ${
                                isProvisioning ? "bg-[#0071E3] animate-pulse" : pollOk ? "bg-emerald-500" : "bg-amber-500"
                              }`}
                            />
                            <span className="text-[14px] font-semibold text-[#1D1D1F]">{gw.name}</span>
                            <span
                              className={`rounded-full px-2.5 py-0.5 text-[11px] font-mono-tabular border ${
                                isProvisioning
                                  ? "bg-[#0071E3]/10 text-[#0071E3] border-[#0071E3]/20"
                                  : isFailedNode
                                  ? "bg-red-50 text-red-700 border-red-500/20"
                                  : "bg-white border-black/[0.06]"
                              }`}
                            >
                              {isProvisioning
                                ? "⏳ 正在后台拉取镜像并启动容器..."
                                : isDryRunNode
                                ? "预演清单 (未拉起容器)"
                                : isFailedNode
                                ? "⚠ 部署异常"
                                : gw.skipped_install
                                ? "✓ 已存在 · 跳过重复安装 (Adopted)"
                                : "✓ 容器已部署"}
                            </span>
                            {gw.upstream_resource_name && (
                              <span className="rounded-full bg-[#0071E3]/10 px-2 py-0.5 text-[10.5px] font-mono-tabular text-[#0071E3]">
                                上游: {gw.upstream_resource_name}
                              </span>
                            )}
                            {!pollOk && !isDryRunNode && (
                              <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] font-mono-tabular text-amber-900">
                                状态: {gw.last_poll_status}
                              </span>
                            )}
                          </div>
                          <div className="text-[12px] text-[#515154] font-mono-tabular">
                            OS: {gw.os_family} · Endpoint: {gw.endpoint} · 网卡: {gw.bind_host || "127.0.0.1"} · 模式: {gw.upstream_mode || "fg_bridge"}
                          </div>

                          {/* Visible Bound Model Pills + Expandable Full List & curl Helper */}
                          {boundModels.length > 0 && (
                            <div className="flex flex-wrap items-center gap-1 pt-0.5">
                              <span className="text-[11px] text-[#86868B] mr-0.5">可用模型:</span>
                              {boundModels.slice(0, 5).map((bm) => (
                                <button
                                  key={bm.deployment_name}
                                  type="button"
                                  onClick={() => {
                                    setSelectedTestModels((prev) => ({ ...prev, [gw.id]: bm.deployment_name }));
                                    setExpandedGwModels((prev) => ({ ...prev, [gw.id]: true }));
                                  }}
                                  className={`rounded-md px-1.5 py-0.5 text-[10.5px] font-mono-tabular border transition ${
                                    activeModelForTest === bm.deployment_name
                                      ? "border-[#0071E3] bg-[#0071E3]/10 text-[#0071E3] font-semibold"
                                      : "border-black/10 bg-white text-[#1D1D1F] hover:border-[#0071E3]/40"
                                  }`}
                                  title={`${bm.resource_name} (${bm.region}) · 点击选为测试模型`}
                                >
                                  {bm.deployment_name}
                                </button>
                              ))}
                              <button
                                type="button"
                                onClick={async () => {
                                  const nextOpen = !isModelsOpen;
                                  setExpandedGwModels((prev) => ({ ...prev, [gw.id]: nextOpen }));
                                  if (nextOpen && !gwSampleCurls[gw.id] && gw.has_admin_key) {
                                    try {
                                      const cred = await apiFetch<{ sample_curl?: string; inference_api_key?: string }>(
                                        `/api/v1/gateways/${gw.id}/credentials`
                                      );
                                      if (cred.sample_curl) {
                                        setGwSampleCurls((prev) => ({ ...prev, [gw.id]: String(cred.sample_curl) }));
                                      }
                                    } catch {
                                      // ignore
                                    }
                                  }
                                }}
                                className="rounded-md px-2 py-0.5 text-[10.5px] font-medium text-[#0071E3] hover:bg-[#0071E3]/10"
                              >
                                {isModelsOpen
                                  ? "收起列表 ▴"
                                  : `查看全部 ${boundModels.length} 个模型 & curl ▾`}
                              </button>
                            </div>
                          )}
                        </div>

                        <div className="text-right text-[12px] space-y-1.5">
                          <div className="font-semibold text-[#1D1D1F]">
                            已绑定 {boundModels.length || gw.synced_models_count} 个模型 · 归集 {gw.ingested_count ?? 0} 条日志
                          </div>
                          <div className="flex flex-wrap items-center justify-end gap-1.5">
                            {gwViewTab === "active" && isDryRunNode && gw.target_type === "local" && (
                              <ActionButton
                                size="sm"
                                variant="blue"
                                label="▶ 立即拉起容器"
                                busyLabel="启动任务中..."
                                doneLabel="已转后台启动"
                                onClick={async () => {
                                  await apiFetch("/api/v1/gateways/bootstrap", {
                                    method: "POST",
                                    body: JSON.stringify({
                                      target_type: "local",
                                      engine: gw.engine,
                                      mode: "auto",
                                      port: gw.port,
                                      bind_host: gw.bind_host || "127.0.0.1",
                                      dry_run: false,
                                      wire_foundry_channels: true,
                                      upstream_mode: gw.upstream_mode || "fg_bridge",
                                      upstream_resource_name: gw.upstream_resource_name || "",
                                      fg_bridge_url: gw.fg_bridge_url || "http://host.docker.internal:8787/v1",
                                      async_provision: true,
                                    }),
                                  });
                                  setProbeMsg(`已启动 ${gw.name} 容器拉取与模型自动注入，约 1~2 分钟自动就绪。`);
                                  await onRefreshGateways();
                                }}
                              />
                            )}
                            {gwViewTab === "active" && !isDryRunNode && !isProvisioning && (
                              <ActionButton
                                size="sm"
                                variant="blue"
                                label={`实测 ${activeModelForTest}`}
                                busyLabel="调用实测中..."
                                doneLabel="实测完成"
                                icon={<Activity className="h-3 w-3" />}
                                onClick={async () => {
                                  const tr = await apiFetch<GatewayInferenceTestResult>(
                                    `/api/v1/gateways/${gw.id}/test-inference`,
                                    {
                                      method: "POST",
                                      body: JSON.stringify({ model: activeModelForTest }),
                                    }
                                  );
                                  setGwTestResults((prev) => ({ ...prev, [gw.id]: tr }));
                                  if (tr.curl_command) {
                                    setGwSampleCurls((prev) => ({ ...prev, [gw.id]: tr.curl_command }));
                                  }
                                  await onRefreshGateways();
                                }}
                              />
                            )}
                            {Boolean(gw.has_admin_key) && !isDryRunNode && !isProvisioning && (
                              <ActionButton
                                size="sm"
                                variant="secondary"
                                label="复制调用 curl"
                                busyLabel="生成中..."
                                doneLabel="已复制 curl"
                                icon={<Copy className="h-3 w-3" />}
                                onClick={async () => {
                                  const cred = await apiFetch<{
                                    inference_api_key: string;
                                    endpoint: string;
                                    engine: string;
                                  }>(`/api/v1/gateways/${gw.id}/credentials`);
                                  const cmdTxt = `curl -sS ${cred.endpoint}/v1/chat/completions \\\n  -H "Authorization: Bearer ${cred.inference_api_key}" \\\n  -H "Content-Type: application/json" \\\n  -d '{"model":"${activeModelForTest}","messages":[{"role":"user","content":"Ping via ${cred.engine.toUpperCase()}"}]}'`;
                                  await copyTextSafely(cmdTxt);
                                  setGwSampleCurls((prev) => ({ ...prev, [gw.id]: cmdTxt }));
                                  setExpandedGwModels((prev) => ({ ...prev, [gw.id]: true }));
                                  setProbeMsg(
                                    cred.engine === "newapi"
                                      ? `已复制 ${gw.name} 客户端调用命令（已自动签发 NewAPI 专用客户端 sk-... 令牌，区别于管理台 Root Key）`
                                      : `已复制 ${gw.name} 调用命令（模型: ${activeModelForTest}）`
                                  );
                                }}
                              />
                            )}
                            {Boolean(gw.has_admin_key) && (
                              <ActionButton
                                size="sm"
                                variant="secondary"
                                label="管理密钥"
                                busyLabel="读取中..."
                                doneLabel="已复制"
                                icon={<KeyRound className="h-3 w-3" />}
                                onClick={async () => {
                                  const cred = await apiFetch<{
                                    admin_key: string;
                                    inference_api_key?: string;
                                    engine: string;
                                    newapi_root_password?: string;
                                  }>(`/api/v1/gateways/${gw.id}/credentials`);
                                  if (cred.admin_key) {
                                    await copyTextSafely(cred.admin_key);
                                    const extraPw =
                                      cred.engine === "newapi"
                                        ? ` | 后台 root 密码: ${cred.newapi_root_password || "见配置文件"}（注：调 /v1 接口请点左侧「复制调用 curl」使用客户端令牌 ${cred.inference_api_key || ""}）`
                                        : "";
                                    setProbeMsg(`已复制 ${gw.name} 管理台 Admin Key (${cred.admin_key})${extraPw}`);
                                  }
                                }}
                              />
                            )}
                            {gwViewTab === "active" && !isDryRunNode && !isProvisioning && (
                              <ActionButton
                                size="sm"
                                variant="secondary"
                                label="同步渠道"
                                busyLabel="推送中..."
                                doneLabel="已推送"
                                onClick={async () => {
                                  const sr = await apiFetch<{ status: string; pushed_models: number }>(
                                    `/api/v1/gateways/${gw.id}/sync-channels`,
                                    { method: "POST" }
                                  );
                                  setProbeMsg(`${gw.name} 渠道同步结果: ${sr.status} (${sr.pushed_models} models)`);
                                  await onRefreshGateways();
                                }}
                              />
                            )}
                            {gwViewTab === "active" && (
                              <button
                                type="button"
                                onClick={async () => {
                                  await apiFetch(`/api/v1/gateways/${gw.id}/archive`, { method: "POST" });
                                  await onRefreshGateways();
                                }}
                                className="rounded-full border border-black/10 bg-white px-2.5 py-1 text-[11px] font-medium text-[#515154] hover:bg-black/5"
                              >
                                归档
                              </button>
                            )}
                            {gwViewTab === "archived" && (
                              <button
                                type="button"
                                onClick={async () => {
                                  await apiFetch(`/api/v1/gateways/${gw.id}/unarchive`, { method: "POST" });
                                  await onRefreshGateways();
                                }}
                                className="rounded-full border border-[#0071E3]/30 bg-white px-2.5 py-1 text-[11px] font-medium text-[#0071E3] hover:bg-[#0071E3]/10"
                              >
                                恢复纳管
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => {
                                if (pendingDeleteGw) {
                                  window.clearTimeout(pendingDeleteGw.timerId);
                                  void commitGatewayDeleteNow(pendingDeleteGw.gw.id);
                                }
                                setDeletingGwIds((prev) => (prev.includes(gw.id) ? prev : [...prev, gw.id]));
                                const timerId = window.setTimeout(() => {
                                  setPendingDeleteGw((cur) => (cur?.gw.id === gw.id ? null : cur));
                                  void commitGatewayDeleteNow(gw.id);
                                }, 3200);
                                setPendingDeleteGw({ gw, timerId });
                              }}
                              className="rounded-full border border-red-500/20 bg-white px-2.5 py-1 text-[11px] font-medium text-red-700 hover:bg-red-50"
                            >
                              删除
                            </button>
                          </div>
                        </div>
                      </div>

                      {testRes && (
                        <div
                          className={`rounded-xl border px-3 py-2 text-[11.5px] font-mono-tabular ${
                            testRes.ok
                              ? "border-emerald-500/30 bg-emerald-50/80 text-emerald-950"
                              : "border-red-500/25 bg-red-50/80 text-red-800"
                          }`}
                        >
                          <div className="font-semibold">
                            {testRes.ok ? "✓ 网关全链路调用实测通过" : "⚠ 网关调用异常"} · 模型: {testRes.model_tested} · HTTP{" "}
                            {testRes.status_code} ({testRes.latency_ms}ms)
                          </div>
                          <div className="mt-0.5 font-sans text-[11px] break-words">
                            {testRes.ok ? `模型返回: ${testRes.reply_preview}` : testRes.error_detail}
                          </div>
                        </div>
                      )}

                      {isModelsOpen && boundModels.length > 0 && (
                        <div className="rounded-xl border border-black/[0.06] bg-white p-3 space-y-2.5 text-[11px]">
                          <div className="flex flex-wrap items-center justify-between gap-2 text-[#515154]">
                            <span>点击任一模型即可切换为实测与 `curl` 目标模型（共 {boundModels.length} 个）：</span>
                            <span className="font-mono-tabular text-[#0071E3]">当前已选: {activeModelForTest}</span>
                          </div>
                          <div className="flex flex-wrap gap-1.5">
                            {boundModels.map((bm) => (
                              <button
                                key={bm.deployment_name}
                                type="button"
                                onClick={() => setSelectedTestModels((prev) => ({ ...prev, [gw.id]: bm.deployment_name }))}
                                className={`rounded-lg px-2 py-1 font-mono-tabular text-[11px] border transition ${
                                  activeModelForTest === bm.deployment_name
                                    ? "border-[#0071E3] bg-[#0071E3] text-white font-semibold"
                                    : "border-black/10 bg-[#F5F5F7]/70 text-[#1D1D1F] hover:bg-white"
                                }`}
                              >
                                {bm.deployment_name}{" "}
                                <span className="opacity-70 text-[10px]">({bm.resource_name} · {bm.region})</span>
                              </button>
                            ))}
                          </div>
                          {gwSampleCurls[gw.id] && (
                            <pre className="rounded-lg bg-[#1D1D1F] p-2.5 text-[10.5px] font-mono-tabular text-emerald-300 overflow-x-auto">
                              {gwSampleCurls[gw.id].replace(/"model":"[^"]+"/, `"model":"${activeModelForTest}"`)}
                            </pre>
                          )}
                        </div>
                      )}
                    </div>
                  );
                });
              })()}
            </div>
          </div>

          <UndoToastBar
            message={pendingDeleteGw ? `即将移除网关节点「${pendingDeleteGw.gw.name}」（保留历史账本记录）` : null}
            onUndo={() => {
              if (pendingDeleteGw) {
                window.clearTimeout(pendingDeleteGw.timerId);
                setDeletingGwIds((prev) => prev.filter((id) => id !== pendingDeleteGw.gw.id));
                setPendingDeleteGw(null);
              }
            }}
            onDismiss={() => setPendingDeleteGw(null)}
          />

          <div className="rounded-xl bg-[#F5F5F7] p-3.5 text-[12px] text-[#515154]">
            命令行独立一键执行：<code className="font-mono-tabular text-[#1D1D1F]">./packages/bootstrap/bootstrap-gateway.sh --engine litellm --mode auto</code>
          </div>
        </div>
      </div>
    </div>
  );
};

export const AccessAndKeysView: React.FC<{
  resources: FoundryResource[];
  principals: Principal[];
  rotations: Array<{
    id: string;
    resource_name: string;
    previous_slot: string;
    new_slot: string;
    created_at: string;
    steps: Array<{ step: number; name: string; detail: string }>;
  }>;
  authMigrations?: AuthMigrationReceipt[];
  availableModels: string[];
  deployments?: Watermark[];
  onRefreshInventory: () => Promise<void>;
  onRefreshPrincipals: () => Promise<void>;
}> = ({
  resources,
  principals,
  rotations,
  authMigrations = [],
  availableModels,
  deployments = [],
  onRefreshInventory,
  onRefreshPrincipals,
}) => {
  const [newEmail, setNewEmail] = useState("");
  const [newName, setNewName] = useState("");
  const [newTeam, setNewTeam] = useState("AI Product");
  const [emailInvalid, setEmailInvalid] = useState(false);
  const [copiedBannerKey, setCopiedBannerKey] = useState(false);
  const [oneTimeKeyBanner, setOneTimeKeyBanner] = useState<{ email: string; key: string } | null>(null);
  const [undoInfo, setUndoInfo] = useState<{ msg: string; restore: () => Promise<void> } | null>(null);
  const [accessLayerTab, setAccessLayerTab] = useState<"layer1" | "layer2" | "rotations">("layer1");
  const [principalStatusFilter, setPrincipalStatusFilter] = useState<"active" | "frozen">("active");
  const [principalPage, setPrincipalPage] = useState(1);

  // Transactional Auth Migration & Pre/Post Active Model Connectivity Workbench state
  const [wizardResId, setWizardResId] = useState<string | null>(null);
  const [wizardTargetMode, setWizardTargetMode] = useState<SecurityMode>("entra_rbac");
  const [wizardExecMode, setWizardExecMode] = useState<"live_azure" | "dry_run" | "drill_rollback">("live_azure");
  const [wizardModel, setWizardModel] = useState<string>("");
  const [wizardKvName, setWizardKvName] = useState<string>("");
  const [showZshHelper, setShowZshHelper] = useState<boolean>(false);
  const [showFoldedClassicOpenAi, setShowFoldedClassicOpenAi] = useState<boolean>(false);
  const [copiedSnippet, setCopiedSnippet] = useState<string | null>(null);
  const [cardProbeResults, setCardProbeResults] = useState<Record<string, ConnectivityProbeResult>>({});
  const [migrationReceipt, setMigrationReceipt] = useState<AuthMigrationReceipt | null>(null);

  const openMigrationWizard = (res: FoundryResource, preferredMode?: SecurityMode) => {
    setWizardResId(res.id);
    const nextMode =
      preferredMode ||
      (res.disable_local_auth === 0 ? "entra_rbac" : res.security_mode === "entra_rbac" ? "auto_rotation" : "entra_rbac");
    setWizardTargetMode(nextMode);
    setWizardModel(res.recommended_probe_model || res.deployed_probe_models?.[0] || "");
    setWizardKvName(res.key_vault_name || `kv-${res.name.slice(0, 16)}`);
    setMigrationReceipt(null);
  };

  const runQuickConnectivityProbe = async (res: FoundryResource, customModel?: string) => {
    const dep = customModel !== undefined ? customModel : res.recommended_probe_model || "";
    const out = await apiFetch<{ probe: ConnectivityProbeResult }>(
      `/api/v1/foundry/resources/${res.id}/probe-connectivity`,
      {
        method: "POST",
        body: JSON.stringify({
          deployment_name: dep,
          auth_override: "auto",
          execute_live_azure: true,
        }),
      }
    );
    setCardProbeResults((prev) => ({ ...prev, [res.id]: out.probe }));
  };

  const executeTransactionalMigration = async (res: FoundryResource) => {
    const receipt = await apiFetch<AuthMigrationReceipt>(
      `/api/v1/foundry/resources/${res.id}/migrate-auth`,
      {
        method: "POST",
        body: JSON.stringify({
          target_mode: wizardTargetMode,
          probe_deployment: wizardModel,
          key_vault_name: wizardKvName,
          disable_local_auth_on_entra: true,
          execution_mode: wizardExecMode,
        }),
      }
    );
    setMigrationReceipt(receipt);
    await onRefreshInventory();
  };

  const [editingPrincipalId, setEditingPrincipalId] = useState<string | null>(null);
  const [editBudget, setEditBudget] = useState<number>(25);
  const [editRpm, setEditRpm] = useState<number>(60);
  const [editRegionsText, setEditRegionsText] = useState<string>("");
  const [editIpsText, setEditIpsText] = useState<string>("");

  const openPrincipalQuotaEditor = (p: Principal) => {
    setEditingPrincipalId((prev) => (prev === p.id ? null : p.id));
    setEditBudget(p.daily_budget_usd);
    setEditRpm(p.rpm_limit);
    setEditRegionsText((p.allowed_regions || []).join(", "));
    setEditIpsText((p.allowed_ips || []).join(", "));
  };

  const savePrincipalQuotaEditor = async (p: Principal) => {
    const parsedRegions = editRegionsText
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const parsedIps = editIpsText
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    await apiFetch(`/api/v1/principals/${p.id}`, {
      method: "PATCH",
      body: JSON.stringify({
        daily_budget_usd: Math.max(0.5, Number(editBudget) || 25),
        rpm_limit: Math.max(1, Math.round(Number(editRpm) || 60)),
        allowed_regions: parsedRegions,
        allowed_ips: parsedIps,
      }),
    });
    setEditingPrincipalId(null);
    await onRefreshPrincipals();
  };

  const togglePrincipalResourceIsolation = async (p: Principal, resourceName: string) => {
    if (resourceName === "__catalog__") return;
    const curRes = p.allowed_resources && p.allowed_resources.length > 0 ? p.allowed_resources : ["*"];
    let nextRes: string[];
    if (curRes.includes("*")) {
      nextRes = [resourceName];
    } else if (curRes.includes(resourceName)) {
      const rem = curRes.filter((x) => x !== resourceName);
      nextRes = rem.length > 0 ? rem : ["*"];
    } else {
      nextRes = Array.from(new Set([...curRes, resourceName]));
    }
    await apiFetch(`/api/v1/principals/${p.id}`, {
      method: "PATCH",
      body: JSON.stringify({ allowed_resources: nextRes }),
    });
    await onRefreshPrincipals();
  };

  const togglePrincipalModel = async (p: Principal, model: string) => {
    let nextModels: string[];
    if (p.allowed_models.includes("*")) {
      // Switching from wildcard (*) to explicit fine-grained list excluding clicked model
      nextModels = availableModels.filter((m) => m !== model);
    } else if (p.allowed_models.includes(model)) {
      nextModels = p.allowed_models.filter((m) => m !== model);
    } else {
      nextModels = [...p.allowed_models, model];
    }
    await apiFetch(`/api/v1/principals/${p.id}`, {
      method: "PATCH",
      body: JSON.stringify({ allowed_models: nextModels }),
    });
    await onRefreshPrincipals();
  };

  const toggleWildcardAllModels = async (p: Principal) => {
    const isAll = p.allowed_models.includes("*");
    const nextModels = isAll ? availableModels.slice(0, 3) : ["*"];
    await apiFetch(`/api/v1/principals/${p.id}`, {
      method: "PATCH",
      body: JSON.stringify({ allowed_models: nextModels }),
    });
    await onRefreshPrincipals();
  };

  const toggleResourceGroupModels = async (p: Principal, groupModels: string[]) => {
    const base = p.allowed_models.includes("*") ? [...availableModels] : [...p.allowed_models];
    const allGranted = groupModels.every((m) => base.includes(m));
    const nextModels = allGranted
      ? base.filter((m) => !groupModels.includes(m))
      : Array.from(new Set([...base, ...groupModels]));
    await apiFetch(`/api/v1/principals/${p.id}`, {
      method: "PATCH",
      body: JSON.stringify({ allowed_models: nextModels.length > 0 ? nextModels : groupModels.slice(0, 1) }),
    });
    await onRefreshPrincipals();
  };

  // Group models by Subscription -> Foundry Resource Endpoint
  const groupedDeployments = (() => {
    const map = new Map<
      string,
      {
        groupKey: string;
        subscriptionLabel: string;
        resourceName: string;
        region: string;
        endpoint: string;
        models: string[];
      }
    >();
    for (const r of resources) {
      map.set(r.name, {
        groupKey: r.name,
        subscriptionLabel: r.subscription_name || r.subscription_id || "Azure Subscription",
        resourceName: r.name,
        region: r.region,
        endpoint: r.endpoint,
        models: [],
      });
    }
    for (const d of deployments) {
      const mName = d.model_name || d.deployment_name;
      const rKey = d.resource_name || "default";
      if (!map.has(rKey)) {
        map.set(rKey, {
          groupKey: rKey,
          subscriptionLabel: d.subscription_name || d.subscription_id || "Azure Subscription",
          resourceName: rKey,
          region: d.region,
          endpoint: d.endpoint || "",
          models: [],
        });
      }
      const bucket = map.get(rKey)!;
      if (!bucket.models.includes(mName)) {
        bucket.models.push(mName);
      }
    }
    const groups = Array.from(map.values()).filter((g) => g.models.length > 0);
    const covered = new Set(groups.flatMap((g) => g.models));
    const ungrouped = availableModels.filter((m) => !covered.has(m));
    if (ungrouped.length > 0) {
      groups.push({
        groupKey: "__catalog__",
        subscriptionLabel: "平台标准目录 / 跨资源通用",
        resourceName: "通用模型路由池",
        region: "multi-region",
        endpoint: "",
        models: ungrouped,
      });
    }
    return groups;
  })();

  const toggleFreeze = async (p: Principal) => {
    const prevStatus = p.status;
    const nextStatus = prevStatus === "active" ? "frozen" : "active";
    await apiFetch(`/api/v1/principals/${p.id}`, {
      method: "PATCH",
      body: JSON.stringify({ status: nextStatus }),
    });
    await onRefreshPrincipals();
    if (nextStatus === "frozen") {
      setUndoInfo({
        msg: `已冻结 ${p.email}`,
        restore: async () => {
          await apiFetch(`/api/v1/principals/${p.id}`, {
            method: "PATCH",
            body: JSON.stringify({ status: "active" }),
          });
          await onRefreshPrincipals();
        },
      });
    }
  };

  const addPrincipal = async () => {
    if (!newEmail.trim() || !newEmail.includes("@")) {
      setEmailInvalid(true);
      return false;
    }
    const created = await apiFetch<{ email: string; virtual_key: string }>("/api/v1/principals", {
      method: "POST",
      body: JSON.stringify({
        email: newEmail.trim(),
        display_name: newName.trim() || newEmail.split("@")[0],
        team: newTeam,
        auth_mode: "entra_rbac",
        allowed_regions: ["eastus", "eastus2", "swedencentral"],
        allowed_models: ["gpt-6.2-sol", "gpt-5.4-mini"],
        rpm_limit: 60,
        tpm_limit: 100000,
        daily_budget_usd: 20.0,
      }),
    });
    setCopiedBannerKey(false);
    setOneTimeKeyBanner({ email: created.email, key: created.virtual_key });
    setNewEmail("");
    setNewName("");
    await onRefreshPrincipals();
    return true;
  };

  const rotatePrincipalVirtualKey = async (p: Principal) => {
    const rotated = await apiFetch<{ email: string; one_time_virtual_key: string }>(`/api/v1/principals/${p.id}/rotate-key`, {
      method: "POST",
    });
    setOneTimeKeyBanner({ email: rotated.email, key: rotated.one_time_virtual_key });
    await onRefreshPrincipals();
  };

  const modeBadgeStyle = (res: FoundryResource) => {
    const mode = res.security_mode;
    if (mode === "entra_rbac" && res.disable_local_auth === 1) {
      return {
        border: "border-l-4 border-l-emerald-500 border-black/[0.06]",
        badgeBg: "bg-emerald-500/12 text-emerald-800",
        badgeText: "● Entra 免密",
      };
    }
    if (mode === "entra_rbac" && res.disable_local_auth === 0) {
      return {
        border: "border-l-4 border-l-amber-500 border-black/[0.06]",
        badgeBg: "bg-amber-500/15 text-amber-900",
        badgeText: "● 静态Key未关",
      };
    }
    if (mode === "key_vault") {
      if (!res.key_vault_name) {
        return {
          border: "border-l-4 border-l-amber-500 border-black/[0.06]",
          badgeBg: "bg-amber-500/15 text-amber-900",
          badgeText: "● 静态 API Key",
        };
      }
      return {
        border: "border-l-4 border-l-[#0071E3] border-black/[0.06]",
        badgeBg: "bg-[#0071E3]/12 text-[#0071E3]",
        badgeText: "● Key Vault",
      };
    }
    return {
      border: "border-l-4 border-l-amber-500 border-black/[0.06]",
      badgeBg: "bg-amber-500/15 text-amber-900",
      badgeText: "● 双Key轮换",
    };
  };

  const wizardResource = resources.find((r) => r.id === wizardResId) || null;
  const primaryResources = resources.filter((r) => !r.is_classic_empty_openai);
  const foldedClassicResources = resources.filter((r) => r.is_classic_empty_openai);
  const displayedResources =
    showFoldedClassicOpenAi || primaryResources.length === 0 ? resources : primaryResources;

  const activePrincipals = principals.filter((p) => p.status === "active");
  const frozenPrincipals = principals.filter((p) => p.status !== "active");
  const visiblePrincipalsPool = principalStatusFilter === "active" ? activePrincipals : frozenPrincipals;
  const pPageSize = 5;
  const totalPrincipalPages = Math.max(1, Math.ceil(visiblePrincipalsPool.length / pPageSize));
  const safePrincipalPage = Math.min(principalPage, totalPrincipalPages);
  const pagedPrincipals = visiblePrincipalsPool.slice((safePrincipalPage - 1) * pPageSize, safePrincipalPage * pPageSize);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <ModuleGuideBanner
          storageKey="access_keys_two_layer"
          title="两层权限与密钥治理"
          summary="第 1 层管平台到微软云的免密/轮换鉴权；第 2 层管研发员工按订阅与模型的最小权限子密钥"
          steps={[
            { label: "① 第 1 层云端鉴权", detail: "每个资源三选一互斥生效，推荐 Entra RBAC 免密并禁用云端静态 Key。" },
            { label: "② 第 2 层子密钥限权", detail: "员工仅持 fg-vk 子密钥（库内 SHA-256 哈希），按订阅/资源勾选可调模型。" },
            { label: "③ 冻结自动归档", detail: "冻结后的员工账号自动归入「已冻结归档」视图，保持日常列表清爽。" },
          ]}
        />

        <div className="inline-flex rounded-2xl border border-black/[0.06] bg-white p-1 text-[12px] shadow-2xs">
          <button
            type="button"
            onClick={() => setAccessLayerTab("layer1")}
            className={`rounded-xl px-3.5 py-1.5 font-medium transition ${
              accessLayerTab === "layer1" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
            }`}
          >
            第 1 层 · 云端资源鉴权 ({resources.length})
          </button>
          <button
            type="button"
            onClick={() => setAccessLayerTab("layer2")}
            className={`rounded-xl px-3.5 py-1.5 font-medium transition ${
              accessLayerTab === "layer2" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
            }`}
          >
            第 2 层 · 员工子密钥 ({activePrincipals.length})
          </button>
          <button
            type="button"
            onClick={() => setAccessLayerTab("rotations")}
            className={`rounded-xl px-3.5 py-1.5 font-medium transition ${
              accessLayerTab === "rotations" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
            }`}
          >
            轮换与改造归档 ({rotations.length + authMigrations.length})
          </button>
        </div>
      </div>

      {/* Layer 1: Mutually-Exclusive Resource Security Cards + Transactional Migration & Auto-Rollback Workbench */}
      {accessLayerTab === "layer1" && (
      <div className="apple-card p-6 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
            Foundry 云端资源上游鉴权策略（三选一互斥 · 支持前后实测与失败自动回滚）
            <HelpTip
              term="零锁死鉴权改造与失败自动回滚"
              what="可将存量 API Key 一键自动改造为 Entra 免密、Key Vault 托管或双 Key 零停机轮换。改造前自动用该资源在用模型测通基线，新鉴权预检与改后实测 200 OK 方可落盘；任一环节失败立即自动回滚云端 ARM 与本地配置并验证原链路恢复。"
            />
          </h3>
          <Shield className="h-4 w-4 text-[#0071E3]" />
        </div>

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          {displayedResources.map((r) => {
            const st = modeBadgeStyle(r);
            const quickProbe = cardProbeResults[r.id];
            const isWizardOpen = wizardResId === r.id;
            const isClassicOpenAi = r.kind === "OpenAI";
            return (
              <div
                key={r.id}
                className={`overflow-hidden rounded-2xl border bg-white p-4 flex flex-col justify-between space-y-3.5 shadow-2xs transition ${
                  isWizardOpen ? "ring-2 ring-[#0071E3]" : ""
                } ${st.border}`}
              >
                <div className="space-y-3 min-w-0">
                  <div className="flex items-start justify-between gap-2 min-w-0">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-[14px] font-semibold text-[#1D1D1F] truncate" title={r.name}>
                          {r.name}
                        </span>
                        <span
                          className={`shrink-0 whitespace-nowrap rounded-md px-1.5 py-0.5 text-[9.5px] font-semibold ${
                            isClassicOpenAi
                              ? "bg-slate-500/12 text-slate-700"
                              : "bg-[#0071E3]/10 text-[#0071E3]"
                          }`}
                          title={
                            isClassicOpenAi
                              ? "传统单模态 Azure OpenAI 资源 (kind=OpenAI，仅限 OpenAI 模型)"
                              : "新一代 Microsoft Foundry 多模型统一资源 (kind=AIServices)"
                          }
                        >
                          {isClassicOpenAi ? "经典 Azure OpenAI" : "Microsoft Foundry"}
                        </span>
                      </div>
                      <div className="text-[11px] font-mono-tabular text-[#86868B] truncate">
                        {r.subscription_name ? `${r.subscription_name} · ` : ""}Region: {r.region} · RG: {r.resource_group}
                      </div>
                      <div className="mt-0.5 text-[10px] font-mono-tabular text-[#86868B] w-full truncate" title={r.endpoint}>
                        {r.endpoint}
                      </div>
                    </div>
                    <span className={`shrink-0 whitespace-nowrap rounded-full px-2.5 py-0.5 text-[10px] font-semibold ${st.badgeBg}`}>
                      {st.badgeText}
                    </span>
                  </div>

                  {/* Active Client Tools & Recommended Active Model Sniffer */}
                  <div className="rounded-xl bg-[#F5F5F7]/85 px-3 py-2 text-[10.5px] space-y-1">
                    <div className="flex items-center justify-between text-[#86868B]">
                      <span>活跃工具与在用模型感知</span>
                      <HelpTip
                        term="资源活跃调用方与默认探测模型"
                        what="自动识别消费该资源的客户端工具及近期调用量最高的模型，作为鉴权改造前后连通性实测的默认模型。"
                      />
                    </div>
                    <div className="flex flex-wrap gap-1">
                      {(r.active_client_tools && r.active_client_tools.length > 0
                        ? r.active_client_tools
                        : ["暂未捕获客户端请求"]
                      ).map((toolLabel) => (
                        <span
                          key={toolLabel}
                          className={`rounded-md px-2 py-0.5 text-[10px] font-medium ${
                            r.active_client_tools && r.active_client_tools.length > 0
                              ? "bg-[#0071E3]/10 text-[#0071E3]"
                              : "bg-black/[0.04] text-[#86868B]"
                          }`}
                        >
                          {toolLabel}
                        </span>
                      ))}
                      {r.recommended_probe_model ? (
                        <span className="rounded-md bg-emerald-500/10 px-2 py-0.5 text-[10px] font-mono-tabular font-medium text-emerald-800">
                          在用模型: {r.recommended_probe_model}
                        </span>
                      ) : (
                        <span className="rounded-md bg-black/[0.04] px-2 py-0.5 text-[10px] text-[#86868B]">
                          暂无模型部署 (支持数据面探针)
                        </span>
                      )}
                    </div>
                  </div>

                  {/* Mode Switcher Tabs -> Clicking opens Verified Migration Wizard */}
                  <div className="grid grid-cols-3 gap-1 rounded-xl bg-[#F5F5F7] p-1 text-[11px]">
                    {(
                      [
                        ["entra_rbac", "1. Entra 免密"],
                        ["key_vault", "2. Key Vault"],
                        ["auto_rotation", "3. 双Key轮换"],
                      ] as const
                    ).map(([m, label]) => (
                      <button
                        key={m}
                        type="button"
                        onClick={() => openMigrationWizard(r, m)}
                        className={`rounded-lg py-1.5 font-medium transition whitespace-nowrap ${
                          r.security_mode === m
                            ? m === "entra_rbac"
                              ? "bg-emerald-600 text-white shadow-xs"
                              : m === "key_vault"
                              ? "bg-[#0071E3] text-white shadow-xs"
                              : "bg-amber-500 text-white shadow-xs"
                            : "text-[#515154] hover:text-[#1D1D1F]"
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>

                  {/* Mutually-Exclusive Active Details Box */}
                  {r.security_mode === "entra_rbac" && (
                    <div className="rounded-xl bg-emerald-50/60 border border-emerald-500/15 p-3 text-[11px] space-y-1">
                      <div className="font-semibold text-emerald-900 flex items-center gap-1.5">
                        <ShieldCheck className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
                        <span className="truncate">
                          {r.disable_local_auth === 1
                            ? "静态 KEY1/KEY2 云端已禁用 (disableLocalAuth=true)"
                            : "本地策略为 Entra · 云端静态 Key 仍开启 (建议一键关停)"}
                        </span>
                      </div>
                      <div className="font-mono-tabular text-emerald-800/90">
                        STS 自动续期：每 {r.token_renewal_minutes}m · 支持导出 Codex `az get-access-token` 脚本
                      </div>
                    </div>
                  )}

                  {r.security_mode === "key_vault" && (
                    <div
                      className={`rounded-xl p-3 text-[11px] space-y-1 border ${
                        r.key_vault_name
                          ? "bg-[#0071E3]/[0.05] border-[#0071E3]/15"
                          : "bg-amber-50/70 border-amber-500/20"
                      }`}
                    >
                      <div className="font-semibold text-[#1D1D1F] flex items-center justify-between gap-1">
                        <span>{r.key_vault_name ? "密钥托管于 Azure Key Vault" : "云端静态 API Key 开启（尚未托管 Key Vault）"}</span>
                        {r.disable_local_auth === 0 && (
                          <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[9.5px] text-amber-900">云端静态Key开启</span>
                        )}
                      </div>
                      {r.key_vault_name ? (
                        <div className="font-mono-tabular text-[#515154] truncate">
                          Vault: {r.key_vault_name} · Secret: foundry-{r.name}-key
                        </div>
                      ) : (
                        <div className="text-[#515154]">
                          当前资源允许明文 API Key 访问，建议点击下方「鉴权改造向导」一键升级为 Entra 免密或托管至真实 Key Vault。
                        </div>
                      )}
                      <div className="text-[#86868B]">支持将现有 API Key 自动改造成 Entra 免密或双 Key 轮换。</div>
                    </div>
                  )}

                  {r.security_mode === "auto_rotation" && (
                    <div className="rounded-xl bg-amber-50/70 border border-amber-500/20 p-3 text-[11px] font-mono-tabular space-y-1">
                      <div className="font-sans font-semibold text-amber-950 flex justify-between">
                        <span>双槽位交替零停机轮换</span>
                        <span>在线槽: {r.active_key_slot.toUpperCase()}</span>
                      </div>
                      <div className={`truncate ${r.active_key_slot === "key1" ? "text-[#1D1D1F] font-semibold" : "text-[#86868B]"}`}>
                        KEY1 {r.active_key_slot === "key1" ? "(在用)" : "(备用)"}: {r.key1_masked}
                      </div>
                      <div className={`truncate ${r.active_key_slot === "key2" ? "text-[#1D1D1F] font-semibold" : "text-[#86868B]"}`}>
                        KEY2 {r.active_key_slot === "key2" ? "(在用)" : "(备用)"}: {r.key2_masked}
                      </div>
                    </div>
                  )}

                  {quickProbe && (
                    <div
                      className={`rounded-xl border px-3 py-2 text-[11px] font-mono-tabular space-y-0.5 ${
                        quickProbe.ok
                          ? "border-emerald-500/25 bg-emerald-50/70 text-emerald-900"
                          : "border-red-500/25 bg-red-50/70 text-red-800"
                      }`}
                    >
                      <div>
                        {quickProbe.ok ? "✓ 连通实测通过" : "⚠ 连通探测异常"} · {quickProbe.model_tested} · HTTP{" "}
                        {quickProbe.status_code} ({quickProbe.latency_ms}ms)
                      </div>
                      {quickProbe.detail && (
                        <div className="font-sans text-[10.5px] opacity-90 break-words">{quickProbe.detail}</div>
                      )}
                    </div>
                  )}
                </div>

                {/* Dual Action Bar: Quick Model Connectivity Test + Guided Migration / Rollback Wizard */}
                <div className="pt-1 grid grid-cols-2 gap-2">
                  <ActionButton
                    size="full"
                    variant="secondary"
                    label="实测模型连通"
                    busyLabel="拨测中..."
                    doneLabel="已测通"
                    icon={<Activity className="h-3.5 w-3.5 text-emerald-600" />}
                    onClick={() => runQuickConnectivityProbe(r)}
                  />
                  <button
                    type="button"
                    onClick={() => (isWizardOpen ? setWizardResId(null) : openMigrationWizard(r))}
                    className={`inline-flex w-full items-center justify-center gap-1.5 rounded-full px-3 py-2 text-[12px] font-medium transition ${
                      isWizardOpen
                        ? "bg-[#1D1D1F] text-white"
                        : "bg-[#0071E3] text-white hover:bg-[#0077ED]"
                    }`}
                  >
                    <RotateCw className="h-3.5 w-3.5" />
                    <span>{isWizardOpen ? "收起改造台" : "鉴权改造向导"}</span>
                  </button>
                </div>
              </div>
            );
          })}
        </div>

        {/* Auto-Collapsed 0-Deployment Classic Azure OpenAI Test Resources Bar */}
        {foldedClassicResources.length > 0 && primaryResources.length > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/75 px-4 py-2.5 text-[12px] text-[#515154]">
            <span>
              已区分传统单模态资产：{foldedClassicResources.length} 个 <strong>0 模型部署的经典 Azure OpenAI 测试资源</strong>（
              {foldedClassicResources
                .map((cr) => `${cr.name}${cr.disable_local_auth === 1 ? " · 企业策略已禁静态Key" : ""}`)
                .join("、")}
              ）默认折叠，避免干扰 Microsoft Foundry 生产视图。
            </span>
            <button
              type="button"
              onClick={() => setShowFoldedClassicOpenAi((v) => !v)}
              className="shrink-0 font-semibold text-[#0071E3] hover:underline"
            >
              {showFoldedClassicOpenAi ? "收起经典 OpenAI 测试资源 ▴" : "展开查看经典 OpenAI 资源 ▾"}
            </button>
          </div>
        )}

        {/* Inline Transactional Auth Migration, Pre/Post Probe & Auto-Rollback Workbench */}
        {wizardResource && (
          <div className="rounded-2xl border border-[#0071E3]/25 bg-[#F5F5F7]/75 p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="flex items-center gap-2">
                  <span className="rounded-full bg-[#0071E3] px-2.5 py-0.5 text-[10.5px] font-semibold text-white">
                    事务级自动回滚保护已开启
                  </span>
                  <h4 className="text-[14px] font-semibold text-[#1D1D1F]">
                    {wizardResource.name} · 鉴权无损改造与前后模型连通性实测台
                  </h4>
                </div>
                <p className="mt-0.5 text-[11.5px] text-[#515154]">
                  自动执行「Step 1 改前在用模型实测 → Step 2 目标凭据预检 → Step 3 云端 ARM/KeyVault 切换 → Step 4 改后模型实测」；任一步骤异常立即自动回滚至原状态并验证恢复。
                </p>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setShowZshHelper((v) => !v)}
                  className="rounded-full border border-black/12 bg-white px-3 py-1 text-[11.5px] font-medium text-[#1D1D1F] hover:bg-white/80"
                >
                  {showZshHelper ? "隐藏 Codex 免密脚本" : "生成 Codex 免密脚本 (.zsh)"}
                </button>
                <button
                  type="button"
                  onClick={() => setWizardResId(null)}
                  aria-label="关闭鉴权改造台"
                  className="rounded-full p-1.5 text-[#515154] hover:bg-black/5"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4 text-[12px]">
              <div>
                <label className="block text-[11px] text-[#515154] mb-1 font-medium">目标鉴权形态</label>
                <select
                  value={wizardTargetMode}
                  onChange={(e) => setWizardTargetMode(e.target.value as SecurityMode)}
                  className="w-full rounded-xl border border-black/12 bg-white px-3 py-2"
                >
                  <option value="entra_rbac">1. Entra 免密 (自动关停云端静态 Key)</option>
                  <option value="key_vault">2. Azure Key Vault 密钥库托管隔离</option>
                  <option value="auto_rotation">3. 双 Key 槽位零停机轮换 (KEY1⇄KEY2)</option>
                </select>
              </div>

              <div>
                <label className="block text-[11px] text-[#515154] mb-1 font-medium">前后连通实测模型 (当前账号在用)</label>
                <select
                  value={wizardModel}
                  onChange={(e) => setWizardModel(e.target.value)}
                  className="w-full rounded-xl border border-black/12 bg-white px-3 py-2 font-mono-tabular"
                >
                  {(wizardResource.deployed_probe_models && wizardResource.deployed_probe_models.length > 0 ? (
                    wizardResource.deployed_probe_models.map((m) => (
                      <option key={m} value={m}>
                        {m} {m === wizardResource.recommended_probe_model ? "(近期活跃推荐)" : ""}
                      </option>
                    ))
                  ) : (
                    <option value="">/openai/models (该资源无部署·测数据面鉴权)</option>
                  ))}
                </select>
              </div>

              <div>
                <label className="block text-[11px] text-[#515154] mb-1 font-medium">执行与回滚验证模式</label>
                <select
                  value={wizardExecMode}
                  onChange={(e) => setWizardExecMode(e.target.value as typeof wizardExecMode)}
                  className="w-full rounded-xl border border-black/12 bg-white px-3 py-2"
                >
                  <option value="live_azure">真实云端改造 + 前后实测 (失败自动回滚)</option>
                  <option value="dry_run">安全沙箱预演 (零云端 ARM 改动)</option>
                  <option value="drill_rollback">故障注入演练：模拟授权失败触发自动回滚</option>
                </select>
              </div>

              {wizardTargetMode === "key_vault" ? (
                <div>
                  <label className="block text-[11px] text-[#515154] mb-1 font-medium">目标 Azure Key Vault 名称</label>
                  <input
                    value={wizardKvName}
                    onChange={(e) => setWizardKvName(e.target.value)}
                    placeholder="如 kv-foundry-prod"
                    className="w-full rounded-xl border border-black/12 bg-white px-3 py-2 font-mono-tabular"
                  />
                </div>
              ) : (
                <div className="flex items-end">
                  <ActionButton
                    size="full"
                    variant="blue"
                    label="开始自动改造与前后实测"
                    busyLabel="正在执行改造与实测..."
                    doneLabel="流程执行完毕"
                    icon={<ShieldCheck className="h-3.5 w-3.5" />}
                    onClick={() => executeTransactionalMigration(wizardResource)}
                  />
                </div>
              )}
            </div>

            {wizardTargetMode === "key_vault" && (
              <div className="flex justify-end">
                <ActionButton
                  variant="blue"
                  label="开始托管至 Key Vault 并执行前后实测"
                  busyLabel="正在写入 Key Vault 并拨测..."
                  doneLabel="流程执行完毕"
                  icon={<ShieldCheck className="h-3.5 w-3.5" />}
                  onClick={() => executeTransactionalMigration(wizardResource)}
                />
              </div>
            )}

            {/* Codex Entra STS Token Helper Script Drawer */}
            {showZshHelper && (
              <div className="rounded-2xl bg-[#1D1D1F] p-4 text-white space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2 text-[11.5px]">
                  <span className="font-semibold text-emerald-400">
                    本机 Codex 免密短期令牌获取脚本 (`get-foundry-entra-token.zsh` · 已自动填入当前租户 ID)
                  </span>
                  <button
                    type="button"
                    onClick={async () => {
                      const txt =
                        migrationReceipt?.codex_entra_bundle?.zsh_token_script ||
                        wizardResource.codex_entra_zsh_script ||
                        "";
                      if (await copyTextSafely(txt)) setCopiedSnippet("zsh");
                    }}
                    className="inline-flex items-center gap-1 rounded-full bg-white/15 px-3 py-1 text-[11px] hover:bg-white/25"
                  >
                    {copiedSnippet === "zsh" ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
                    {copiedSnippet === "zsh" ? "已复制脚本" : "复制 zsh 脚本"}
                  </button>
                </div>
                <pre className="overflow-x-auto text-[11px] font-mono-tabular text-white/90">
                  {migrationReceipt?.codex_entra_bundle?.zsh_token_script || wizardResource.codex_entra_zsh_script}
                </pre>
              </div>
            )}

            {/* Before -> Steps -> After / Automatic Rollback Verification Receipt */}
            {migrationReceipt && migrationReceipt.resource_id === wizardResource.id && (
              <div
                className={`rounded-2xl border p-4 space-y-3 bg-white ${
                  migrationReceipt.rolled_back ? "border-amber-500/40" : "border-emerald-500/35"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2 text-[12.5px]">
                  <span
                    className={`font-semibold ${
                      migrationReceipt.rolled_back ? "text-amber-900" : "text-emerald-900"
                    }`}
                  >
                    {migrationReceipt.rolled_back
                      ? "↺ 检测到新鉴权未就绪 · 已自动无损回滚至原策略并验证原链路 200 OK 恢复！"
                      : `✓ 鉴权改造成功 (${migrationReceipt.from_mode} → ${migrationReceipt.to_mode}) · 前后在用模型实测全部 200 OK！`}
                  </span>
                  <span className="rounded-full bg-[#F5F5F7] px-2.5 py-0.5 text-[10.5px] font-mono-tabular text-[#515154]">
                    模式: {migrationReceipt.execution_mode} · 实测目标: {migrationReceipt.probe_model}
                  </span>
                </div>

                <div className="grid grid-cols-1 gap-3 lg:grid-cols-3 text-[11.5px]">
                  <div className="rounded-xl border border-black/[0.06] bg-[#F5F5F7]/60 p-3 space-y-1">
                    <div className="text-[10.5px] font-semibold text-[#86868B]">① 改造前基线实测 (Before)</div>
                    <div className="font-mono-tabular font-semibold text-[#1D1D1F]">
                      {migrationReceipt.pre_probe.auth_kind} · HTTP {migrationReceipt.pre_probe.status_code} (
                      {migrationReceipt.pre_probe.latency_ms}ms)
                    </div>
                    <div className="text-[11px] text-[#515154]">{migrationReceipt.pre_probe.detail}</div>
                  </div>

                  <div className="rounded-xl border border-black/[0.06] bg-[#F5F5F7]/60 p-3 space-y-1">
                    <div className="text-[10.5px] font-semibold text-[#86868B]">② 云端切换与门禁流水线</div>
                    <div className="space-y-1">
                      {migrationReceipt.steps.map((s) => (
                        <div key={s.step} className="text-[10.5px] text-[#1D1D1F] flex items-start gap-1">
                          <span
                            className={
                              s.status === "failed"
                                ? "text-amber-600 font-bold"
                                : s.status === "rolled_back"
                                ? "text-[#0071E3] font-bold"
                                : "text-emerald-600 font-bold"
                            }
                          >
                            {s.status === "failed" ? "!" : s.status === "rolled_back" ? "↺" : "✓"}
                          </span>
                          <span className="leading-snug">
                            <strong>{s.name}</strong>：{s.detail}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>

                  <div
                    className={`rounded-xl border p-3 space-y-1 ${
                      migrationReceipt.rolled_back
                        ? "border-emerald-500/25 bg-emerald-50/45"
                        : "border-emerald-500/25 bg-emerald-50/60"
                    }`}
                  >
                    <div className="text-[10.5px] font-semibold text-emerald-900">
                      {migrationReceipt.rolled_back ? "③ 自动回滚后恢复实测 (Recovered)" : "③ 改造后新鉴权验收 (After)"}
                    </div>
                    {migrationReceipt.rolled_back && migrationReceipt.rollback_probe ? (
                      <>
                        <div className="font-mono-tabular font-semibold text-emerald-900">
                          原 {migrationReceipt.rollback_probe.auth_kind} · HTTP{" "}
                          {migrationReceipt.rollback_probe.status_code} ({migrationReceipt.rollback_probe.latency_ms}ms)
                        </div>
                        <div className="text-[11px] text-emerald-800">{migrationReceipt.rollback_probe.detail}</div>
                      </>
                    ) : (
                      <>
                        <div className="font-mono-tabular font-semibold text-emerald-900">
                          新 {migrationReceipt.post_probe.auth_kind} · HTTP {migrationReceipt.post_probe.status_code} (
                          {migrationReceipt.post_probe.latency_ms}ms)
                        </div>
                        <div className="text-[11px] text-emerald-800">{migrationReceipt.post_probe.detail}</div>
                        {migrationReceipt.post_probe.legacy_key_rejected && (
                          <div className="text-[10.5px] font-semibold text-emerald-700">
                            ✓ 反向核验通过：旧静态 API Key 请求已被云端拒绝 (HTTP {migrationReceipt.post_probe.legacy_key_status_code})
                          </div>
                        )}
                      </>
                    )}
                  </div>
                </div>

                {migrationReceipt.remediation_cli && (
                  <div className="rounded-xl bg-[#1D1D1F] p-3 text-white space-y-1.5">
                    <div className="flex items-center justify-between text-[11px]">
                      <span className="text-amber-300 font-semibold">一键修复指引 CLI（执行赋权/建库后即可再次发起无损改造）：</span>
                      <button
                        type="button"
                        onClick={async () => {
                          if (await copyTextSafely(migrationReceipt.remediation_cli)) setCopiedSnippet("rem");
                        }}
                        className="rounded-full bg-white/15 px-2.5 py-0.5 text-[10.5px] hover:bg-white/25"
                      >
                        {copiedSnippet === "rem" ? "已复制命令" : "复制修复命令"}
                      </button>
                    </div>
                    <pre className="overflow-x-auto text-[10.5px] font-mono-tabular text-white/90">
                      {migrationReceipt.remediation_cli}
                    </pre>
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </div>
      )}

      {/* Dedicated Archived Key Rotation & Transactional Auth Migration History Tab */}
      {accessLayerTab === "rotations" && (
        <div className="apple-card p-6 space-y-5">
          {authMigrations.length > 0 && (
            <div className="space-y-3">
              <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
                鉴权改造与自动回滚审计归档（含前后模型连通实测回执）
              </h3>
              <div className="space-y-2.5">
                {authMigrations.map((m) => (
                  <div
                    key={m.id || m.migration_id}
                    className={`rounded-xl border p-3.5 text-[12px] space-y-1.5 ${
                      m.rolled_back ? "border-amber-500/25 bg-amber-50/40" : "border-emerald-500/20 bg-emerald-50/35"
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2 font-semibold">
                      <span>
                        {m.resource_name}: {m.from_mode} → {m.to_mode}{" "}
                        {m.rolled_back ? "(异常已自动无损回滚)" : "(改造与实测通过)"}
                      </span>
                      <span className="font-mono-tabular text-[11px] text-[#515154]">
                        {m.probe_model} · {m.created_at.slice(0, 19).replace("T", " ")}
                      </span>
                    </div>
                    <div className="text-[11px] font-mono-tabular text-[#515154]">
                      改前 HTTP {m.pre_probe?.status_code} ({m.pre_probe?.latency_ms}ms) →{" "}
                      {m.rolled_back && m.rollback_probe
                        ? `自动回滚恢复 HTTP ${m.rollback_probe.status_code} (${m.rollback_probe.latency_ms}ms)`
                        : `改后 HTTP ${m.post_probe?.status_code} (${m.post_probe?.latency_ms}ms)`}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="space-y-3">
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">6 步零停机双 Key 轮换审计归档（自动保留最近 50 次）</h3>
            {rotations.length === 0 ? (
              <div className="rounded-xl bg-[#F5F5F7]/70 p-6 text-center text-[12.5px] text-[#86868B]">
                暂无静态 Key 轮换记录（若资源处于 Entra 免密模式则无需轮换静态密钥）。
              </div>
            ) : (
              <div className="space-y-3">
                {rotations.map((rot) => (
                  <div key={rot.id} className="rounded-xl border border-emerald-500/20 bg-emerald-50/35 p-4 space-y-2">
                    <div className="flex items-center justify-between text-[12px] font-semibold text-emerald-900">
                      <span>
                        {rot.resource_name}: {rot.previous_slot.toUpperCase()} → {rot.new_slot.toUpperCase()}
                      </span>
                      <span className="font-mono-tabular text-[11px] text-[#515154]">{rot.created_at.slice(0, 19).replace("T", " ")}</span>
                    </div>
                    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
                      {rot.steps.map((s) => (
                        <div key={s.step} className="rounded-lg bg-white p-2 text-[11px] border border-emerald-500/15">
                          <div className="font-semibold text-[#1D1D1F] flex items-center gap-1">
                            <Check className="h-3 w-3 text-emerald-600" /> {s.step}. {s.name}
                          </div>
                          <div className="mt-0.5 text-[10px] text-[#515154] line-clamp-2">{s.detail}</div>
                        </div>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Layer 2: Fine-Grained Least-Privilege Principal Matrix (Filtered Active vs Frozen Archive + Paginated) */}
      {accessLayerTab === "layer2" && (
      <div className="apple-card p-6 space-y-4">
        {oneTimeKeyBanner && (
          <div className="rounded-xl border border-emerald-500/30 bg-emerald-50/70 p-4 flex flex-wrap items-center justify-between gap-3 text-[12px]">
            <div>
              <div className="font-semibold text-emerald-900">
                ✓ 已为 {oneTimeKeyBanner.email} 签发新受控 Virtual Key（支持 24h 双 Key 平滑过渡 · 不会踢掉旧设备）
              </div>
              <code className="mt-1 inline-block select-all rounded bg-white px-2.5 py-1 font-mono-tabular text-[#1D1D1F] border border-black/10">
                {oneTimeKeyBanner.key}
              </code>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={async () => {
                  const ok = await copyTextSafely(oneTimeKeyBanner.key);
                  if (ok) setCopiedBannerKey(true);
                }}
                className="inline-flex items-center gap-1 rounded-full bg-[#1D1D1F] px-3.5 py-1.5 text-[11px] font-medium text-white hover:bg-black"
              >
                {copiedBannerKey ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
                {copiedBannerKey ? "已复制密钥" : "复制密钥"}
              </button>
              <button
                type="button"
                onClick={() => setOneTimeKeyBanner(null)}
                aria-label="关闭密钥提示"
                className="rounded-full p-1.5 text-[#515154] hover:bg-black/5"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
              员工与业务子密钥矩阵
              <HelpTip
                term="最小权限微隔离与冻结归档"
                what="原生 Azure RBAC 只能授权到整个资源；此处签发的 fg-vk 子密钥（SHA-256 哈希落盘）可按订阅/资源精确勾选单模型与日预算。冻结后的账号自动归入「已冻结归档」。"
              />
            </h3>
            <div className="inline-flex rounded-xl bg-[#F5F5F7] p-0.5 text-[11.5px]">
              <button
                type="button"
                onClick={() => {
                  setPrincipalStatusFilter("active");
                  setPrincipalPage(1);
                }}
                className={`rounded-lg px-2.5 py-1 font-medium ${
                  principalStatusFilter === "active" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
                }`}
              >
                活跃中 ({activePrincipals.length})
              </button>
              <button
                type="button"
                onClick={() => {
                  setPrincipalStatusFilter("frozen");
                  setPrincipalPage(1);
                }}
                className={`rounded-lg px-2.5 py-1 font-medium ${
                  principalStatusFilter === "frozen" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
                }`}
              >
                已冻结归档 ({frozenPrincipals.length})
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <input
              placeholder="邮箱 (必填, 如 dev@contoso.com)"
              value={newEmail}
              onChange={(e) => {
                setNewEmail(e.target.value);
                if (emailInvalid) setEmailInvalid(false);
              }}
              className={`rounded-full border px-3 py-1.5 text-[12px] ${
                emailInvalid ? "border-amber-500 ring-2 ring-amber-500/30 bg-amber-50/40" : "border-black/10 bg-[#F5F5F7]"
              }`}
            />
            <input
              placeholder="姓名"
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              className="w-28 rounded-full border border-black/10 bg-[#F5F5F7] px-3 py-1.5 text-[12px]"
            />
            <input
              placeholder="团队"
              value={newTeam}
              onChange={(e) => setNewTeam(e.target.value)}
              className="w-28 rounded-full border border-black/10 bg-[#F5F5F7] px-3 py-1.5 text-[12px]"
            />
            <ActionButton
              variant="blue"
              label="签发凭证"
              busyLabel="签发中..."
              doneLabel="已签发"
              icon={<UserPlus className="h-3.5 w-3.5" />}
              onClick={addPrincipal}
            />
          </div>
        </div>

        <div className="space-y-3">
          {pagedPrincipals.length === 0 ? (
            <div className="rounded-xl bg-[#F5F5F7]/60 py-8 text-center text-[12.5px] text-[#86868B]">
              {principalStatusFilter === "active" ? "当前暂无活跃子密钥，可在右上角签发新凭证。" : "当前没有已冻结归档的账号。"}
            </div>
          ) : (
          pagedPrincipals.map((p) => {
            const hasWildcard = p.allowed_models.includes("*");
            return (
              <div
                key={p.id}
                className={`rounded-2xl border p-4 transition ${
                  p.status === "frozen" ? "border-slate-200 bg-slate-50/80 opacity-80" : "border-black/[0.06] bg-white"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className={`h-2 w-2 rounded-full ${p.status === "active" ? "bg-emerald-500" : "bg-slate-400"}`} />
                      <span className={`text-[14px] ${p.status === "active" ? "font-semibold text-[#1D1D1F]" : "font-normal text-slate-600"}`}>
                        {p.display_name}
                      </span>
                      <span className="font-mono-tabular text-[12px] text-[#86868B]">{p.email}</span>
                      <span className="rounded-full bg-[#F5F5F7] px-2.5 py-0.5 text-[11px] text-[#515154]">{p.team}</span>
                      {p.status === "frozen" && (
                        <span className="rounded-full bg-slate-200/80 px-2 py-0.5 text-[10px] text-slate-600">已冻结归档</span>
                      )}
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-3 text-[11px] font-mono-tabular text-[#515154]">
                      <span>Regions: {p.allowed_regions.length > 0 ? p.allowed_regions.join(", ") : "全部区域"}</span>
                      <span>
                        资源边界:{" "}
                        {!p.allowed_resources || p.allowed_resources.includes("*")
                          ? "全账号资源 (*)"
                          : p.allowed_resources.join(", ")}
                      </span>
                      <span>RPM≤{p.rpm_limit} · TPM≤{p.tpm_limit.toLocaleString()}</span>
                      <span>
                        日预算: {formatUsd(p.spent_today_usd)} / {formatUsd(p.daily_budget_usd)}
                      </span>
                      <span className="inline-flex items-center gap-1 text-[#515154]">
                        <KeyRound className="h-3 w-3" /> {p.virtual_key_masked} (SHA-256)
                      </span>
                      <button
                        type="button"
                        onClick={() => openPrincipalQuotaEditor(p)}
                        className="rounded-full border border-black/12 bg-[#F5F5F7] px-2.5 py-0.5 font-sans text-[10.5px] font-medium text-[#1D1D1F] hover:bg-black/5"
                      >
                        {editingPrincipalId === p.id ? "收起限额" : "改限额/IP"}
                      </button>
                      <ActionButton
                        size="sm"
                        variant="secondary"
                        label="重签密钥"
                        busyLabel="生成中..."
                        doneLabel="已重签"
                        actionHint="旧 Virtual Key 进入 24h 平滑过渡期，并生成一次性新密钥"
                        onClick={() => rotatePrincipalVirtualKey(p)}
                      />
                    </div>
                  </div>

                  <ActionButton
                    variant={p.status === "active" ? "danger" : "blue"}
                    label={p.status === "active" ? "冻结该账号" : "解除冻结"}
                    busyLabel="更新中..."
                    doneLabel={p.status === "active" ? "已冻结" : "已恢复"}
                    icon={p.status === "active" ? <Lock className="h-3.5 w-3.5" /> : <Unlock className="h-3.5 w-3.5" />}
                    onClick={() => toggleFreeze(p)}
                  />
                </div>

                {editingPrincipalId === p.id && (
                  <div className="mt-3 rounded-xl border border-[#0071E3]/20 bg-[#F5F5F7]/80 p-3 grid grid-cols-1 gap-2.5 sm:grid-cols-4 text-[11.5px]">
                    <div>
                      <label className="block text-[10px] text-[#86868B] mb-0.5">日预算上限 (USD)</label>
                      <input
                        type="number"
                        step="0.5"
                        value={editBudget}
                        onChange={(e) => setEditBudget(Number(e.target.value))}
                        className="w-full rounded-lg border border-black/10 bg-white px-2.5 py-1 font-mono-tabular"
                      />
                    </div>
                    <div>
                      <label className="block text-[10px] text-[#86868B] mb-0.5">每分钟请求上限 (RPM)</label>
                      <input
                        type="number"
                        value={editRpm}
                        onChange={(e) => setEditRpm(Number(e.target.value))}
                        className="w-full rounded-lg border border-black/10 bg-white px-2.5 py-1 font-mono-tabular"
                      />
                    </div>
                    <div>
                      <label className="block text-[10px] text-[#86868B] mb-0.5">允许 Regions (留空=不限区域)</label>
                      <input
                        value={editRegionsText}
                        onChange={(e) => setEditRegionsText(e.target.value)}
                        placeholder="如 eastus, eastus2, southeastasia"
                        className="w-full rounded-lg border border-black/10 bg-white px-2.5 py-1 font-mono-tabular"
                      />
                    </div>
                    <div>
                      <label className="block text-[10px] text-[#86868B] mb-0.5">IP / CIDR 白名单 (留空=不限)</label>
                      <div className="flex items-center gap-1.5">
                        <input
                          value={editIpsText}
                          onChange={(e) => setEditIpsText(e.target.value)}
                          placeholder="如 10.0.0.0/8"
                          className="w-full rounded-lg border border-black/10 bg-white px-2.5 py-1 font-mono-tabular"
                        />
                        <ActionButton
                          size="sm"
                          variant="blue"
                          label="保存"
                          busyLabel="..."
                          doneLabel="✓"
                          onClick={() => savePrincipalQuotaEditor(p)}
                        />
                      </div>
                    </div>
                  </div>
                )}

                <div className="mt-3 space-y-2.5 border-t border-black/[0.05] pt-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-[11px] font-semibold text-[#1D1D1F]">
                      精细化模型权限矩阵（按「订阅 ──▶ Foundry 资源 Endpoint」分组管理）：
                    </span>
                    <button
                      type="button"
                      onClick={() => void toggleWildcardAllModels(p)}
                      className={`rounded-full px-3 py-0.5 text-[11px] font-medium transition ${
                        hasWildcard
                          ? "bg-emerald-600 text-white shadow-2xs"
                          : "border border-dashed border-black/15 text-[#515154] hover:bg-[#F5F5F7]"
                      }`}
                      title="点击在「全模型通配权限 (*)」与「按订阅/资源精细勾选」之间切换"
                    >
                      {hasWildcard ? "✓ 全部资源全模型通配 (*) — 点击改为精细勾选" : "一键授予全资源通配权限 (*)"}
                    </button>
                  </div>

                  <div className="grid grid-cols-1 gap-2 lg:grid-cols-2">
                    {groupedDeployments.map((grp) => {
                      const allGroupGranted = hasWildcard || grp.models.every((m) => p.allowed_models.includes(m));
                      const resAllowedList = p.allowed_resources && p.allowed_resources.length > 0 ? p.allowed_resources : ["*"];
                      const isResScoped = !resAllowedList.includes("*");
                      const isThisResPermitted = !isResScoped || resAllowedList.includes(grp.resourceName);
                      return (
                        <div
                          key={grp.groupKey}
                          className={`rounded-xl border p-2.5 space-y-1.5 ${
                            isThisResPermitted
                              ? "border-black/[0.06] bg-[#F5F5F7]/55"
                              : "border-dashed border-black/10 bg-black/[0.02] opacity-60"
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2 text-[10.5px]">
                            <div className="truncate">
                              <span className="font-semibold text-[#1D1D1F]">{grp.resourceName}</span>
                              <span className="text-[#86868B] font-mono-tabular">
                                {" "}
                                · {grp.region} · {grp.subscriptionLabel}
                              </span>
                            </div>
                            <div className="flex items-center gap-2 shrink-0">
                              {grp.groupKey !== "__catalog__" && (
                                <button
                                  type="button"
                                  onClick={() => void togglePrincipalResourceIsolation(p, grp.resourceName)}
                                  className={`rounded-md px-1.5 py-0.5 text-[9.5px] font-medium ${
                                    isResScoped && isThisResPermitted
                                      ? "bg-emerald-600 text-white"
                                      : "bg-white border border-black/10 text-[#515154] hover:text-[#1D1D1F]"
                                  }`}
                                  title="多 Azure 账号防串号：将该子密钥物理锁死在允许调用的 Foundry 资源内"
                                >
                                  {isResScoped && isThisResPermitted ? "✓ 已锁此资源" : "锁此资源"}
                                </button>
                              )}
                              <button
                                type="button"
                                onClick={() => void toggleResourceGroupModels(p, grp.models)}
                                className="text-[10px] font-medium text-[#0071E3] hover:underline"
                              >
                                {allGroupGranted ? "取消本组" : "整组授权"}
                              </button>
                            </div>
                          </div>
                          {grp.endpoint && (
                            <div className="text-[9.5px] font-mono-tabular text-[#86868B] truncate">{grp.endpoint}</div>
                          )}
                          <div className="flex flex-wrap gap-1.5 pt-0.5">
                            {grp.models.map((m) => {
                              const granted = hasWildcard || p.allowed_models.includes(m);
                              return (
                                <button
                                  key={`${grp.groupKey}-${m}`}
                                  type="button"
                                  onClick={() => void togglePrincipalModel(p, m)}
                                  className={`rounded-full px-2.5 py-0.5 text-[11px] font-mono-tabular transition ${
                                    hasWildcard
                                      ? "bg-emerald-500/12 text-emerald-800 border border-emerald-500/20"
                                      : granted
                                      ? "bg-[#1D1D1F] text-white"
                                      : "bg-white border border-black/10 text-[#86868B] hover:bg-black/5"
                                  }`}
                                >
                                  {granted ? "✓ " : "+ "}
                                  {m}
                                </button>
                              );
                            })}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              </div>
            );
          })
          )}
          {totalPrincipalPages > 1 && (
            <div className="flex items-center justify-between pt-2 text-[11px] text-[#515154]">
              <span>
                共 {visiblePrincipalsPool.length} 个身份 · 第 {safePrincipalPage}/{totalPrincipalPages} 页
              </span>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={safePrincipalPage <= 1}
                  onClick={() => setPrincipalPage((p) => Math.max(1, p - 1))}
                  className="rounded-lg border border-black/10 bg-white px-2.5 py-1 disabled:opacity-40"
                >
                  上一页
                </button>
                <button
                  type="button"
                  disabled={safePrincipalPage >= totalPrincipalPages}
                  onClick={() => setPrincipalPage((p) => Math.min(totalPrincipalPages, p + 1))}
                  className="rounded-lg border border-black/10 bg-white px-2.5 py-1 disabled:opacity-40"
                >
                  下一页
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
      )}

      <UndoToastBar
        message={undoInfo?.msg || null}
        onUndo={async () => {
          if (undoInfo) await undoInfo.restore();
        }}
        onDismiss={() => setUndoInfo(null)}
      />
    </div>
  );
};
