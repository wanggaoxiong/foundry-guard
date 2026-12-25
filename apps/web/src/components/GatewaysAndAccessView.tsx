import React, { useEffect, useRef, useState } from "react";
import {
  Activity,
  Check,
  ChevronUp,
  Copy,
  Eye,
  KeyRound,
  Lock,
  MoreHorizontal,
  Plus,
  RefreshCw,
  RotateCw,
  Settings2,
  Shield,
  ShieldCheck,
  Sparkles,
  Trash2,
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
  resources_serving?: string[];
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
  upstream_resources?: string[];
  is_auto_all_resources?: boolean;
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
  const [showDeployForm, setShowDeployForm] = useState<boolean>(gateways.length === 0);
  const [showAdvancedOpts, setShowAdvancedOpts] = useState(false);
  const [targetType, setTargetType] = useState<"local" | "ssh" | "external_url">("local");
  const [sshHost, setSshHost] = useState("ubuntu@10.0.1.24");
  const [sshPort, setSshPort] = useState(22);
  const [externalUrl, setExternalUrl] = useState("http://10.0.1.24:4000");
  const [adminKey, setAdminKey] = useState("");
  const [callbackBase, setCallbackBase] = useState("");
  const [engine, setEngine] = useState<"litellm" | "newapi">("litellm");
  const [upstreamMode, setUpstreamMode] = useState<"fg_bridge" | "azure_direct">("fg_bridge");
  const [deploySelectedRes, setDeploySelectedRes] = useState<string[]>([]);
  const [fgBridgeUrl, setFgBridgeUrl] = useState<string>("http://host.docker.internal:8787/v1");
  const [bindHost, setBindHost] = useState<"127.0.0.1" | "0.0.0.0">("127.0.0.1");
  const [imageRegistry, setImageRegistry] = useState("");
  const [mode, setMode] = useState<"auto" | "check-only" | "provision">("auto");
  const [port, setPort] = useState(4000);
  const [dryRun, setDryRun] = useState(false);
  const [copiedGenKey, setCopiedGenKey] = useState(false);
  const [copiedCliCmd, setCopiedCliCmd] = useState(false);
  const [gwViewTab, setGwViewTab] = useState<"active" | "archived">("active");
  const [showAllModelPills, setShowAllModelPills] = useState<Record<string, boolean>>({});
  const [showMaskedCurl, setShowMaskedCurl] = useState<Record<string, boolean>>({});
  const [openMenuGwId, setOpenMenuGwId] = useState<string | null>(null);
  const [editingUpstreamGwId, setEditingUpstreamGwId] = useState<string | null>(null);
  const [openConsoleGuideGwId, setOpenConsoleGuideGwId] = useState<string | null>(null);
  const [draftUpstreamRes, setDraftUpstreamRes] = useState<string[]>([]);
  const [selectedTestModels, setSelectedTestModels] = useState<Record<string, string>>({});
  const [gwTestResults, setGwTestResults] = useState<Record<string, GatewayInferenceTestResult>>({});
  const [gwMaskedCurls, setGwMaskedCurls] = useState<Record<string, string>>({});
  const [deletingGwIds, setDeletingGwIds] = useState<string[]>([]);
  const [pendingDeleteGw, setPendingDeleteGw] = useState<{
    gw: GatewayNode;
    teardownMode: "stop_containers" | "purge_volumes_and_secrets";
    timerId: number;
  } | null>(null);
  const pendingDeleteRef = useRef<{
    gw: GatewayNode;
    teardownMode: "stop_containers" | "purge_volumes_and_secrets";
    timerId: number;
  } | null>(null);

  const hasProvisioningNode = gateways.some((g) => g.action === "provisioning_async");
  useEffect(() => {
    if (!hasProvisioningNode) return;
    const iv = window.setInterval(() => {
      void onRefreshGateways();
    }, 3000);
    return () => window.clearInterval(iv);
  }, [hasProvisioningNode, onRefreshGateways]);

  const commitGatewayDeleteNow = async (
    nodeId: string,
    teardownMode: "stop_containers" | "purge_volumes_and_secrets" = "stop_containers"
  ) => {
    try {
      await apiFetch(`/api/v1/gateways/${nodeId}?teardown_mode=${teardownMode}`, { method: "DELETE" });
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
        void apiFetch(
          `/api/v1/gateways/${pendingDeleteRef.current.gw.id}?teardown_mode=${pendingDeleteRef.current.teardownMode}`,
          { method: "DELETE" }
        ).catch(() => null);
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
  const [pendingSyncCopyGw, setPendingSyncCopyGw] = useState<{ label: string; text: string } | null>(null);
  const [lastReport, setLastReport] = useState<Record<string, unknown> | null>(null);

  const performBlindCopyGw = async (rawText: string, successNotice: string, shortLabel: string) => {
    if (!rawText) {
      throw new Error("当前节点暂无可复制的密钥，请确认已完成部署或配置 Admin Key");
    }
    const ok = await copyTextSafely(rawText);
    if (ok) {
      setPendingSyncCopyGw(null);
      setProbeMsg(successNotice);
    } else {
      setPendingSyncCopyGw({ label: shortLabel, text: rawText });
      setProbeMsg(`浏览器限制异步写入剪贴板（HTTP 非加密域名常见），请点击下方「一键确认写入剪贴板」按钮。`);
    }
  };

  // GET /credentials is read-only (no implicit self-heal). Password calibration is an explicit admin action.
  const reconcileGatewayRootPassword = async (gw: GatewayNode) => {
    const force = window.confirm(
      `校准 ${gw.name} 网页登录密码：\n\n「确定」= 强制重置为 Foundry Guard 记录的密码（会覆盖你在网关后台手动改过的密码）\n「取消」= 仅校验，不强制覆盖`
    );
    try {
      const res = await apiFetch<{ status?: string; message?: string; verified?: boolean; changed?: boolean }>(
        `/api/v1/gateways/${gw.id}/reconcile-root-password`,
        { method: "POST", body: JSON.stringify({ force }) }
      );
      setProbeMsg(
        `已校准 ${gw.name} 网页登录密码：${res.message || res.status || (res.verified ? "已与容器登录态对齐" : "已完成")}${
          res.changed ? "（已重置）" : ""
        }`
      );
    } catch (e) {
      const msg = (e as Error).message || "";
      setProbeMsg(
        /501|not implemented|not supported|未实现|不支持/i.test(msg) ? "当前服务端版本暂不支持校准登录密码。" : `校准 ${gw.name} 登录密码失败：${msg}`
      );
    }
  };

  const copyGatewayWebLoginPassword = async (gw: GatewayNode) => {
    const cred = await apiFetch<{
      admin_key: string;
      admin_key_masked?: string;
      newapi_root_password?: string;
      web_login_username?: string;
      web_login_password?: string;
      web_login_password_masked?: string;
      web_login_password_verified?: boolean;
    }>(`/api/v1/gateways/${gw.id}/credentials`);

    const loginPw =
      cred.web_login_password ||
      (gw.engine === "litellm" ? cred.admin_key : cred.newapi_root_password || "");

    if (!loginPw) {
      setProbeMsg(
        gw.engine === "newapi"
          ? `未读取到 ${gw.name} 的初始 root 网页密码（若曾在 NewAPI 内手动改密请用新密码；注意接口令牌 sk-fg- 并非网页密码）。`
          : `当前 ${gw.name} 尚未配置可用的后台 Master Key。`
      );
      return;
    }

    if (gw.engine === "litellm") {
      await performBlindCopyGw(
        loginPw,
        `已盲复制 ${gw.name} 后台登录密码（用户名 admin · Master Key ${cred.web_login_password_masked || cred.admin_key_masked || "sk-fg-••••"}）至剪贴板。`,
        "LiteLLM 后台登录密码"
      );
    } else {
      const verTag = cred.web_login_password_verified
        ? " · 已实测与容器登录态对齐"
        : " · 若曾手动改密请以新密码为准";
      await performBlindCopyGw(
        loginPw,
        `已盲复制 NewAPI 后台登录密码（用户名 root${verTag}）至剪贴板。`,
        "NewAPI root 登录密码"
      );
    }
  };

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
    upstream_resource_name: deploySelectedRes.length === 1 ? deploySelectedRes[0] : "",
    upstream_resource_names: deploySelectedRes,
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
      setCopiedGenKey(false);
      await onRefreshGateways();
      if (!dryRun) setShowDeployForm(false);
    } catch (err) {
      const msg = (err as Error).message || "";
      if (msg.toLowerCase().includes("failed to fetch") || msg.toLowerCase().includes("network")) {
        await new Promise((r) => window.setTimeout(r, 1500));
        await onRefreshGateways();
        setProbeMsg("网关容器正在后台自动拉取与注入模型（公网瞬断已重连恢复），请观察下方卡片变绿。");
        return;
      }
      throw err;
    }
  };

  const pollRemoteLogs = async () => {
    const res = await apiFetch<{ polled_nodes?: number; total_ingested?: number }>("/api/v1/gateways/poll", {
      method: "POST",
    });
    setProbeMsg(`已完成 ${res.polled_nodes ?? 0} 个网关日志轮询，新归集 ${res.total_ingested ?? 0} 条调用入账。`);
    await onRefreshGateways();
  };

  const scheduleGatewayDelete = (
    gw: GatewayNode,
    teardownMode: "stop_containers" | "purge_volumes_and_secrets"
  ) => {
    setOpenMenuGwId(null);
    if (pendingDeleteGw) {
      window.clearTimeout(pendingDeleteGw.timerId);
      void commitGatewayDeleteNow(pendingDeleteGw.gw.id, pendingDeleteGw.teardownMode);
    }
    setDeletingGwIds((prev) => (prev.includes(gw.id) ? prev : [...prev, gw.id]));
    const timerId = window.setTimeout(() => {
      setPendingDeleteGw((cur) => (cur?.gw.id === gw.id ? null : cur));
      void commitGatewayDeleteNow(gw.id, teardownMode);
    }, 3200);
    setPendingDeleteGw({ gw, teardownMode, timerId });
  };

  const sanitizedReportJson = lastReport
    ? (() => {
        const clone = { ...lastReport };
        if ("generated_admin_key" in clone) {
          delete clone.generated_admin_key;
        }
        return JSON.stringify(clone, null, 2);
      })()
    : "";

  const standaloneCliCmd = `./packages/bootstrap/bootstrap-gateway.sh --engine ${engine} --mode auto`;

  return (
    <div className="space-y-4">
      {/* Compact Header Toolbar: Segmented View + 1-Click Deploy Drawer Toggle */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <ModuleGuideBanner
            storageKey="gateways_bootstrap"
            title="LiteLLM / NewAPI 幂等代理中心"
            summary="自动探测存量实例并注入 Foundry 模型；所有密钥全程掩码盲复制，零明文上屏"
            steps={[
              { label: "① 自动探测与免密桥接", detail: "存量网关自动跳过重装；默认经 :8787 托管身份长效桥接，彻底消除 60m Token 过期断流。" },
              { label: "② 零明文盲复制", detail: "界面仅展示掩码指纹，点击「复制调用 curl」在内存直接写入剪贴板，防截屏泄密。" },
              { label: "③ 全生命周期轮换与销毁", detail: "卡片右侧「⋯」支持一键热轮换网关密钥，或连同本地容器与磁盘密钥彻底销毁。" },
            ]}
          />

          <div className="inline-flex rounded-2xl border border-black/[0.06] bg-white p-1 text-[12px] shadow-2xs">
            <button
              type="button"
              onClick={() => setGwViewTab("active")}
              className={`rounded-xl px-3.5 py-1.5 font-medium transition ${
                gwViewTab === "active" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
              }`}
            >
              在线纳管 ({gateways.length})
            </button>
            <button
              type="button"
              onClick={() => setGwViewTab("archived")}
              className={`rounded-xl px-3.5 py-1.5 font-medium transition ${
                gwViewTab === "archived" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
              }`}
            >
              已归档 ({archivedGateways.length})
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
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
                label="归档预演/离线节点"
                busyLabel="归档中..."
                doneLabel="已归档"
                onClick={async () => {
                  const res = await apiFetch<{ archived_count: number }>("/api/v1/gateways/archive-unreachable", {
                    method: "POST",
                  });
                  setProbeMsg(`已将 ${res.archived_count} 个预演或未就绪网关移入归档视图。`);
                  await onRefreshGateways();
                }}
              />
            )}
          <ActionButton
            size="sm"
            variant="secondary"
            label="同步网关日志"
            busyLabel="拉取中..."
            doneLabel="已同步"
            icon={<RefreshCw className="h-3 w-3" />}
            onClick={pollRemoteLogs}
          />
          <button
            type="button"
            onClick={() => setShowDeployForm((v) => !v)}
            className={`inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-[12px] font-medium transition ${
              showDeployForm
                ? "bg-[#1D1D1F] text-white"
                : "bg-[#0071E3] text-white hover:bg-[#0077ED] shadow-xs"
            }`}
          >
            {showDeployForm ? <ChevronUp className="h-3.5 w-3.5" /> : <Plus className="h-3.5 w-3.5" />}
            <span>{showDeployForm ? "收起部署面板" : "部署 / 纳管新网关"}</span>
          </button>
        </div>
      </div>

      {/* Collapsible Minimalist Provisioning Panel (3 Core Choices + Folded Advanced Network Knobs) */}
      {showDeployForm && (
        <div className="apple-card p-5 space-y-4 border border-[#0071E3]/20">
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            <div>
              <label className="block text-[11px] font-medium text-[#515154] mb-1.5">① 选择网关引擎</label>
              <div className="grid grid-cols-2 gap-1.5 rounded-xl bg-[#F5F5F7] p-1 text-[12px]">
                <button
                  type="button"
                  onClick={() => {
                    setEngine("litellm");
                    setPort(4000);
                  }}
                  className={`rounded-lg py-1.5 font-medium transition ${
                    engine === "litellm" ? "bg-white shadow-xs text-[#1D1D1F]" : "text-[#86868B]"
                  }`}
                >
                  LiteLLM (:4000)
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setEngine("newapi");
                    setPort(3000);
                  }}
                  className={`rounded-lg py-1.5 font-medium transition ${
                    engine === "newapi" ? "bg-white shadow-xs text-[#1D1D1F]" : "text-[#86868B]"
                  }`}
                >
                  NewAPI (:3000)
                </button>
              </div>
            </div>

            <div>
              <label className="block text-[11px] font-medium text-[#515154] mb-1.5">② 部署或纳管方式</label>
              <div className="grid grid-cols-3 gap-1 rounded-xl bg-[#F5F5F7] p-1 text-[12px]">
                <button
                  type="button"
                  onClick={() => {
                    setTargetType("local");
                    if (fgBridgeUrl.includes("10.0.1.")) setFgBridgeUrl("http://host.docker.internal:8787/v1");
                  }}
                  className={`rounded-lg py-1.5 font-medium transition ${
                    targetType === "local" ? "bg-white shadow-xs text-[#1D1D1F]" : "text-[#86868B]"
                  }`}
                >
                  本机部署
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setTargetType("ssh");
                    if (fgBridgeUrl.includes("host.docker.internal")) setFgBridgeUrl("http://10.0.1.5:8787/v1");
                  }}
                  className={`rounded-lg py-1.5 font-medium transition ${
                    targetType === "ssh" ? "bg-white shadow-xs text-[#1D1D1F]" : "text-[#86868B]"
                  }`}
                >
                  远端 SSH
                </button>
                <button
                  type="button"
                  onClick={() => setTargetType("external_url")}
                  className={`rounded-lg py-1.5 font-medium transition ${
                    targetType === "external_url" ? "bg-white shadow-xs text-[#1D1D1F]" : "text-[#86868B]"
                  }`}
                >
                  已有 URL
                </button>
              </div>
            </div>

            <div>
              <label className="block text-[11px] font-medium text-[#515154] mb-1.5">
                ③ 上游 Foundry 资源路由池
                <HelpTip
                  term="多资源聚合与免密路由策略"
                  what="默认自动聚合当前勾选订阅下的全部 Foundry 资源：经 :8787/res/{resource}/v1 托管身份免密桥接，在 NewAPI 按容量权重分渠道、在 LiteLLM 多后端负载均衡并在 429 时自动故障转移。"
                />
              </label>
              <div className="space-y-1.5">
                <div className="grid grid-cols-2 gap-1 rounded-xl bg-[#F5F5F7] p-1 text-[12px]">
                  <button
                    type="button"
                    onClick={() => setDeploySelectedRes([])}
                    className={`rounded-lg py-1.5 font-medium transition ${
                      deploySelectedRes.length === 0 ? "bg-white shadow-xs text-[#1D1D1F]" : "text-[#86868B]"
                    }`}
                  >
                    🌐 自动聚合全部资源
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      const nonEmpty = resources.filter((r) => !r.is_classic_empty_openai);
                      if (deploySelectedRes.length === 0 && nonEmpty.length > 0) {
                        setDeploySelectedRes([nonEmpty[0].name]);
                      }
                    }}
                    className={`rounded-lg py-1.5 font-medium transition ${
                      deploySelectedRes.length > 0 ? "bg-white shadow-xs text-[#1D1D1F]" : "text-[#86868B]"
                    }`}
                  >
                    🎯 指定 1~N 个资源
                  </button>
                </div>
                {deploySelectedRes.length > 0 && (
                  <div className="flex flex-wrap gap-1.5 pt-0.5">
                    {resources
                      .filter((r) => !r.is_classic_empty_openai)
                      .map((r) => {
                        const checked = deploySelectedRes.includes(r.name);
                        return (
                          <label
                            key={r.id}
                            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-mono-tabular cursor-pointer transition ${
                              checked
                                ? "border-[#0071E3] bg-[#0071E3]/10 text-[#0071E3] font-semibold"
                                : "border-black/10 bg-white text-[#515154]"
                            }`}
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => {
                                setDeploySelectedRes((prev) =>
                                  prev.includes(r.name) ? prev.filter((x) => x !== r.name) : [...prev, r.name]
                                );
                              }}
                              className="h-3 w-3 accent-[#0071E3]"
                            />
                            <span>{r.name} ({r.region})</span>
                          </label>
                        );
                      })}
                  </div>
                )}
              </div>
            </div>
          </div>

          {targetType === "external_url" && (
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">远端网关访问地址</label>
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

          {/* Progressive Disclosure for Low-Frequency Infra Knobs */}
          <div className="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-black/[0.05]">
            <button
              type="button"
              onClick={() => setShowAdvancedOpts((v) => !v)}
              className="inline-flex items-center gap-1.5 text-[12px] font-medium text-[#515154] hover:text-[#1D1D1F]"
            >
              <Settings2 className="h-3.5 w-3.5 text-[#0071E3]" />
              <span>{showAdvancedOpts ? "收起高级网络与预演选项 ▴" : "高级网络、端口与预演选项 (已自动优化默认值) ▾"}</span>
            </button>

            <div className="flex flex-wrap items-center gap-2">
              <ActionButton
                variant="secondary"
                size="sm"
                label="预览生成清单"
                busyLabel="生成中..."
                doneLabel="已预览"
                icon={<Eye className="h-3.5 w-3.5" />}
                onClick={runPreviewManifests}
              />
              <ActionButton
                size="sm"
                label={dryRun ? "仅生成预演清单" : `一键部署 ${engine.toUpperCase()} 并注入模型`}
                busyLabel={dryRun ? "生成中..." : "后台拉起容器与注入中..."}
                doneLabel="已提交装配"
                onClick={runBootstrap}
              />
            </div>
          </div>

          {showAdvancedOpts && (
            <div className="rounded-2xl bg-[#F5F5F7]/70 p-4 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 text-[12px]">
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">监听端口 & 执行策略</label>
                <div className="flex gap-2">
                  <input
                    type="number"
                    value={port}
                    onChange={(e) => setPort(Number(e.target.value))}
                    className="w-24 rounded-xl border border-black/10 bg-white px-2.5 py-1.5 font-mono-tabular text-[12px]"
                  />
                  <select
                    value={mode}
                    onChange={(e) => setMode(e.target.value as "auto" | "check-only" | "provision")}
                    className="flex-1 rounded-xl border border-black/10 bg-white px-2.5 py-1.5 text-[12px]"
                  >
                    <option value="auto">Auto (存在即跳过)</option>
                    <option value="check-only">仅嗅探环境</option>
                    <option value="provision">标准构建与同步</option>
                  </select>
                </div>
              </div>

              {targetType !== "external_url" && (
                <div>
                  <label className="block text-[11px] text-[#86868B] mb-1">监听网卡策略 (防绕过 UFW)</label>
                  <select
                    value={bindHost}
                    onChange={(e) => setBindHost(e.target.value as "127.0.0.1" | "0.0.0.0")}
                    className="w-full rounded-xl border border-black/10 bg-white px-2.5 py-1.5 text-[12px]"
                  >
                    <option value="127.0.0.1">仅本机 / SSH 隧道 (127.0.0.1 · 推荐)</option>
                    <option value="0.0.0.0">开放局域网 / 公网 (0.0.0.0 · 需配 NSG)</option>
                  </select>
                </div>
              )}

              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">上游鉴权接通模式</label>
                <select
                  value={upstreamMode}
                  onChange={(e) => setUpstreamMode(e.target.value as "fg_bridge" | "azure_direct")}
                  className="w-full rounded-xl border border-black/10 bg-white px-2.5 py-1.5 text-[12px]"
                >
                  <option value="fg_bridge">Foundry Guard 免密桥接 (:8787/v1 · 推荐)</option>
                  <option value="azure_direct">直连 Azure (后台 36m 热推令牌)</option>
                </select>
              </div>

              {upstreamMode === "fg_bridge" && (
                <div>
                  <label className="block text-[11px] text-[#86868B] mb-1">容器回连桥接地址</label>
                  <input
                    autoComplete="off"
                    spellCheck={false}
                    value={fgBridgeUrl}
                    onChange={(e) => setFgBridgeUrl(e.target.value)}
                    className="w-full rounded-xl border border-black/10 bg-white px-2.5 py-1.5 font-mono-tabular text-[12px]"
                  />
                </div>
              )}

              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">自定义 Admin Key (留空自动生成并加密托管)</label>
                <MaskedSecretInput
                  value={adminKey}
                  onChange={setAdminKey}
                  placeholder="留空自动生成 sk-fg-..."
                  ariaLabel="Gateway Admin Key"
                  className="rounded-xl border border-black/10 bg-white px-2.5 py-1.5 text-[12px]"
                />
              </div>

              {targetType !== "external_url" && (
                <div className="space-y-1.5">
                  <label className="block text-[11px] text-[#86868B]">私有镜像源 / 预演模式</label>
                  <input
                    autoComplete="off"
                    spellCheck={false}
                    value={imageRegistry}
                    onChange={(e) => setImageRegistry(e.target.value)}
                    placeholder="私有镜像前缀 (公网留空)"
                    className="w-full rounded-xl border border-black/10 bg-white px-2.5 py-1.5 font-mono-tabular text-[12px]"
                  />
                  {engine === "litellm" && (
                    <input
                      autoComplete="off"
                      spellCheck={false}
                      value={callbackBase}
                      onChange={(e) => setCallbackBase(e.target.value)}
                      placeholder="Webhook 回调地址 (可留空自动 Pull)"
                      className="w-full rounded-xl border border-black/10 bg-white px-2.5 py-1.5 font-mono-tabular text-[12px]"
                    />
                  )}
                  <label className="inline-flex items-center gap-1.5 text-[12px] text-[#515154] pt-0.5">
                    <input type="checkbox" checked={dryRun} onChange={(e) => setDryRun(e.target.checked)} />
                    安全预演模式（仅生成配置，不启动容器）
                  </label>
                </div>
              )}
            </div>
          )}

          {previewData && (
            <div className="rounded-2xl border border-black/10 bg-[#1D1D1F] p-4 text-white space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                <span className="font-semibold text-emerald-400">
                  配置预演（零落库副作用 · 自动注入 {previewData.discovered_models.length} 个模型 · 零内联明文密钥）
                </span>
                <div className="flex items-center gap-1.5">
                  <div className="inline-flex rounded-lg bg-white/10 p-0.5">
                    <button
                      type="button"
                      onClick={() => setPreviewTab("config")}
                      className={`rounded-md px-2.5 py-0.5 ${
                        previewTab === "config" ? "bg-white text-[#1D1D1F] font-semibold" : "text-white/80"
                      }`}
                    >
                      {engine === "litellm" ? "litellm_config.yaml" : "NewAPI Channel"}
                    </button>
                    <button
                      type="button"
                      onClick={() => setPreviewTab("compose")}
                      className={`rounded-md px-2.5 py-0.5 ${
                        previewTab === "compose" ? "bg-white text-[#1D1D1F] font-semibold" : "text-white/80"
                      }`}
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
              <pre className="max-h-52 overflow-auto text-[11px] font-mono-tabular text-white/90">
                {previewTab === "compose"
                  ? previewData.docker_compose_yaml
                  : engine === "litellm"
                  ? previewData.litellm_config_yaml
                  : JSON.stringify(previewData.newapi_channel_json, null, 2)}
              </pre>
            </div>
          )}
        </div>
      )}

      {/* Masked Feedback Banners (Zero Plaintext Secrets Rendered in DOM!) */}
      {probeMsg && (
        <div className="rounded-2xl bg-emerald-50 border border-emerald-500/20 px-4 py-2.5 text-[12px] text-emerald-950 flex flex-wrap items-center justify-between gap-2">
          <span>{probeMsg}</span>
          <div className="flex items-center gap-2 shrink-0">
            {pendingSyncCopyGw && (
              <button
                type="button"
                onClick={async () => {
                  const ok = await copyTextSafely(pendingSyncCopyGw.text);
                  if (ok) {
                    setProbeMsg(`✓ 已将 ${pendingSyncCopyGw.label} 写入系统剪贴板（零明文上屏）。`);
                    setPendingSyncCopyGw(null);
                  }
                }}
                className="inline-flex items-center gap-1 rounded-full bg-[#1D1D1F] px-3 py-1 text-[11px] font-medium text-white"
              >
                <Copy className="h-3 w-3" /> 一键确认写入剪贴板 ({pendingSyncCopyGw.label})
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                setProbeMsg(null);
                setPendingSyncCopyGw(null);
              }}
              className="rounded-full px-2 py-0.5 text-[11px] text-emerald-900 hover:bg-emerald-500/15"
            >
              关闭 ×
            </button>
          </div>
        </div>
      )}

      {typeof lastReport?.generated_admin_key === "string" && lastReport.generated_admin_key && (
        <div className="rounded-2xl border border-emerald-500/25 bg-emerald-50/75 px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-[12px]">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold text-emerald-950">
              {lastReport.admin_key_source === "reused_existing"
                ? "✓ 已幂等复用加密托管的网关主密钥："
                : "✓ 已自动生成并信封加密托管网关主密钥："}
            </span>
            <code className="rounded-lg bg-white px-2.5 py-0.5 font-mono-tabular text-[#1D1D1F] border border-black/10">
              {String(lastReport.generated_admin_key_masked || "sk-fg-••••••••")}
            </code>
            <span className="text-[11px] text-emerald-800">(防截屏泄密已掩码)</span>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={async () => {
                if (await copyTextSafely(String(lastReport.generated_admin_key))) setCopiedGenKey(true);
              }}
              className="inline-flex items-center gap-1 rounded-full bg-[#1D1D1F] px-3 py-1 text-[11px] font-medium text-white"
            >
              {copiedGenKey ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
              {copiedGenKey ? "已盲复制主密钥" : "盲复制 Admin Key"}
            </button>
            <button
              type="button"
              onClick={() => setLastReport(null)}
              className="rounded-full px-2.5 py-1 text-[11px] text-[#515154] hover:bg-black/5"
            >
              收起回执 ×
            </button>
          </div>
        </div>
      )}

      {lastReport && !lastReport.generated_admin_key && (
        <div className="rounded-2xl border border-black/[0.07] bg-white px-4 py-3 text-[12px] flex items-center justify-between gap-2">
          <span className="font-mono-tabular text-[#515154] truncate">{sanitizedReportJson}</span>
          <button
            type="button"
            onClick={() => setLastReport(null)}
            className="shrink-0 rounded-full bg-[#F5F5F7] px-2.5 py-1 text-[11px] text-[#515154]"
          >
            收起回执 ×
          </button>
        </div>
      )}

      {/* Full-Width 2-Row Apple Atomic Gateway Cards (Zero 80px Flex Squeeze & Zero Duplicate Model Lists!) */}
      <div className="space-y-3">
        {(() => {
          const visibleList = (gwViewTab === "active" ? gateways : archivedGateways).filter(
            (g) => !deletingGwIds.includes(g.id)
          );
          if (visibleList.length === 0) {
            return (
              <div className="apple-card p-8 text-center text-[13px] text-[#86868B]">
                {gwViewTab === "active"
                  ? "当前尚未纳管活跃外部网关。点击右上角「部署 / 纳管新网关」即可一键装配 LiteLLM 或 NewAPI。"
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
            const showAllPills = Boolean(showAllModelPills[gw.id]);
            const displayedModels = showAllPills ? boundModels : boundModels.slice(0, 8);
            const testRes = gwTestResults[gw.id];
            const menuOpen = openMenuGwId === gw.id;
            const pollOk =
              !isDryRunNode &&
              !isProvisioning &&
              !isFailedNode &&
              (!gw.last_poll_status || gw.last_poll_status === "ok" || gw.last_poll_status === "ready");

            return (
              <div key={gw.id} className="apple-card p-4 sm:p-5 space-y-3">
                {/* Row 1: Identity & Status (Left) + 2 Primary Actions & Overflow Menu (Right) */}
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="min-w-[240px] flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className={`h-2.5 w-2.5 rounded-full shrink-0 ${
                          isProvisioning ? "bg-[#0071E3] animate-pulse" : pollOk ? "bg-emerald-500" : "bg-amber-500"
                        }`}
                      />
                      <span className="text-[15px] font-semibold text-[#1D1D1F]">{gw.name}</span>
                      <span
                        className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium border ${
                          isProvisioning
                            ? "bg-[#0071E3]/10 text-[#0071E3] border-[#0071E3]/20"
                            : isFailedNode
                            ? "bg-red-50 text-red-700 border-red-500/20"
                            : isDryRunNode
                            ? "bg-amber-50 text-amber-800 border-amber-500/20"
                            : "bg-emerald-500/10 text-emerald-800 border-emerald-500/20"
                        }`}
                      >
                        {isProvisioning
                          ? "⏳ 正在后台拉起容器..."
                          : isDryRunNode
                          ? "预演清单 (未启动容器)"
                          : isFailedNode
                          ? "⚠ 部署异常"
                          : gw.skipped_install
                          ? "✓ 存量无损纳管"
                          : "✓ 容器在线"}
                      </span>
                      {(() => {
                        const upList = gw.upstream_resources || (gw.upstream_resource_name ? [gw.upstream_resource_name] : []);
                        const isAutoAll = gw.is_auto_all_resources ?? upList.length === 0;
                        const pillLabel = isAutoAll
                          ? "上游: 🌐 自动聚合全部资源 ▾"
                          : upList.length === 1
                          ? `上游: ${upList[0]} ▾`
                          : `上游: 已选 ${upList.length} 个资源 ▾`;
                        return (
                          <button
                            type="button"
                            onClick={() => {
                              if (editingUpstreamGwId === gw.id) {
                                setEditingUpstreamGwId(null);
                              } else {
                                setDraftUpstreamRes(upList);
                                setEditingUpstreamGwId(gw.id);
                              }
                            }}
                            title="点击热切换或勾选多个上游 Azure Foundry 资源（无需重建容器）"
                            className={`rounded-full border px-2.5 py-0.5 text-[11px] font-mono-tabular transition ${
                              editingUpstreamGwId === gw.id
                                ? "border-[#0071E3] bg-[#0071E3] text-white font-semibold"
                                : isAutoAll
                                ? "border-indigo-500/25 bg-indigo-50/70 text-indigo-900 hover:border-indigo-500/50"
                                : "border-black/10 bg-[#F5F5F7] text-[#515154] hover:border-[#0071E3]/40 hover:text-[#1D1D1F]"
                            }`}
                          >
                            {pillLabel}
                          </button>
                        );
                      })()}
                      {!isDryRunNode && !isProvisioning && (
                        <button
                          type="button"
                          onClick={() =>
                            setOpenConsoleGuideGwId((cur) => (cur === gw.id ? null : gw.id))
                          }
                          title="查看如何打开并登录 NewAPI / LiteLLM 原生管理后台（含免开公网端口安全隧道）"
                          className={`rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition ${
                            openConsoleGuideGwId === gw.id
                              ? "border-[#1D1D1F] bg-[#1D1D1F] text-white"
                              : "border-black/10 bg-white text-[#515154] hover:border-black/25 hover:text-[#1D1D1F]"
                          }`}
                        >
                          ↗ 原生后台
                        </button>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[12px] font-mono-tabular text-[#86868B]">
                      <span>{gw.endpoint}</span>
                      <span>
                        ·{" "}
                        {gw.synced_models_count > 0
                          ? `已同步 ${gw.synced_models_count} 个模型`
                          : `可同步 ${boundModels.length} 个模型`}
                      </span>
                      <span>· 已归集 {gw.ingested_count ?? 0} 条日志</span>
                      <span>
                        ·{" "}
                        {gw.upstream_mode === "azure_direct"
                          ? "直连热推令牌"
                          : `:${(gw.fg_bridge_url || "").match(/:(\d+)\//)?.[1] || window.location.port || "8787"} 免密桥接`}
                      </span>
                    </div>
                  </div>

                  {/* Strictly 2 Primary Buttons + `⋯` Menu — Never Crushes Left Column! */}
                  <div className="flex flex-wrap items-center gap-2 shrink-0">
                    {gwViewTab === "active" && isDryRunNode && gw.target_type === "local" && (
                      <ActionButton
                        size="sm"
                        variant="blue"
                        label="▶ 立即拉起容器"
                        busyLabel="启动中..."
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
                              upstream_resource_name:
                                gw.upstream_resources && gw.upstream_resources.length === 1
                                  ? gw.upstream_resources[0]
                                  : gw.upstream_resource_name || "",
                              upstream_resource_names: gw.upstream_resources || [],
                              fg_bridge_url: gw.fg_bridge_url || "http://host.docker.internal:8787/v1",
                              async_provision: true,
                            }),
                          });
                          setProbeMsg(`已在后台启动 ${gw.name} 容器拉取与模型注入，约 1~2 分钟自动就绪。`);
                          await onRefreshGateways();
                        }}
                      />
                    )}

                    {gwViewTab === "active" && !isDryRunNode && !isProvisioning && (
                      <ActionButton
                        size="sm"
                        variant="blue"
                        label={`⚡ 实测 ${activeModelForTest}`}
                        busyLabel="实测中..."
                        doneLabel="实测完成"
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
                            setGwMaskedCurls((prev) => ({ ...prev, [gw.id]: tr.curl_command }));
                          }
                          await onRefreshGateways();
                          if (!tr.ok) {
                            throw new Error(tr.error_detail || `HTTP ${tr.status_code}`);
                          }
                        }}
                      />
                    )}

                    {Boolean(gw.has_admin_key) && !isDryRunNode && !isProvisioning && (
                      <ActionButton
                        size="sm"
                        variant="secondary"
                        label="复制调用 curl"
                        busyLabel="复制中..."
                        doneLabel="已盲复制"
                        icon={<Copy className="h-3 w-3" />}
                        onClick={async () => {
                          const cred = await apiFetch<{
                            inference_api_key: string;
                            inference_api_key_masked?: string;
                            endpoint: string;
                            engine: string;
                          }>(`/api/v1/gateways/${gw.id}/credentials`);
                          if (!cred.inference_api_key) {
                            throw new Error("该网关暂无可用调用密钥");
                          }
                          const rawCurl = `curl -sS ${cred.endpoint}/v1/chat/completions \\\n  -H "Authorization: Bearer ${cred.inference_api_key}" \\\n  -H "Content-Type: application/json" \\\n  -d '{"model":"${activeModelForTest}","messages":[{"role":"user","content":"Ping via ${cred.engine.toUpperCase()}"}]}'`;
                          const maskedCurl = `curl -sS ${cred.endpoint}/v1/chat/completions \\\n  -H "Authorization: Bearer ${cred.inference_api_key_masked || "sk-••••••••"}" \\\n  -H "Content-Type: application/json" \\\n  -d '{"model":"${activeModelForTest}","messages":[{"role":"user","content":"Ping via ${cred.engine.toUpperCase()}"}]}'`;
                          setGwMaskedCurls((prev) => ({ ...prev, [gw.id]: maskedCurl }));
                          await performBlindCopyGw(
                            rawCurl,
                            `已盲复制 ${gw.name} 客户端调用命令至剪贴板（凭证 ${cred.inference_api_key_masked || "已掩码"} 未上屏）。`,
                            `${gw.name} 调用 curl`
                          );
                        }}
                      />
                    )}

                    {gwViewTab === "archived" && (
                      <button
                        type="button"
                        onClick={async () => {
                          await apiFetch(`/api/v1/gateways/${gw.id}/unarchive`, { method: "POST" });
                          await onRefreshGateways();
                        }}
                        className="rounded-full border border-[#0071E3]/30 bg-white px-3 py-1.5 text-[12px] font-medium text-[#0071E3] hover:bg-[#0071E3]/10"
                      >
                        恢复纳管
                      </button>
                    )}

                    {/* Apple `⋯` Overflow Action Popover (390px Mobile Viewport-Safe!) */}
                    <div className="relative">
                      <button
                        type="button"
                        aria-label="更多网关操作"
                        onClick={() => setOpenMenuGwId(menuOpen ? null : gw.id)}
                        className="inline-flex h-8 w-8 items-center justify-center rounded-full border border-black/10 bg-white text-[#515154] hover:bg-[#F5F5F7] hover:text-[#1D1D1F]"
                      >
                        <MoreHorizontal className="h-4 w-4" />
                      </button>

                      {menuOpen && (
                        <>
                          <div className="fixed inset-0 z-30" onClick={() => setOpenMenuGwId(null)} />
                          <div className="absolute right-0 top-full z-40 mt-1.5 w-64 max-sm:fixed max-sm:left-4 max-sm:right-4 max-sm:bottom-6 max-sm:top-auto max-sm:w-auto rounded-2xl border border-black/10 bg-white p-1.5 shadow-xl text-[12px] space-y-0.5">
                            {Boolean(gw.has_admin_key) && (
                              <button
                                type="button"
                                onClick={async () => {
                                  setOpenMenuGwId(null);
                                  await copyGatewayWebLoginPassword(gw);
                                }}
                                className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-[#1D1D1F] hover:bg-[#F5F5F7]"
                              >
                                <KeyRound className="h-3.5 w-3.5 shrink-0 text-[#0071E3]" />{" "}
                                {gw.engine === "litellm" ? "盲复制后台登录密码 (Master Key)" : "盲复制 root 网页登录密码"}
                              </button>
                            )}

                            {Boolean(gw.has_admin_key) && gw.engine === "newapi" && !isDryRunNode && (
                              <button
                                type="button"
                                onClick={async () => {
                                  setOpenMenuGwId(null);
                                  await reconcileGatewayRootPassword(gw);
                                }}
                                className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-[#1D1D1F] hover:bg-[#F5F5F7]"
                              >
                                <RotateCw className="h-3.5 w-3.5 shrink-0 text-[#0071E3]" /> 校准登录密码
                              </button>
                            )}

                            {Boolean(gw.has_admin_key) && gw.engine === "newapi" && (
                              <button
                                type="button"
                                onClick={async () => {
                                  setOpenMenuGwId(null);
                                  const cred = await apiFetch<{
                                    admin_key: string;
                                    admin_key_masked?: string;
                                  }>(`/api/v1/gateways/${gw.id}/credentials`);
                                  await performBlindCopyGw(
                                    cred.admin_key,
                                    `已盲复制 ${gw.name} 系统 API 令牌 (${cred.admin_key_masked || "sk-fg-••••"}) — 仅供 API Header 调用，不可作为网页登录密码。`,
                                    "NewAPI 系统 API 令牌"
                                  );
                                }}
                                className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-[#515154] hover:bg-[#F5F5F7]"
                              >
                                <Settings2 className="h-3.5 w-3.5 shrink-0 text-[#86868B]" /> 复制系统 API 令牌 (非登录密码)
                              </button>
                            )}

                            {gwViewTab === "active" && !isDryRunNode && (
                              <button
                                type="button"
                                onClick={async () => {
                                  setOpenMenuGwId(null);
                                  const rot = await apiFetch<{
                                    inference_api_key_masked: string;
                                    bridge_key_masked: string;
                                  }>(`/api/v1/gateways/${gw.id}/rotate-keys`, {
                                    method: "POST",
                                    body: JSON.stringify({
                                      rotate_bridge_key: true,
                                      rotate_client_key: true,
                                      rotate_admin_key: false,
                                      grace_hours: 0,
                                    }),
                                  });
                                  setProbeMsg(
                                    `已完成 ${gw.name} 客户端调用 Key (${rot.inference_api_key_masked}) 与上游桥接键无感热轮换（旧客户端令牌立即作废）。`
                                  );
                                  await onRefreshGateways();
                                }}
                                className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-[#1D1D1F] hover:bg-[#F5F5F7]"
                              >
                                <RotateCw className="h-3.5 w-3.5 text-emerald-600" /> 热轮换客户端 & 桥接密钥
                              </button>
                            )}

                            {gwViewTab === "active" && !isDryRunNode && gw.target_type === "local" && (
                              <button
                                type="button"
                                onClick={async () => {
                                  setOpenMenuGwId(null);
                                  const rot = await apiFetch<{ admin_key_masked: string }>(
                                    `/api/v1/gateways/${gw.id}/rotate-keys`,
                                    {
                                      method: "POST",
                                      body: JSON.stringify({
                                        rotate_bridge_key: true,
                                        rotate_client_key: true,
                                        rotate_admin_key: true,
                                        grace_hours: 0,
                                      }),
                                    }
                                  );
                                  setProbeMsg(
                                    `已完成 ${gw.name} 全量密钥重签（${gw.engine === "litellm" ? "Master Key" : "系统 API 令牌"} → ${rot.admin_key_masked}）。`
                                  );
                                  await onRefreshGateways();
                                }}
                                className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-amber-900 hover:bg-amber-50"
                              >
                                <ShieldCheck className="h-3.5 w-3.5 shrink-0 text-amber-600" />{" "}
                                {gw.engine === "litellm" ? "深度重签含 Master Key" : "深度重签含系统 API 令牌"}
                              </button>
                            )}

                            {gwViewTab === "active" && !isDryRunNode && !isProvisioning && (
                              <button
                                type="button"
                                onClick={async () => {
                                  setOpenMenuGwId(null);
                                  const sr = await apiFetch<{ status: string; pushed_models: number }>(
                                    `/api/v1/gateways/${gw.id}/sync-channels`,
                                    { method: "POST" }
                                  );
                                  setProbeMsg(`${gw.name} 模型渠道已重新同步: ${sr.status} (${sr.pushed_models} 个模型)`);
                                  await onRefreshGateways();
                                }}
                                className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-[#1D1D1F] hover:bg-[#F5F5F7]"
                              >
                                <RefreshCw className="h-3.5 w-3.5 text-[#515154]" /> 重新同步上游模型渠道
                              </button>
                            )}

                            {gwViewTab === "active" && (
                              <button
                                type="button"
                                onClick={async () => {
                                  setOpenMenuGwId(null);
                                  await apiFetch(`/api/v1/gateways/${gw.id}/archive`, { method: "POST" });
                                  await onRefreshGateways();
                                }}
                                className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-[#515154] hover:bg-[#F5F5F7]"
                              >
                                归档隐藏该节点
                              </button>
                            )}

                            <div className="my-1 border-t border-black/[0.06]" />

                            <button
                              type="button"
                              onClick={() => scheduleGatewayDelete(gw, "stop_containers")}
                              className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-red-700 hover:bg-red-50"
                            >
                              <Trash2 className="h-3.5 w-3.5" /> 停止容器并移除节点 (保留卷)
                            </button>

                            {gw.target_type === "local" && (
                              <button
                                type="button"
                                onClick={() => scheduleGatewayDelete(gw, "purge_volumes_and_secrets")}
                                className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left font-medium text-red-800 hover:bg-red-100/70"
                              >
                                <Trash2 className="h-3.5 w-3.5" /> 彻底销毁容器 + 数据卷 + 磁盘密钥
                              </button>
                            )}
                          </div>
                        </>
                      )}
                    </div>
                  </div>
                </div>

                {/* Native Gateway Admin UI Access & Zero-Trust Tunnel Drawer */}
                {openConsoleGuideGwId === gw.id &&
                  (() => {
                    const browserHost =
                      typeof window !== "undefined" && window.location.hostname
                        ? window.location.hostname
                        : "127.0.0.1";
                    const isRemoteBrowser = browserHost !== "127.0.0.1" && browserHost !== "localhost";
                    const isDomainHost = isRemoteBrowser && !/^\d{1,3}(\.\d{1,3}){3}$/.test(browserHost);
                    const hostParts = browserHost.split(".");
                    const rootDomain = hostParts.length >= 2 ? hostParts.slice(-2).join(".") : browserHost;
                    const uiSuffix = gw.engine === "litellm" ? "/ui/" : "/login";
                    const cfSuggestedUrl = `https://${gw.engine}.${rootDomain}${uiSuffix}`;
                    const localTunnelUrl = `http://127.0.0.1:${gw.port}${gw.engine === "litellm" ? "/ui" : ""}`;
                    const directPublicUrl = `http://${browserHost}:${gw.port}${gw.engine === "litellm" ? "/ui" : ""}`;
                    const sshTunnelCmd = `ssh -N -L ${gw.port}:127.0.0.1:${gw.port} root@<服务器IP>`;
                    const sshIpCmd = `ssh -N -L ${gw.port}:127.0.0.1:${gw.port} root@${browserHost}`;
                    const isLocalOnlyBind = !gw.bind_host || gw.bind_host === "127.0.0.1" || gw.bind_host === "localhost";

                    return (
                      <div className="rounded-2xl bg-[#F5F5F7]/90 p-3.5 space-y-2.5 text-[12px]">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="font-semibold text-[#1D1D1F]">
                            {gw.engine === "litellm"
                              ? "访问 LiteLLM 原生管理后台 (/ui)"
                              : "访问 NewAPI 原生管理后台 (渠道 / 令牌 / 系统设置)"}
                          </div>
                          <button
                            type="button"
                            onClick={() => setOpenConsoleGuideGwId(null)}
                            className="rounded-full px-2.5 py-0.5 text-[11px] text-[#515154] hover:bg-black/5"
                          >
                            收起 ×
                          </button>
                        </div>

                        <div className="grid grid-cols-1 gap-2.5 lg:grid-cols-2">
                          <div className="min-w-0 rounded-xl bg-white p-3 space-y-1.5">
                            <div className="text-[11px] font-semibold text-[#1D1D1F]">
                              {isDomainHost ? "1. 安全访问入口（Cloudflare Tunnel / SSH）" : "1. 安全访问入口（本地 SSH 隧道）"}
                            </div>
                            <div className="text-[11px] text-[#515154]">
                              {isDomainHost ? (
                                <>
                                  在 Cloudflare Tunnel 新增域名转发至 <code className="font-mono-tabular">HTTP 127.0.0.1:{gw.port}</code>（
                                  <strong>Path 留空</strong>），即可直接访问{" "}
                                  <a
                                    href={cfSuggestedUrl}
                                    target="_blank"
                                    rel="noreferrer"
                                    className="font-mono-tabular text-[#0071E3] underline break-all"
                                  >
                                    {cfSuggestedUrl}
                                  </a>
                                  ；或用下方 SSH 隧道访问 <code className="font-mono-tabular break-all">{localTunnelUrl}</code>：
                                </>
                              ) : (
                                <>
                                  默认仅监听本机 <code className="font-mono-tabular">127.0.0.1:{gw.port}</code> 防公网爆破；在您自己电脑终端执行下方隧道后访问{" "}
                                  <a
                                    href={localTunnelUrl}
                                    target="_blank"
                                    rel="noreferrer"
                                    className="font-mono-tabular text-[#0071E3] underline break-all"
                                  >
                                    {localTunnelUrl}
                                  </a>
                                  ：
                                </>
                              )}
                            </div>
                            <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
                              <code className="rounded-lg bg-[#F5F5F7] px-2 py-1 text-[11px] font-mono-tabular text-[#1D1D1F] truncate max-w-full">
                                {isDomainHost ? sshTunnelCmd : isRemoteBrowser ? sshIpCmd : localTunnelUrl}
                              </code>
                              <button
                                type="button"
                                onClick={() =>
                                  void performBlindCopyGw(
                                    isDomainHost ? sshTunnelCmd : isRemoteBrowser ? sshIpCmd : localTunnelUrl,
                                    isRemoteBrowser
                                      ? `已复制 SSH 隧道命令，连接后浏览器打开 ${localTunnelUrl}`
                                      : `已复制本机后台地址 ${localTunnelUrl}`,
                                    "后台隧道命令"
                                  )
                                }
                                className="shrink-0 rounded-full bg-[#1D1D1F] px-2.5 py-1 text-[11px] font-medium text-white"
                              >
                                复制隧道命令
                              </button>
                            </div>
                          </div>

                          <div className="min-w-0 rounded-xl bg-white p-3 space-y-1.5">
                            <div className="text-[11px] font-semibold text-[#1D1D1F]">
                              2. 后台登录凭证
                            </div>
                            <div className="text-[11px] text-[#515154]">
                              {gw.engine === "litellm" ? (
                                <>
                                  登录用户名填 <code className="font-mono-tabular font-semibold">admin</code>，密码即{" "}
                                  <strong>Master Key</strong>（复制时自动校准内置管理员会话）。
                                </>
                              ) : (
                                <>
                                  登录用户名填 <code className="font-mono-tabular font-semibold">root</code>，点击下方按钮复制{" "}
                                  <strong>网页登录密码</strong>（登录失败时点「校准登录密码」；注意 <code className="font-mono-tabular">sk-fg-</code> 接口令牌不能登录网页）。
                                </>
                              )}
                              {isLocalOnlyBind && isRemoteBrowser && !isDomainHost && (
                                <span className="block text-[#86868B] mt-0.5">
                                  注：若需直接打开 <span className="font-mono-tabular">{directPublicUrl}</span>，需在高级选项将执行策略选为 provision + 0.0.0.0 并放行安全组。
                                </span>
                              )}
                            </div>
                            <div className="flex flex-wrap items-center gap-2 pt-0.5">
                              {Boolean(gw.has_admin_key) && (
                                <button
                                  type="button"
                                  onClick={() => void copyGatewayWebLoginPassword(gw)}
                                  className="inline-flex items-center gap-1 rounded-full bg-[#0071E3] px-2.5 py-1 text-[11px] font-medium text-white"
                                >
                                  <KeyRound className="h-3 w-3" />{" "}
                                  {gw.engine === "litellm" ? "盲复制后台登录密码 (Master Key)" : "盲复制 root 网页登录密码"}
                                </button>
                              )}
                              {Boolean(gw.has_admin_key) && gw.engine === "newapi" && (
                                <button
                                  type="button"
                                  onClick={() => void reconcileGatewayRootPassword(gw)}
                                  className="inline-flex items-center gap-1 rounded-full border border-[#0071E3]/30 bg-white px-2.5 py-1 text-[11px] font-medium text-[#0071E3]"
                                >
                                  <RotateCw className="h-3 w-3" /> 校准登录密码
                                </button>
                              )}
                              {isDomainHost ? (
                                <a
                                  href={cfSuggestedUrl}
                                  target="_blank"
                                  rel="noreferrer"
                                  className="inline-flex items-center gap-1 rounded-full border border-black/15 bg-white px-2.5 py-1 text-[11px] font-medium text-[#1D1D1F]"
                                >
                                  ↗ 打开 {gw.engine}.{rootDomain}
                                </a>
                              ) : (
                                (!isLocalOnlyBind || !isRemoteBrowser) && (
                                  <a
                                    href={isRemoteBrowser ? directPublicUrl : localTunnelUrl}
                                    target="_blank"
                                    rel="noreferrer"
                                    className="inline-flex items-center gap-1 rounded-full border border-black/15 bg-white px-2.5 py-1 text-[11px] font-medium text-[#1D1D1F]"
                                  >
                                    ↗ 新窗口打开后台
                                  </a>
                                )
                              )}
                            </div>
                          </div>
                        </div>
                      </div>
                    );
                  })()}

                {/* Inline Multi-Resource Hot-Switcher Popover Drawer (Zero Container Rebuild!) */}
                {editingUpstreamGwId === gw.id && (
                  <div className="rounded-2xl border border-[#0071E3]/25 bg-[#F5F5F7]/85 p-3.5 space-y-3 text-[12px]">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <div className="font-semibold text-[#1D1D1F]">
                          切换 {gw.name} 上游 Azure Foundry 资源池（免重启容器 · 秒级热同步渠道）
                        </div>
                        <div className="text-[11px] text-[#515154]">
                          经 `:8787/res/&#123;resource&#125;/v1` 托管身份免密路由：支持单选固定资源、勾选多资源容灾，或自动聚合全部已纳管资源。
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={() => setEditingUpstreamGwId(null)}
                        className="rounded-full px-2.5 py-0.5 text-[11px] text-[#515154] hover:bg-black/5"
                      >
                        收起 ×
                      </button>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={() => setDraftUpstreamRes([])}
                        className={`rounded-full border px-3 py-1 text-[12px] font-medium transition ${
                          draftUpstreamRes.length === 0
                            ? "border-[#1D1D1F] bg-[#1D1D1F] text-white shadow-2xs"
                            : "border-black/12 bg-white text-[#515154] hover:text-[#1D1D1F]"
                        }`}
                      >
                        🌐 自动聚合全部资源 ({resources.filter((r) => !r.is_classic_empty_openai).length} 资源)
                      </button>

                      {resources
                        .filter((r) => !r.is_classic_empty_openai)
                        .map((r) => {
                          const checked = draftUpstreamRes.includes(r.name);
                          return (
                            <label
                              key={r.id}
                              className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] font-mono-tabular cursor-pointer transition ${
                                checked
                                  ? "border-[#0071E3] bg-[#0071E3]/12 text-[#0071E3] font-semibold"
                                  : "border-black/10 bg-white text-[#1D1D1F] hover:border-[#0071E3]/40"
                              }`}
                            >
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={() => {
                                  setDraftUpstreamRes((prev) =>
                                    prev.includes(r.name) ? prev.filter((x) => x !== r.name) : [...prev, r.name]
                                  );
                                }}
                                className="h-3.5 w-3.5 accent-[#0071E3]"
                              />
                              <span>
                                {r.name} ({r.region}
                                {typeof r.deployments_count === "number" ? ` · ${r.deployments_count}模` : ""})
                              </span>
                            </label>
                          );
                        })}
                    </div>

                    <div className="flex items-center justify-between gap-2 pt-1 border-t border-black/[0.06]">
                      <span className="text-[11px] text-[#86868B]">
                        {draftUpstreamRes.length === 0
                          ? "当前模式：自动聚合全部可用资源（NewAPI 按 TPM 权重建多渠道，LiteLLM 同名模型自动负载均衡）"
                          : `当前已勾选 ${draftUpstreamRes.length} 个资源：${draftUpstreamRes.join(" + ")}`}
                      </span>
                      <ActionButton
                        size="sm"
                        variant="blue"
                        label="保存并热同步渠道"
                        busyLabel="热同步中..."
                        doneLabel="已切换"
                        onClick={async () => {
                          const res = await apiFetch<{
                            bound_models_count: number;
                            is_auto_all_resources: boolean;
                            upstream_resources: string[];
                          }>(`/api/v1/gateways/${gw.id}/upstream-resources`, {
                            method: "PATCH",
                            body: JSON.stringify({ upstream_resource_names: draftUpstreamRes }),
                          });
                          setEditingUpstreamGwId(null);
                          setProbeMsg(
                            `已将 ${gw.name} 上游切换为「${
                              res.is_auto_all_resources ? "自动聚合全部资源" : res.upstream_resources.join(", ")
                            }」，并热同步 ${res.bound_models_count} 个去重模型！`
                          );
                          await onRefreshGateways();
                        }}
                      />
                    </div>
                  </div>
                )}

                {/* Row 2: Single-Track Model Pill Selector (Zero Duplicate Model Boxes!) */}
                {boundModels.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5 border-t border-black/[0.05] pt-2.5">
                    <span className="text-[11px] text-[#86868B] mr-0.5">切换实测 / 调用模型：</span>
                    {displayedModels.map((bm) => {
                      const selected = activeModelForTest === bm.deployment_name;
                      const resServing = bm.resources_serving || [bm.resource_name];
                      return (
                        <button
                          key={bm.deployment_name}
                          type="button"
                          onClick={() => setSelectedTestModels((prev) => ({ ...prev, [gw.id]: bm.deployment_name }))}
                          title={`承载资源: ${resServing.join(" + ")} (${bm.capacity_tpm_k}K TPM) · 点击选为实测与 curl 模型`}
                          className={`rounded-full px-2.5 py-0.5 text-[11px] font-mono-tabular border transition ${
                            selected
                              ? "border-[#0071E3] bg-[#0071E3] text-white font-semibold shadow-2xs"
                              : "border-black/10 bg-[#F5F5F7]/70 text-[#1D1D1F] hover:bg-white hover:border-[#0071E3]/40"
                          }`}
                        >
                          {bm.deployment_name}
                          {resServing.length > 1 ? ` ×${resServing.length}` : ""}
                        </button>
                      );
                    })}
                    {boundModels.length > 8 && (
                      <button
                        type="button"
                        onClick={() => setShowAllModelPills((prev) => ({ ...prev, [gw.id]: !showAllPills }))}
                        className="rounded-full px-2.5 py-0.5 text-[11px] font-medium text-[#0071E3] hover:bg-[#0071E3]/10"
                      >
                        {showAllPills ? "收起 ▴" : `+${boundModels.length - 8} 展开全部`}
                      </button>
                    )}
                    {gwMaskedCurls[gw.id] && (
                      <button
                        type="button"
                        onClick={() => setShowMaskedCurl((prev) => ({ ...prev, [gw.id]: !prev[gw.id] }))}
                        className="ml-auto text-[11px] font-medium text-[#515154] hover:text-[#1D1D1F]"
                      >
                        {showMaskedCurl[gw.id] ? "隐藏命令预览 ▴" : "查看掩码 curl ▾"}
                      </button>
                    )}
                  </div>
                )}

                {testRes && (
                  <div
                    className={`rounded-xl border px-3.5 py-2 text-[12px] font-mono-tabular flex flex-wrap items-center justify-between gap-2 ${
                      testRes.ok
                        ? "border-emerald-500/30 bg-emerald-50/80 text-emerald-950"
                        : "border-red-500/25 bg-red-50/80 text-red-800"
                    }`}
                  >
                    <div>
                      <span className="font-semibold">
                        {testRes.ok ? "✓ 全链路调用实测通过" : "⚠ 调用异常"} · {testRes.model_tested} · HTTP{" "}
                        {testRes.status_code} ({testRes.latency_ms}ms)
                      </span>
                      <span className="ml-2 font-sans text-[11px]">
                        {testRes.ok ? `返回: ${testRes.reply_preview}` : testRes.error_detail}
                      </span>
                    </div>
                  </div>
                )}

                {showMaskedCurl[gw.id] && gwMaskedCurls[gw.id] && (
                  <pre className="rounded-xl bg-[#1D1D1F] p-3 text-[11px] font-mono-tabular text-emerald-300 overflow-x-auto">
                    {gwMaskedCurls[gw.id].replace(/"model":"[^"]+"/, `"model":"${activeModelForTest}"`)}
                  </pre>
                )}
              </div>
            );
          });
        })()}
      </div>

      <UndoToastBar
        message={
          pendingDeleteGw
            ? pendingDeleteGw.teardownMode === "purge_volumes_and_secrets"
              ? `即将彻底销毁「${pendingDeleteGw.gw.name}」容器、数据卷与磁盘密钥文件`
              : `即将停止容器并移除网关节点「${pendingDeleteGw.gw.name}」`
            : null
        }
        onUndo={() => {
          if (pendingDeleteGw) {
            window.clearTimeout(pendingDeleteGw.timerId);
            setDeletingGwIds((prev) => prev.filter((id) => id !== pendingDeleteGw.gw.id));
            setPendingDeleteGw(null);
          }
        }}
        onDismiss={() => setPendingDeleteGw(null)}
      />

      {/* Retained & Clarified Headless DevOps / Ansible CLI Reference Pill */}
      <div className="rounded-2xl border border-black/[0.06] bg-white/85 px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-[12px]">
        <div className="min-w-0 flex-1 space-y-0.5">
          <div className="font-semibold text-[#1D1D1F]">
            跨机无人值守 / Ansible 一键部署命令
            <span className="ml-2 font-normal text-[#86868B]">
              （仅当网关装在另一台无界面的服务器时在目标机运行；本机部署直接点上方按钮即可）
            </span>
          </div>
          <code className="block truncate font-mono-tabular text-[12px] text-[#515154]">{standaloneCliCmd}</code>
        </div>
        <button
          type="button"
          onClick={async () => {
            if (await copyTextSafely(standaloneCliCmd)) {
              setCopiedCliCmd(true);
              window.setTimeout(() => setCopiedCliCmd(false), 2000);
            }
          }}
          className="shrink-0 inline-flex items-center gap-1 rounded-full border border-black/12 bg-[#F5F5F7] px-3 py-1.5 text-[11px] font-medium text-[#1D1D1F] hover:bg-black/5"
        >
          {copiedCliCmd ? <Check className="h-3 w-3 text-emerald-600" /> : <Copy className="h-3 w-3" />}
          {copiedCliCmd ? "已复制脚本命令" : "复制命令"}
        </button>
      </div>
    </div>
  );
};

export const AccessAndKeysView: React.FC<{
  resources: FoundryResource[];
  principals: Principal[];
  gateways?: GatewayNode[];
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
  onRefreshGateways?: () => Promise<void>;
}> = ({
  resources,
  principals,
  gateways = [],
  rotations,
  authMigrations = [],
  availableModels,
  deployments = [],
  onRefreshInventory,
  onRefreshPrincipals,
  onRefreshGateways,
}) => {
  const [newEmail, setNewEmail] = useState("");
  const [newName, setNewName] = useState("");
  const [newTeam, setNewTeam] = useState("AI Product");
  const [newTargetChannel, setNewTargetChannel] = useState<"builtin" | "litellm" | "newapi">("builtin");
  const [emailInvalid, setEmailInvalid] = useState(false);
  const [copiedBannerKey, setCopiedBannerKey] = useState(false);
  const [oneTimeKeyBanner, setOneTimeKeyBanner] = useState<{
    email: string;
    key: string;
    masked: string;
    channel: string;
    graceNote?: string;
  } | null>(null);
  const [undoInfo, setUndoInfo] = useState<{ msg: string; restore: () => Promise<void> } | null>(null);
  const [pendingSyncCopyAccess, setPendingSyncCopyAccess] = useState<{ label: string; text: string } | null>(null);
  const [accessLayerTab, setAccessLayerTab] = useState<"layer1" | "layer2" | "rotations">("layer1");
  const [principalStatusFilter, setPrincipalStatusFilter] = useState<"active" | "frozen">("active");
  const [principalPage, setPrincipalPage] = useState(1);
  const [expandedPrincipalMatrixId, setExpandedPrincipalMatrixId] = useState<string | null>(null);
  const [hygieneAudit, setHygieneAudit] = useState<{
    cleanable_total: number;
    foundry_static_key_open_count: number;
    zero_call_or_frozen_keys: Array<{ id: string; email: string; masked: string }>;
    orphan_bridge_keys: Array<{ id: string; email: string; masked: string }>;
    stale_test_gateways: Array<{ id: string; name: string }>;
  } | null>(null);
  const [gwCredSummaries, setGwCredSummaries] = useState<
    Record<
      string,
      {
        admin_key_masked: string;
        inference_api_key_masked: string;
        bridge_key_masked: string;
        using_dedicated_client_key: boolean;
        keys_rotated_at: string;
      }
    >
  >({});

  const refreshHygieneAudit = async () => {
    try {
      const h = await apiFetch<NonNullable<typeof hygieneAudit>>("/api/v1/security/key-hygiene");
      setHygieneAudit(h);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    void refreshHygieneAudit();
  }, [principals.length, gateways.length, resources.length]);

  useEffect(() => {
    if (accessLayerTab !== "rotations" || gateways.length === 0) return;
    void Promise.all(
      gateways.map(async (gw) => {
        try {
          const c = await apiFetch<{
            admin_key_masked: string;
            inference_api_key_masked: string;
            bridge_key_masked: string;
            using_dedicated_client_key: boolean;
            keys_rotated_at: string;
          }>(`/api/v1/gateways/${gw.id}/credentials?masked=true`);
          setGwCredSummaries((prev) => ({ ...prev, [gw.id]: c }));
        } catch {
          // ignore
        }
      })
    );
  }, [accessLayerTab, gateways]);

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

  const onlineLitellmExists = gateways.some(
    (g) => g.engine === "litellm" && !["dry_run_prepared", "provision_failed", "provisioning_async"].includes(g.action)
  );
  const onlineNewapiExists = gateways.some(
    (g) => g.engine === "newapi" && !["dry_run_prepared", "provision_failed", "provisioning_async"].includes(g.action)
  );

  const performBlindCopyAccess = async (rawText: string, shortLabel: string) => {
    if (!rawText) {
      throw new Error("当前暂无可复制的密钥凭据");
    }
    const ok = await copyTextSafely(rawText);
    if (ok) {
      setPendingSyncCopyAccess(null);
    } else {
      setPendingSyncCopyAccess({ label: shortLabel, text: rawText });
    }
  };

  const addPrincipal = async () => {
    if (!newEmail.trim() || !newEmail.includes("@")) {
      setEmailInvalid(true);
      return false;
    }
    const created = await apiFetch<{
      email: string;
      virtual_key: string;
      virtual_key_masked: string;
      gateway_key_masked?: string;
      target_channel?: string;
    }>("/api/v1/principals", {
      method: "POST",
      body: JSON.stringify({
        email: newEmail.trim(),
        display_name: newName.trim() || newEmail.split("@")[0],
        team: newTeam,
        auth_mode: "entra_rbac",
        target_channel: newTargetChannel,
        allowed_regions: [],
        allowed_models: ["*"],
        rpm_limit: 60,
        tpm_limit: 100000,
        daily_budget_usd: 20.0,
      }),
    });
    setCopiedBannerKey(false);
    setOneTimeKeyBanner({
      email: created.email,
      key: created.virtual_key,
      masked: created.gateway_key_masked || created.virtual_key_masked,
      channel: created.target_channel || newTargetChannel,
    });
    setNewEmail("");
    setNewName("");
    await onRefreshPrincipals();
    return true;
  };

  const rotatePrincipalVirtualKey = async (p: Principal, graceHours = 24) => {
    const rotated = await apiFetch<{
      email: string;
      one_time_virtual_key: string;
      virtual_key_masked: string;
      target_channel?: string;
    }>(`/api/v1/principals/${p.id}/rotate-key`, {
      method: "POST",
      body: JSON.stringify({ grace_hours: graceHours }),
    });
    setCopiedBannerKey(false);
    setOneTimeKeyBanner({
      email: rotated.email,
      key: rotated.one_time_virtual_key,
      masked: rotated.virtual_key_masked,
      channel: rotated.target_channel || p.target_channel || "builtin",
      graceNote: graceHours === 0 ? "0h 紧急吊销生效 · 旧密钥已立即作废" : "24h 平滑过渡 · 不会中断在途终端",
    });
    await onRefreshPrincipals();
  };

  const blindCopyPrincipalKey = async (p: Principal) => {
    const res = await apiFetch<{ api_key: string; masked: string }>(`/api/v1/principals/${p.id}/copy-key`);
    await performBlindCopyAccess(res.api_key, `${p.email} 密钥`);
  };

  const deletePrincipalPermanent = async (p: Principal) => {
    await apiFetch(`/api/v1/principals/${p.id}`, { method: "DELETE" });
    await onRefreshPrincipals();
    await refreshHygieneAudit();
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
          title="三层全生命周期密钥控制塔"
          summary="以 Foundry 免密授信为核心，统一发卡并追踪 :8787 / LiteLLM / NewAPI 人员子密钥与网关主密钥，全程零明文上屏"
          steps={[
            { label: "① 第 1 层 Foundry 源头授信", detail: "推荐 VM 托管身份 / Entra 免密关停云端静态 Key；支持 Key Vault 与双槽零停机轮换。" },
            { label: "② 第 2 层统一人员发卡", detail: "支持直发 :8787 或同步下发至 LiteLLM/NewAPI 子令牌（自动绑定人员归因），支持 0h 紧急作废与彻底删除。" },
            { label: "③ 第 3 层网关主密钥与清扫", detail: "集中托管并热轮换 LiteLLM/NewAPI Master Key、客户端调用 Key 与桥接键；自动扫描测试残留供一键 Approve 清理。" },
          ]}
        />

        <div className="inline-flex flex-wrap rounded-2xl border border-black/[0.06] bg-white p-1 text-[12px] shadow-2xs">
          <button
            type="button"
            onClick={() => setAccessLayerTab("layer1")}
            className={`rounded-xl px-3.5 py-1.5 font-medium transition ${
              accessLayerTab === "layer1" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
            }`}
          >
            ☁️ Foundry 源头授信 ({resources.length})
          </button>
          <button
            type="button"
            onClick={() => setAccessLayerTab("layer2")}
            className={`rounded-xl px-3.5 py-1.5 font-medium transition ${
              accessLayerTab === "layer2" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
            }`}
          >
            👤 人员与网关子密钥 ({activePrincipals.length})
          </button>
          <button
            type="button"
            onClick={() => setAccessLayerTab("rotations")}
            className={`rounded-xl px-3.5 py-1.5 font-medium transition ${
              accessLayerTab === "rotations" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
            }`}
          >
            🛡️ 网关主密钥与轮换审计 ({gateways.length})
          </button>
        </div>
      </div>

      {pendingSyncCopyAccess && (
        <div className="rounded-2xl border border-[#0071E3]/25 bg-[#0071E3]/10 px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-[12px] text-[#1D1D1F]">
          <span>当前浏览器需要一次同步点击以完成「{pendingSyncCopyAccess.label}」剪贴板写入（零明文上屏保护）：</span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={async () => {
                if (await copyTextSafely(pendingSyncCopyAccess.text)) {
                  setPendingSyncCopyAccess(null);
                }
              }}
              className="inline-flex items-center gap-1 rounded-full bg-[#0071E3] px-3.5 py-1 text-[11px] font-medium text-white"
            >
              <Copy className="h-3 w-3" /> 一键确认写入剪贴板
            </button>
            <button
              type="button"
              onClick={() => setPendingSyncCopyAccess(null)}
              className="rounded-full px-2 py-0.5 text-[11px] text-[#515154]"
            >
              取消
            </button>
          </div>
        </div>
      )}

      {/* Automatic Zero-Config Key Hygiene Audit + 1-Click HITL Review & Approve Banner */}
      {hygieneAudit && hygieneAudit.cleanable_total > 0 && (
        <div className="rounded-2xl border border-amber-500/25 bg-amber-50/75 px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-[12px]">
          <div className="min-w-[240px] flex-1 space-y-1 text-amber-950">
            <div className="flex flex-wrap items-center gap-2">
              <Sparkles className="h-4 w-4 text-amber-600 shrink-0" />
              <span className="font-semibold">自动巡检待审核清理项 (HITL Review)：</span>
              {hygieneAudit.zero_call_or_frozen_keys.length > 0 && (
                <span className="rounded-full bg-white px-2.5 py-0.5 text-[11px] border border-amber-500/20">
                  {hygieneAudit.zero_call_or_frozen_keys.length} 把 ≥14天未调用僵尸子密钥 (
                  {hygieneAudit.zero_call_or_frozen_keys.slice(0, 3).map((k) => k.email).join(", ")})
                </span>
              )}
              {hygieneAudit.orphan_bridge_keys.length > 0 && (
                <span className="rounded-full bg-white px-2.5 py-0.5 text-[11px] border border-amber-500/20">
                  {hygieneAudit.orphan_bridge_keys.length} 把孤儿网关桥接键
                </span>
              )}
              {hygieneAudit.stale_test_gateways.length > 0 && (
                <span className="rounded-full bg-white px-2.5 py-0.5 text-[11px] border border-amber-500/20">
                  {hygieneAudit.stale_test_gateways.length} 个预演/异常测试网关 (
                  {hygieneAudit.stale_test_gateways.slice(0, 2).map((g) => g.name).join(", ")})
                </span>
              )}
            </div>
          </div>
          <ActionButton
            size="sm"
            variant="amber"
            label="✓ 审核通过 · 一键清理测试残留"
            busyLabel="执行清扫中..."
            doneLabel="已清理完毕"
            onClick={async () => {
              await apiFetch("/api/v1/security/key-hygiene/approve", {
                method: "POST",
                body: JSON.stringify({
                  sweep_zero_call_test_keys: true,
                  sweep_orphan_bridge_keys: true,
                  archive_dry_run_gateways: true,
                }),
              });
              await onRefreshPrincipals();
              if (onRefreshGateways) await onRefreshGateways();
              await refreshHygieneAudit();
            }}
          />
        </div>
      )}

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
                          className={`shrink-0 whitespace-nowrap rounded-md px-1.5 py-0.5 text-[11px] font-semibold ${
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
                      <div className="mt-0.5 text-[11px] font-mono-tabular text-[#86868B] w-full truncate" title={r.endpoint}>
                        {r.endpoint}
                      </div>
                    </div>
                    <span className={`shrink-0 whitespace-nowrap rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${st.badgeBg}`}>
                      {st.badgeText}
                    </span>
                  </div>

                  {/* Active Client Tools & Recommended Active Model Sniffer */}
                  <div className="rounded-xl bg-[#F5F5F7]/85 px-3 py-2 text-[11px] space-y-1">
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
                          className={`rounded-md px-2 py-0.5 text-[11px] font-medium ${
                            r.active_client_tools && r.active_client_tools.length > 0
                              ? "bg-[#0071E3]/10 text-[#0071E3]"
                              : "bg-black/[0.04] text-[#86868B]"
                          }`}
                        >
                          {toolLabel}
                        </span>
                      ))}
                      {r.recommended_probe_model ? (
                        <span className="rounded-md bg-emerald-500/10 px-2 py-0.5 text-[11px] font-mono-tabular font-medium text-emerald-800">
                          在用模型: {r.recommended_probe_model}
                        </span>
                      ) : (
                        <span className="rounded-md bg-black/[0.04] px-2 py-0.5 text-[11px] text-[#86868B]">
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
                          <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[11px] text-amber-900">云端静态Key开启</span>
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
                        <div className="font-sans text-[11px] opacity-90 break-words">{quickProbe.detail}</div>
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
                  <span className="rounded-full bg-[#0071E3] px-2.5 py-0.5 text-[11px] font-semibold text-white">
                    事务级自动回滚保护已开启
                  </span>
                  <h4 className="text-[14px] font-semibold text-[#1D1D1F]">
                    {wizardResource.name} · 鉴权无损改造与前后模型连通性实测台
                  </h4>
                </div>
                <p className="mt-0.5 text-[12px] text-[#515154]">
                  自动执行「Step 1 改前在用模型实测 → Step 2 目标凭据预检 → Step 3 云端 ARM/KeyVault 切换 → Step 4 改后模型实测」；任一步骤异常立即自动回滚至原状态并验证恢复。
                </p>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setShowZshHelper((v) => !v)}
                  className="rounded-full border border-black/12 bg-white px-3 py-1 text-[12px] font-medium text-[#1D1D1F] hover:bg-white/80"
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
                <div className="flex flex-wrap items-center justify-between gap-2 text-[12px]">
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
                <div className="flex flex-wrap items-center justify-between gap-2 text-[13px]">
                  <span
                    className={`font-semibold ${
                      migrationReceipt.rolled_back ? "text-amber-900" : "text-emerald-900"
                    }`}
                  >
                    {migrationReceipt.rolled_back
                      ? "↺ 检测到新鉴权未就绪 · 已自动无损回滚至原策略并验证原链路 200 OK 恢复！"
                      : `✓ 鉴权改造成功 (${migrationReceipt.from_mode} → ${migrationReceipt.to_mode}) · 前后在用模型实测全部 200 OK！`}
                  </span>
                  <span className="rounded-full bg-[#F5F5F7] px-2.5 py-0.5 text-[11px] font-mono-tabular text-[#515154]">
                    模式: {migrationReceipt.execution_mode} · 实测目标: {migrationReceipt.probe_model}
                  </span>
                </div>

                <div className="grid grid-cols-1 gap-3 lg:grid-cols-3 text-[12px]">
                  <div className="rounded-xl border border-black/[0.06] bg-[#F5F5F7]/60 p-3 space-y-1">
                    <div className="text-[11px] font-semibold text-[#86868B]">① 改造前基线实测 (Before)</div>
                    <div className="font-mono-tabular font-semibold text-[#1D1D1F]">
                      {migrationReceipt.pre_probe.auth_kind} · HTTP {migrationReceipt.pre_probe.status_code} (
                      {migrationReceipt.pre_probe.latency_ms}ms)
                    </div>
                    <div className="text-[11px] text-[#515154]">{migrationReceipt.pre_probe.detail}</div>
                  </div>

                  <div className="rounded-xl border border-black/[0.06] bg-[#F5F5F7]/60 p-3 space-y-1">
                    <div className="text-[11px] font-semibold text-[#86868B]">② 云端切换与门禁流水线</div>
                    <div className="space-y-1">
                      {migrationReceipt.steps.map((s) => (
                        <div key={s.step} className="text-[11px] text-[#1D1D1F] flex items-start gap-1">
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
                    <div className="text-[11px] font-semibold text-emerald-900">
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
                          <div className="text-[11px] font-semibold text-emerald-700">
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
                        className="rounded-full bg-white/15 px-2.5 py-0.5 text-[11px] hover:bg-white/25"
                      >
                        {copiedSnippet === "rem" ? "已复制命令" : "复制修复命令"}
                      </button>
                    </div>
                    <pre className="overflow-x-auto text-[11px] font-mono-tabular text-white/90">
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

      {/* Layer 3: Gateway Infrastructure Master/Client/Bridge Key Vault + Rotation & Auth Migration History */}
      {accessLayerTab === "rotations" && (
        <div className="space-y-4">
          <div className="apple-card p-6 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
                  已纳管网关底座主密钥保险箱（LiteLLM / NewAPI · 全程掩码防截屏泄密）
                </h3>
                <p className="text-[12px] text-[#86868B]">
                  集中纳管各网关的 Master/Root Key、默认客户端调用 Key 与上游 FG 桥接键；支持盲复制与无停机热轮换
                </p>
              </div>
            </div>

            {gateways.length === 0 ? (
              <div className="rounded-xl bg-[#F5F5F7]/70 p-6 text-center text-[13px] text-[#86868B]">
                尚未纳管 LiteLLM 或 NewAPI 外部网关（当前仅使用内置 :8787 受控网关与 Azure Foundry 源头授信）。
              </div>
            ) : (
              <div className="space-y-2.5">
                {gateways.map((gw) => {
                  const cs = gwCredSummaries[gw.id];
                  const isReadyVaultGw =
                    Boolean(gw.has_admin_key) &&
                    !["dry_run_prepared", "provision_failed", "provisioning_async"].includes(gw.action);
                  return (
                    <div
                      key={gw.id}
                      className="rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/55 p-4 flex flex-wrap items-center justify-between gap-3"
                    >
                      <div className="min-w-[240px] flex-1 space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-[14px] font-semibold text-[#1D1D1F]">{gw.name}</span>
                          <span className="rounded-full bg-white px-2.5 py-0.5 text-[11px] font-mono-tabular text-[#515154] border border-black/[0.06]">
                            {gw.endpoint}
                          </span>
                          {cs?.using_dedicated_client_key && (
                            <span className="rounded-full bg-emerald-500/12 px-2 py-0.5 text-[11px] font-medium text-emerald-800">
                              ✓ 管理键与调用键已分离
                            </span>
                          )}
                        </div>
                        <div className="flex flex-wrap items-center gap-3 text-[11px] font-mono-tabular text-[#515154]">
                          <span>Master/Root: {cs?.admin_key_masked || (gw.has_admin_key ? "sk-fg-••••••••" : "未配置")}</span>
                          <span>客户端调用 Key: {cs?.inference_api_key_masked || (isReadyVaultGw ? "sk-••••••••" : "待启动容器")}</span>
                          {cs?.bridge_key_masked && <span>上游桥接键: {cs.bridge_key_masked}</span>}
                          {cs?.keys_rotated_at && <span>最近轮换: {cs.keys_rotated_at.slice(0, 19).replace("T", " ")}</span>}
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-2 shrink-0">
                        {isReadyVaultGw && (
                          <ActionButton
                            size="sm"
                            variant="secondary"
                            label="盲复制客户端 Key"
                            busyLabel="复制中..."
                            doneLabel="已盲复制"
                            icon={<Copy className="h-3 w-3" />}
                            onClick={async () => {
                              const full = await apiFetch<{ inference_api_key: string }>(
                                `/api/v1/gateways/${gw.id}/credentials`
                              );
                              await performBlindCopyAccess(full.inference_api_key, `${gw.name} 客户端调用 Key`);
                            }}
                          />
                        )}
                        {Boolean(gw.has_admin_key) && (
                          <ActionButton
                            size="sm"
                            variant="secondary"
                            label="盲复制 Master Key"
                            busyLabel="复制中..."
                            doneLabel="已盲复制"
                            icon={<KeyRound className="h-3 w-3" />}
                            onClick={async () => {
                              const full = await apiFetch<{ admin_key: string }>(`/api/v1/gateways/${gw.id}/credentials`);
                              await performBlindCopyAccess(full.admin_key, `${gw.name} Master Key`);
                            }}
                          />
                        )}
                        {isReadyVaultGw && (
                          <ActionButton
                            size="sm"
                            variant="blue"
                            label="一键轮换网关键"
                            busyLabel="热轮换中..."
                            doneLabel="已轮换"
                            icon={<RotateCw className="h-3 w-3" />}
                            onClick={async () => {
                              await apiFetch(`/api/v1/gateways/${gw.id}/rotate-keys`, {
                                method: "POST",
                                body: JSON.stringify({
                                  rotate_bridge_key: true,
                                  rotate_client_key: true,
                                  rotate_admin_key: gw.target_type === "local",
                                  grace_hours: 0,
                                }),
                              });
                              const refreshed = await apiFetch<{
                                admin_key_masked: string;
                                inference_api_key_masked: string;
                                bridge_key_masked: string;
                                using_dedicated_client_key: boolean;
                                keys_rotated_at: string;
                              }>(`/api/v1/gateways/${gw.id}/credentials?masked=true`);
                              setGwCredSummaries((prev) => ({ ...prev, [gw.id]: refreshed }));
                              if (onRefreshGateways) await onRefreshGateways();
                            }}
                          />
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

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
              <div className="rounded-xl bg-[#F5F5F7]/70 p-6 text-center text-[13px] text-[#86868B]">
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
                          <div className="mt-0.5 text-[11px] text-[#515154] line-clamp-2">{s.detail}</div>
                        </div>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
          </div>
        </div>
      )}

      {/* Layer 2: Unified Person & Gateway Sub-Key Hub (Zero Plaintext On-Screen + Collapsible Matrix) */}
      {accessLayerTab === "layer2" && (
      <div className="apple-card p-6 space-y-4">
        {oneTimeKeyBanner && (
          <div className="rounded-xl border border-emerald-500/30 bg-emerald-50/70 p-4 flex flex-wrap items-center justify-between gap-3 text-[12px]">
            <div>
              <div className="font-semibold text-emerald-900">
                ✓ 已为 {oneTimeKeyBanner.email} 签发受控凭证（通道: {oneTimeKeyBanner.channel === "litellm" ? "LiteLLM 子 Key" : oneTimeKeyBanner.channel === "newapi" ? "NewAPI 令牌" : ":8787 原生网关"} · {oneTimeKeyBanner.graceNote || "零明文掩码保护"}）
              </div>
              <code className="mt-1 inline-block rounded bg-white px-2.5 py-1 font-mono-tabular text-[#1D1D1F] border border-black/10">
                {oneTimeKeyBanner.masked}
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
                {copiedBannerKey ? "已盲复制密钥" : "盲复制完整密钥"}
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
              人员与业务子密钥统一发卡台
              <HelpTip
                term="跨网关统一发卡与自动人员归因"
                what="无论调用方走 :8787 直连、LiteLLM 还是 NewAPI，均可在此一次性签发绑定到具体人员的受控子密钥（自动写入网关并建立人员归因映射），支持 0h 紧急吊销与彻底删除。"
              />
            </h3>
            <div className="inline-flex rounded-xl bg-[#F5F5F7] p-0.5 text-[12px]">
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
            <select
              value={newTargetChannel}
              onChange={(e) => setNewTargetChannel(e.target.value as "builtin" | "litellm" | "newapi")}
              aria-label="签发目标网关通道"
              className="rounded-full border border-black/10 bg-[#F5F5F7] px-3 py-1.5 text-[12px] font-medium text-[#1D1D1F]"
            >
              <option value="builtin">:8787 原生子密钥</option>
              <option value="litellm" disabled={!onlineLitellmExists}>
                {onlineLitellmExists ? "同步签发 LiteLLM 子 Key" : "LiteLLM 子 Key (需先启动网关)"}
              </option>
              <option value="newapi" disabled={!onlineNewapiExists}>
                {onlineNewapiExists ? "同步签发 NewAPI 令牌" : "NewAPI 令牌 (需先启动网关)"}
              </option>
            </select>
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
              className="w-24 rounded-full border border-black/10 bg-[#F5F5F7] px-3 py-1.5 text-[12px]"
            />
            <input
              placeholder="团队"
              value={newTeam}
              onChange={(e) => setNewTeam(e.target.value)}
              className="w-24 rounded-full border border-black/10 bg-[#F5F5F7] px-3 py-1.5 text-[12px]"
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
            <div className="rounded-xl bg-[#F5F5F7]/60 py-8 text-center text-[13px] text-[#86868B]">
              {principalStatusFilter === "active" ? "当前暂无活跃子密钥，可在右上角签发新凭证。" : "当前没有已冻结归档的账号。"}
            </div>
          ) : (
          pagedPrincipals.map((p) => {
            const hasWildcard = p.allowed_models.includes("*");
            const isMatrixExpanded = expandedPrincipalMatrixId === p.id;
            const channelBadge =
              p.target_channel === "litellm"
                ? "LiteLLM 子Key"
                : p.target_channel === "newapi"
                ? "NewAPI 令牌"
                : ":8787 受控网关";
            return (
              <div
                key={p.id}
                className={`rounded-2xl border p-4 transition ${
                  p.status === "frozen" ? "border-slate-200 bg-slate-50/80 opacity-80" : "border-black/[0.06] bg-white"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="min-w-[240px] flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className={`h-2 w-2 rounded-full ${p.status === "active" ? "bg-emerald-500" : "bg-slate-400"}`} />
                      <span className={`text-[14px] ${p.status === "active" ? "font-semibold text-[#1D1D1F]" : "font-normal text-slate-600"}`}>
                        {p.display_name}
                      </span>
                      <span className="font-mono-tabular text-[12px] text-[#86868B]">{p.email}</span>
                      <span className="rounded-full bg-[#F5F5F7] px-2.5 py-0.5 text-[11px] text-[#515154]">{p.team}</span>
                      <span className="rounded-full bg-[#0071E3]/10 px-2 py-0.5 text-[11px] font-medium text-[#0071E3]">
                        {channelBadge}
                      </span>
                      {p.status === "frozen" && (
                        <span className="rounded-full bg-slate-200/80 px-2 py-0.5 text-[11px] text-slate-600">已冻结归档</span>
                      )}
                    </div>
                    <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] font-mono-tabular text-[#515154]">
                      <span className="inline-flex items-center gap-1 text-[#1D1D1F] font-medium">
                        <KeyRound className="h-3 w-3 text-[#0071E3]" /> {p.gateway_key_masked || p.virtual_key_masked}
                      </span>
                      <span>
                        日预算 {formatUsd(p.spent_today_usd)} / {formatUsd(p.daily_budget_usd)}
                      </span>
                      <span>RPM≤{p.rpm_limit}</span>
                      <span>累计 {p.calls_total ?? 0} 笔</span>
                      <button
                        type="button"
                        onClick={() => openPrincipalQuotaEditor(p)}
                        className="rounded-full border border-black/10 bg-[#F5F5F7] px-2.5 py-0.5 font-sans text-[11px] font-medium text-[#1D1D1F] hover:bg-black/5"
                      >
                        {editingPrincipalId === p.id ? "收起限额 ▴" : "限额/IP"}
                      </button>
                      <button
                        type="button"
                        onClick={() => setExpandedPrincipalMatrixId(isMatrixExpanded ? null : p.id)}
                        className="rounded-full border border-black/10 bg-[#F5F5F7] px-2.5 py-0.5 font-sans text-[11px] font-medium text-[#0071E3] hover:bg-[#0071E3]/10"
                      >
                        {isMatrixExpanded
                          ? "收起模型微隔离 ▴"
                          : `模型权限 (${hasWildcard ? "全模型 *" : `${p.allowed_models.length} 个`}) ▾`}
                      </button>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                    <ActionButton
                      size="sm"
                      variant="secondary"
                      label="盲复制密钥"
                      busyLabel="复制中..."
                      doneLabel="已盲复制"
                      icon={<Copy className="h-3 w-3" />}
                      onClick={() => blindCopyPrincipalKey(p)}
                    />
                    <ActionButton
                      size="sm"
                      variant="secondary"
                      label="24h 平滑轮换"
                      busyLabel="生成中..."
                      doneLabel="已重签"
                      onClick={() => rotatePrincipalVirtualKey(p, 24)}
                    />
                    <ActionButton
                      size="sm"
                      variant="amber"
                      label="0h 紧急作废"
                      busyLabel="吊销中..."
                      doneLabel="已作废旧键"
                      onClick={() => rotatePrincipalVirtualKey(p, 0)}
                    />
                    <ActionButton
                      size="sm"
                      variant={p.status === "active" ? "secondary" : "blue"}
                      label={p.status === "active" ? "冻结" : "解冻"}
                      busyLabel="..."
                      doneLabel={p.status === "active" ? "已冻结" : "已恢复"}
                      icon={p.status === "active" ? <Lock className="h-3 w-3" /> : <Unlock className="h-3 w-3" />}
                      onClick={() => toggleFreeze(p)}
                    />
                    {p.id !== "usr-admin-live" && (
                      <ActionButton
                        size="sm"
                        variant="danger"
                        label="删除"
                        busyLabel="销毁中..."
                        doneLabel="已删除"
                        icon={<Trash2 className="h-3 w-3" />}
                        onClick={() => deletePrincipalPermanent(p)}
                      />
                    )}
                  </div>
                </div>

                {editingPrincipalId === p.id && (
                  <div className="mt-3 rounded-xl border border-[#0071E3]/20 bg-[#F5F5F7]/80 p-3 grid grid-cols-1 gap-2.5 sm:grid-cols-4 text-[12px]">
                    <div>
                      <label className="block text-[11px] text-[#86868B] mb-0.5">日预算上限 (USD)</label>
                      <input
                        type="number"
                        step="0.5"
                        value={editBudget}
                        onChange={(e) => setEditBudget(Number(e.target.value))}
                        className="w-full rounded-lg border border-black/10 bg-white px-2.5 py-1 font-mono-tabular"
                      />
                    </div>
                    <div>
                      <label className="block text-[11px] text-[#86868B] mb-0.5">每分钟请求上限 (RPM)</label>
                      <input
                        type="number"
                        value={editRpm}
                        onChange={(e) => setEditRpm(Number(e.target.value))}
                        className="w-full rounded-lg border border-black/10 bg-white px-2.5 py-1 font-mono-tabular"
                      />
                    </div>
                    <div>
                      <label className="block text-[11px] text-[#86868B] mb-0.5">允许 Regions (留空=不限区域)</label>
                      <input
                        value={editRegionsText}
                        onChange={(e) => setEditRegionsText(e.target.value)}
                        placeholder="如 eastus, eastus2, southeastasia"
                        className="w-full rounded-lg border border-black/10 bg-white px-2.5 py-1 font-mono-tabular"
                      />
                    </div>
                    <div>
                      <label className="block text-[11px] text-[#86868B] mb-0.5">IP / CIDR 白名单 (留空=不限)</label>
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

                {isMatrixExpanded && (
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
                          <div className="flex items-center justify-between gap-2 text-[11px]">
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
                                  className={`rounded-md px-1.5 py-0.5 text-[11px] font-medium ${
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
                                className="text-[11px] font-medium text-[#0071E3] hover:underline"
                              >
                                {allGroupGranted ? "取消本组" : "整组授权"}
                              </button>
                            </div>
                          </div>
                          {grp.endpoint && (
                            <div className="text-[11px] font-mono-tabular text-[#86868B] truncate">{grp.endpoint}</div>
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
                )}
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
