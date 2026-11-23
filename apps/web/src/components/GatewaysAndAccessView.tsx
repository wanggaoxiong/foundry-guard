import React, { useState } from "react";
import {
  ArrowRight,
  Check,
  KeyRound,
  Lock,
  RefreshCw,
  RotateCw,
  Server,
  Shield,
  ShieldCheck,
  Unlock,
  UserPlus,
} from "lucide-react";
import { apiFetch, formatUsd } from "../lib/api";
import type { FoundryResource, Principal, SecurityMode } from "../types/api";
import { ActionButton, HelpTip, ModuleGuideBanner } from "./ActionPrimitives";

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
  ingested_count?: number;
}

export const GatewaysBootstrapView: React.FC<{
  gateways: GatewayNode[];
  onRefreshGateways: () => Promise<void>;
}> = ({ gateways, onRefreshGateways }) => {
  const [targetType, setTargetType] = useState<"local" | "ssh" | "external_url">("local");
  const [sshHost, setSshHost] = useState("ubuntu@10.0.1.24");
  const [sshPort, setSshPort] = useState(22);
  const [externalUrl, setExternalUrl] = useState("http://10.0.1.24:4000");
  const [adminKey, setAdminKey] = useState("");
  const [callbackBase, setCallbackBase] = useState("");
  const [engine, setEngine] = useState<"litellm" | "newapi">("litellm");
  const [mode, setMode] = useState<"auto" | "check-only" | "provision">("auto");
  const [port, setPort] = useState(4000);
  const [dryRun, setDryRun] = useState(true);
  const [lastReport, setLastReport] = useState<Record<string, unknown> | null>(null);

  const runBootstrap = async () => {
    const res = await apiFetch<Record<string, unknown>>("/api/v1/gateways/bootstrap", {
      method: "POST",
      body: JSON.stringify({
        target_type: targetType,
        ssh_host: targetType === "ssh" ? sshHost : null,
        ssh_port: sshPort,
        external_endpoint: targetType === "external_url" ? externalUrl : null,
        admin_key: adminKey,
        callback_base_url: callbackBase,
        engine,
        mode,
        port,
        dry_run: dryRun,
        wire_foundry_channels: true,
      }),
    });
    setLastReport(res);
    await onRefreshGateways();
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
              onClick={() => setTargetType("local")}
              className={`rounded-lg py-1.5 font-medium transition ${targetType === "local" ? "bg-white shadow-sm text-[#1D1D1F]" : "text-[#86868B]"}`}
            >
              本机部署
            </button>
            <button
              type="button"
              onClick={() => setTargetType("ssh")}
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
                网关 Admin / Master Key（选填 · 用于主动轮询拉取远端调用日志）
              </label>
              <input
                type="password"
                value={adminKey}
                onChange={(e) => setAdminKey(e.target.value)}
                placeholder="sk-litellm-master-... 或 NewAPI Root Token"
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-1.5 font-mono-tabular text-[12px]"
              />
            </div>
            {engine === "litellm" && targetType !== "external_url" && (
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">
                  Foundry Guard 可达回调地址（选填 · 同网段服务器可开启实时 Webhook 推送）
                </label>
                <input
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
              安全预演模式（仅生成 Compose 与渠道配置，不拉取大镜像）
            </label>
          )}

          <ActionButton
            size="full"
            label={`一键探测并幂等装配 ${engine.toUpperCase()}`}
            busyLabel="正在探测主机并执行流水线..."
            doneLabel="网关探测/装配完成"
            actionHint="自动嗅探端口与容器，已存在则跳过安装直接纳管；不存在则生成生产编排清单"
            onClick={runBootstrap}
          />
        </div>

        <div className="apple-card p-6 lg:col-span-3 flex flex-col justify-between space-y-4">
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-[15px] font-semibold text-[#1D1D1F]">流水线执行回执与已纳管网关节点</h3>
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

            {lastReport && (
              <div className="mt-4 rounded-xl bg-[#1D1D1F] p-4 text-[12px] text-white font-mono-tabular overflow-x-auto">
                <div className="text-emerald-400 mb-1">
                  # Execution Result: {String(lastReport.action || "completed")} | skipped_install={String(lastReport.skipped_install)}
                </div>
                <pre className="text-[11px] text-white/85">{JSON.stringify(lastReport, null, 2)}</pre>
              </div>
            )}

            <div className="mt-4 space-y-3">
              {gateways.length === 0 ? (
                <div className="rounded-xl border border-dashed border-black/10 p-6 text-center text-[13px] text-[#86868B]">
                  尚未纳管外部网关。点击左侧按钮扫描本机或远程 Ubuntu / CentOS / macOS 节点。
                </div>
              ) : (
                gateways.map((gw) => (
                  <div key={gw.id} className="rounded-xl border border-black/[0.06] bg-[#F5F5F7]/60 p-4 flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="h-2 w-2 rounded-full bg-emerald-500" />
                        <span className="text-[14px] font-semibold text-[#1D1D1F]">{gw.name}</span>
                        <span className="rounded-full bg-white px-2.5 py-0.5 text-[11px] font-mono-tabular border border-black/[0.06]">
                          {gw.skipped_install ? "✓ 已存在 · 跳过重复安装 (Adopted)" : "✓ 编排清单就绪"}
                        </span>
                      </div>
                      <div className="mt-1 text-[12px] text-[#515154] font-mono-tabular">
                        OS: {gw.os_family} · Endpoint: {gw.endpoint} · Responses API: {gw.responses_api_ready ? "Ready" : "Legacy"}
                      </div>
                    </div>
                    <div className="text-right text-[12px]">
                      <div className="font-semibold text-[#1D1D1F]">
                        已绑定 {gw.synced_models_count} 个模型 · 归集 {gw.ingested_count ?? 0} 条日志
                      </div>
                      <div className="text-[11px] text-[#86868B] font-mono-tabular">
                        {gw.detected_version} {gw.last_polled_at ? `· 轮询 ${gw.last_polled_at.slice(11, 19)}` : ""}
                      </div>
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>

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
  availableModels: string[];
  onRefreshInventory: () => Promise<void>;
  onRefreshPrincipals: () => Promise<void>;
}> = ({ resources, principals, rotations, availableModels, onRefreshInventory, onRefreshPrincipals }) => {
  const [newEmail, setNewEmail] = useState("");
  const [newName, setNewName] = useState("");
  const [newTeam, setNewTeam] = useState("AI Product");
  const [oneTimeKeyBanner, setOneTimeKeyBanner] = useState<{ email: string; key: string } | null>(null);

  const switchSecurityMode = async (resourceId: string, mode: SecurityMode) => {
    await apiFetch(`/api/v1/foundry/resources/${resourceId}/security-mode`, {
      method: "PATCH",
      body: JSON.stringify({
        security_mode: mode,
        disable_local_auth: mode === "entra_rbac",
        token_renewal_minutes: 45,
        rotation_interval_days: 14,
      }),
    });
    await onRefreshInventory();
  };

  const triggerKeyRotation = async (resourceId: string) => {
    await apiFetch(`/api/v1/foundry/resources/${resourceId}/rotate-keys`, { method: "POST" });
    await onRefreshInventory();
  };

  const triggerStsRefresh = async (resourceId: string) => {
    await apiFetch(`/api/v1/foundry/resources/${resourceId}/refresh-sts-token`, { method: "POST" });
    await onRefreshInventory();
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

  const toggleFreeze = async (p: Principal) => {
    await apiFetch(`/api/v1/principals/${p.id}`, {
      method: "PATCH",
      body: JSON.stringify({ status: p.status === "active" ? "frozen" : "active" }),
    });
    await onRefreshPrincipals();
  };

  const addPrincipal = async () => {
    if (!newEmail.trim()) return;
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
    setOneTimeKeyBanner({ email: created.email, key: created.virtual_key });
    setNewEmail("");
    setNewName("");
    await onRefreshPrincipals();
  };

  const rotatePrincipalVirtualKey = async (p: Principal) => {
    const rotated = await apiFetch<{ email: string; one_time_virtual_key: string }>(`/api/v1/principals/${p.id}/rotate-key`, {
      method: "POST",
    });
    setOneTimeKeyBanner({ email: rotated.email, key: rotated.one_time_virtual_key });
    await onRefreshPrincipals();
  };

  const modeBadgeStyle = (mode: SecurityMode) => {
    if (mode === "entra_rbac") {
      return {
        border: "border-l-4 border-l-emerald-500 border-black/[0.06]",
        badgeBg: "bg-emerald-500/12 text-emerald-800",
        badgeText: "● 当前生效：Entra 免密 (推荐)",
      };
    }
    if (mode === "key_vault") {
      return {
        border: "border-l-4 border-l-[#0071E3] border-black/[0.06]",
        badgeBg: "bg-[#0071E3]/12 text-[#0071E3]",
        badgeText: "● 当前生效：Key Vault 隔离",
      };
    }
    return {
      border: "border-l-4 border-l-amber-500 border-black/[0.06]",
      badgeBg: "bg-amber-500/15 text-amber-900",
      badgeText: "● 当前生效：双 Key 自动轮换",
    };
  };

  return (
    <div className="space-y-6">
      {/* Crystal-Clear Two-Layer Architecture Strip */}
      <div className="apple-card p-5 space-y-3">
        <div className="text-[13px] font-semibold text-[#1D1D1F]">为什么有两层权限配置？一张图看懂防盗刷双防线</div>
        <div className="grid grid-cols-1 gap-3 md:grid-cols-11 items-center text-[12px]">
          <div className="md:col-span-5 rounded-xl bg-emerald-50/70 border border-emerald-500/20 p-3.5">
            <div className="font-semibold text-emerald-900">上半区（第 1 层 · 云端上游鉴权）：平台网关 → Azure Foundry</div>
            <div className="mt-1 text-[11px] text-emerald-800/90">
              每个 Foundry 资源同一时刻<strong>只有 1 种模式生效</strong>（通过左侧色条与右上角彩色胶囊标识）。优先选 <strong>Entra RBAC</strong> 可彻底禁用云端静态 Key。
            </div>
          </div>
          <div className="md:col-span-1 flex justify-center text-[#86868B]">
            <ArrowRight className="h-4 w-4 rotate-90 md:rotate-0" />
          </div>
          <div className="md:col-span-5 rounded-xl bg-[#0071E3]/[0.06] border border-[#0071E3]/20 p-3.5">
            <div className="font-semibold text-[#1D1D1F]">下半区（第 2 层 · 员工下游限权）：开发者 / Codex → 平台网关</div>
            <div className="mt-1 text-[11px] text-[#515154]">
              员工永不接触真实 Azure Key，每人领用独立的 `fg-vk-...` 受控密钥（库内仅存 SHA-256），精确限制可调模型与日预算。
            </div>
          </div>
        </div>
      </div>

      {/* Layer 1: Mutually-Exclusive Resource Security Cards */}
      <div className="apple-card p-6">
        <div className="flex items-center justify-between">
          <div>
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
              第 1 层：Foundry 资源云端上游鉴权策略（三选一互斥生效）
              <HelpTip
                term="三种云端鉴权模式对比"
                what="1) Entra RBAC：无静态密钥，每 45m 自动通过 STS 获取短期 Bearer Token，安全性最高；2) Key Vault：云端 Key 存入密钥库托管；3) 自动轮换：必须使用静态 Key 时的兜底方案，定期交替重置 Key1/Key2。"
              />
            </h3>
            <p className="text-[12px] text-[#86868B]">切换模式时，下方状态面板与可执行操作会自动联动，不再混显无关密钥</p>
          </div>
          <Shield className="h-4 w-4 text-[#0071E3]" />
        </div>

        <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-3">
          {resources.map((r) => {
            const st = modeBadgeStyle(r.security_mode);
            return (
              <div key={r.id} className={`rounded-2xl border bg-white p-4 flex flex-col justify-between space-y-3.5 shadow-2xs ${st.border}`}>
                <div className="space-y-3">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <div className="text-[14px] font-semibold text-[#1D1D1F]">{r.name}</div>
                      <div className="text-[11px] font-mono-tabular text-[#86868B]">Region: {r.region} · RG: {r.resource_group}</div>
                    </div>
                    <span className={`shrink-0 rounded-full px-2.5 py-0.5 text-[10px] font-semibold ${st.badgeBg}`}>
                      {st.badgeText}
                    </span>
                  </div>

                  {/* Mode Switcher Tabs */}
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
                        onClick={() => void switchSecurityMode(r.id, m)}
                        className={`rounded-lg py-1.5 font-medium transition ${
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

                  {/* Mutually-Exclusive Active Details Box (No Conflicting KEY1/KEY2 noise!) */}
                  {r.security_mode === "entra_rbac" && (
                    <div className="rounded-xl bg-emerald-50/60 border border-emerald-500/15 p-3 text-[11px] space-y-1">
                      <div className="font-semibold text-emerald-900 flex items-center gap-1.5">
                        <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" /> 静态 KEY1 / KEY2 已禁用 (disableLocalAuth=true)
                      </div>
                      <div className="font-mono-tabular text-emerald-800/90">
                        STS 自动续期周期：每 {r.token_renewal_minutes} 分钟（早于 60m 过期窗口）
                      </div>
                    </div>
                  )}

                  {r.security_mode === "key_vault" && (
                    <div className="rounded-xl bg-[#0071E3]/[0.05] border border-[#0071E3]/15 p-3 text-[11px] space-y-1">
                      <div className="font-semibold text-[#1D1D1F]">密钥托管于 Azure Key Vault</div>
                      <div className="font-mono-tabular text-[#515154]">
                        Vault: {r.key_vault_name} · Secret: foundry-{r.name}-key
                      </div>
                      <div className="text-[#86868B]">应用与网关仅通过受控引用读取，研发零明文接触。</div>
                    </div>
                  )}

                  {r.security_mode === "auto_rotation" && (
                    <div className="rounded-xl bg-amber-50/70 border border-amber-500/20 p-3 text-[11px] font-mono-tabular space-y-1">
                      <div className="font-sans font-semibold text-amber-950 flex justify-between">
                        <span>双槽位交替零停机轮换</span>
                        <span>当前承载流量: {r.active_key_slot.toUpperCase()}</span>
                      </div>
                      <div className={r.active_key_slot === "key1" ? "text-[#1D1D1F] font-semibold" : "text-[#86868B]"}>
                        KEY1 {r.active_key_slot === "key1" ? "(在用)" : "(备用)"}: {r.key1_masked}
                      </div>
                      <div className={r.active_key_slot === "key2" ? "text-[#1D1D1F] font-semibold" : "text-[#86868B]"}>
                        KEY2 {r.active_key_slot === "key2" ? "(在用)" : "(备用)"}: {r.key2_masked}
                      </div>
                      <div className="text-[#515154]">自动轮换策略：每 {r.rotation_interval_days} 天</div>
                    </div>
                  )}
                </div>

                {/* Contextual Primary Action Button matching ONLY the active mode */}
                <div className="pt-1">
                  {r.security_mode === "entra_rbac" ? (
                    <ActionButton
                      size="full"
                      variant="secondary"
                      label="刷新并验证 Entra STS 访问令牌"
                      busyLabel="正在请求 Entra STS..."
                      doneLabel="STS 令牌已续期"
                      actionHint="调用 az account get-access-token / Entra OAuth 验证并刷新 60 分钟短期访问令牌"
                      icon={<RefreshCw className="h-3.5 w-3.5 text-emerald-600" />}
                      onClick={() => triggerStsRefresh(r.id)}
                    />
                  ) : r.security_mode === "key_vault" ? (
                    <ActionButton
                      size="full"
                      variant="blue"
                      label="校验 Key Vault 托管连接与轮换备用槽"
                      busyLabel="同步 Key Vault..."
                      doneLabel="Key Vault 已同步"
                      actionHint="生成新备用密钥写入 Key Vault 新版本并校验连通性"
                      icon={<RotateCw className="h-3.5 w-3.5" />}
                      onClick={() => triggerKeyRotation(r.id)}
                    />
                  ) : (
                    <ActionButton
                      size="full"
                      variant="primary"
                      label={`立即执行 6 步零停机切换 (${r.active_key_slot.toUpperCase()} → ${r.active_key_slot === "key1" ? "KEY2" : "KEY1"})`}
                      busyLabel="正在执行 6 步零停机轮换..."
                      doneLabel="已完成切换并销毁旧 Key"
                      actionHint="重生备用槽 -> 写入 Key Vault -> 热重载网关 -> 200 OK 探活 -> 重置旧槽使泄露密钥立即失效"
                      icon={<RotateCw className="h-3.5 w-3.5" />}
                      onClick={() => triggerKeyRotation(r.id)}
                    />
                  )}
                </div>
              </div>
            );
          })}
        </div>

        {rotations.length > 0 && (
          <div className="mt-5 rounded-xl border border-emerald-500/20 bg-emerald-50/40 p-4">
            <div className="text-[12px] font-semibold text-emerald-800">
              最近一次 6 步零停机轮换审计记录 ({rotations[0].resource_name}: {rotations[0].previous_slot.toUpperCase()} → {rotations[0].new_slot.toUpperCase()})
            </div>
            <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
              {rotations[0].steps.map((s) => (
                <div key={s.step} className="rounded-lg bg-white p-2 text-[11px] border border-emerald-500/15">
                  <div className="font-semibold text-[#1D1D1F] flex items-center gap-1">
                    <Check className="h-3 w-3 text-emerald-600" /> {s.step}. {s.name}
                  </div>
                  <div className="mt-0.5 text-[10px] text-[#515154] line-clamp-2">{s.detail}</div>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Layer 2: Fine-Grained Least-Privilege Principal Matrix */}
      <div className="apple-card p-6 space-y-4">
        {oneTimeKeyBanner && (
          <div className="rounded-xl border border-emerald-500/30 bg-emerald-50/70 p-4 flex flex-wrap items-center justify-between gap-3 text-[12px]">
            <div>
              <div className="font-semibold text-emerald-900">
                ✓ 已为 {oneTimeKeyBanner.email} 签发新受控 Virtual Key（仅展示一次 · 数据库仅持久化 SHA-256 哈希）
              </div>
              <code className="mt-1 inline-block rounded bg-white px-2.5 py-1 font-mono-tabular text-[#1D1D1F] border border-black/10">
                {oneTimeKeyBanner.key}
              </code>
            </div>
            <button
              type="button"
              onClick={() => {
                void navigator.clipboard?.writeText(oneTimeKeyBanner.key);
                setOneTimeKeyBanner(null);
              }}
              className="rounded-full bg-[#1D1D1F] px-3.5 py-1.5 text-[11px] font-medium text-white"
            >
              复制密钥并关闭
            </button>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
              第 2 层：员工与业务系统最小权限矩阵 (Downstream Virtual Keys)
              <HelpTip
                term="最小权限原则与 SHA-256 哈希存储"
                what="由于原生 Azure RBAC 只能授权到整个 Foundry 资源（所有模型），平台在此层实现精确到单个模型名、RPM/TPM 与日预算的微隔离。"
                tip="一旦发现某位员工 Token 异常，点击右侧「冻结权限」可在 10ms 内阻断其调用，完全不影响其他同事。"
              />
            </h3>
            <p className="text-[12px] text-[#86868B]">点选下方模型胶囊即可即时增删该身份的模型调用白名单</p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <input
              placeholder="邮箱 (如 dev@contoso.com)"
              value={newEmail}
              onChange={(e) => setNewEmail(e.target.value)}
              className="rounded-full border border-black/10 bg-[#F5F5F7] px-3 py-1.5 text-[12px]"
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
              label="签发最小权限凭证"
              busyLabel="签发中..."
              doneLabel="已签发"
              icon={<UserPlus className="h-3.5 w-3.5" />}
              onClick={addPrincipal}
            />
          </div>
        </div>

        <div className="space-y-3">
          {principals.map((p) => {
            const hasWildcard = p.allowed_models.includes("*");
            return (
              <div
                key={p.id}
                className={`rounded-2xl border p-4 transition ${
                  p.status === "frozen" ? "border-red-500/30 bg-red-50/30" : "border-black/[0.06] bg-white"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className={`h-2 w-2 rounded-full ${p.status === "active" ? "bg-emerald-500" : "bg-red-500"}`} />
                      <span className="text-[14px] font-semibold text-[#1D1D1F]">{p.display_name}</span>
                      <span className="font-mono-tabular text-[12px] text-[#86868B]">{p.email}</span>
                      <span className="rounded-full bg-[#F5F5F7] px-2.5 py-0.5 text-[11px] text-[#515154]">{p.team}</span>
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-3 text-[11px] font-mono-tabular text-[#515154]">
                      <span>Regions: {p.allowed_regions.join(", ")}</span>
                      <span>RPM≤{p.rpm_limit} · TPM≤{p.tpm_limit.toLocaleString()}</span>
                      <span>
                        日预算: {formatUsd(p.spent_today_usd)} / {formatUsd(p.daily_budget_usd)}
                      </span>
                      <span className="inline-flex items-center gap-1 text-[#515154]">
                        <KeyRound className="h-3 w-3" /> {p.virtual_key_masked} (SHA-256)
                      </span>
                      <ActionButton
                        size="sm"
                        variant="secondary"
                        label="重签密钥"
                        busyLabel="生成中..."
                        doneLabel="已重签"
                        actionHint="旧 Virtual Key 立即作废，并生成一次性展示的新密钥"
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

                <div className="mt-3 flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] text-[#86868B] mr-1">已授权模型白名单：</span>
                  <button
                    type="button"
                    onClick={() => void toggleWildcardAllModels(p)}
                    className={`rounded-full px-3 py-0.5 text-[11px] font-medium transition ${
                      hasWildcard
                        ? "bg-emerald-600 text-white shadow-2xs"
                        : "border border-dashed border-black/15 text-[#515154] hover:bg-[#F5F5F7]"
                    }`}
                    title="点击在「全模型通配权限 (*)」与「按单模型精细勾选」之间切换"
                  >
                    {hasWildcard ? "✓ 全部模型通配权限 (All Models *)" : "切换为全模型权限 (*)"}
                  </button>

                  {availableModels.map((m) => {
                    const granted = hasWildcard || p.allowed_models.includes(m);
                    return (
                      <button
                        key={m}
                        type="button"
                        onClick={() => void togglePrincipalModel(p, m)}
                        className={`rounded-full px-2.5 py-0.5 text-[11px] font-mono-tabular transition ${
                          hasWildcard
                            ? "bg-emerald-500/12 text-emerald-800 border border-emerald-500/20"
                            : granted
                            ? "bg-[#1D1D1F] text-white"
                            : "bg-[#F5F5F7] text-[#86868B] hover:bg-black/10"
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
};
