import React, { useState } from "react";
import { Check, KeyRound, Lock, RefreshCw, RotateCw, Server, Shield, Terminal, Unlock, UserPlus } from "lucide-react";
import { apiFetch, formatUsd } from "../lib/api";
import type { FoundryResource, Principal, SecurityMode } from "../types/api";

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
}

export const GatewaysBootstrapView: React.FC<{
  gateways: GatewayNode[];
  onRefresh: () => Promise<void>;
}> = ({ gateways, onRefresh }) => {
  const [targetType, setTargetType] = useState<"local" | "ssh">("local");
  const [sshHost, setSshHost] = useState("ubuntu@10.0.1.24");
  const [sshPort, setSshPort] = useState(22);
  const [engine, setEngine] = useState<"litellm" | "newapi">("litellm");
  const [mode, setMode] = useState<"auto" | "check-only" | "provision">("auto");
  const [port, setPort] = useState(4000);
  const [dryRun, setDryRun] = useState(true);
  const [running, setRunning] = useState(false);
  const [lastReport, setLastReport] = useState<Record<string, unknown> | null>(null);

  const runBootstrap = async (e: React.FormEvent) => {
    e.preventDefault();
    setRunning(true);
    try {
      const res = await apiFetch<Record<string, unknown>>("/api/v1/gateways/bootstrap", {
        method: "POST",
        body: JSON.stringify({
          target_type: targetType,
          ssh_host: targetType === "ssh" ? sshHost : null,
          ssh_port: sshPort,
          engine,
          mode,
          port,
          dry_run: dryRun,
          wire_foundry_channels: true,
        }),
      });
      setLastReport(res);
      await onRefresh();
    } catch (err) {
      setLastReport({ error: (err as Error).message });
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-5">
        <form onSubmit={(e) => void runBootstrap(e)} className="apple-card p-6 space-y-4 lg:col-span-2">
          <div className="flex items-center gap-2">
            <Server className="h-4 w-4 text-[#0071E3]" />
            <div>
              <h3 className="text-[15px] font-semibold text-[#1D1D1F]">NewAPI / LiteLLM 跨平台幂等部署器</h3>
              <p className="text-[12px] text-[#86868B]">支持 Ubuntu Linux 与 macOS · 存在则自动纳管跳过安装</p>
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

          <div className="grid grid-cols-2 gap-2 rounded-xl bg-[#F5F5F7] p-1 text-[12px]">
            <button
              type="button"
              onClick={() => setTargetType("local")}
              className={`rounded-lg py-1.5 font-medium transition ${targetType === "local" ? "bg-white shadow-sm text-[#1D1D1F]" : "text-[#86868B]"}`}
            >
              本机环境 (macOS/Linux)
            </button>
            <button
              type="button"
              onClick={() => setTargetType("ssh")}
              className={`rounded-lg py-1.5 font-medium transition ${targetType === "ssh" ? "bg-white shadow-sm text-[#1D1D1F]" : "text-[#86868B]"}`}
            >
              远程主机 (Agentless SSH)
            </button>
          </div>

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

          <label className="flex items-center gap-2 text-[12px] text-[#515154]">
            <input type="checkbox" checked={dryRun} onChange={(e) => setDryRun(e.target.checked)} />
            安全预演模式（若不存在仅生成 Compose 与渠道配置，不拉取大镜像）
          </label>

          <button
            type="submit"
            disabled={running}
            className="w-full rounded-full bg-[#1D1D1F] py-2.5 text-[13px] font-medium text-white hover:bg-black disabled:opacity-50"
          >
            {running ? "正在探测目标主机并执行幂等流水线..." : `一键检测并部署 / 纳管 ${engine.toUpperCase()}`}
          </button>
        </form>

        <div className="apple-card p-6 lg:col-span-3 flex flex-col justify-between space-y-4">
          <div>
            <div className="flex items-center justify-between">
              <h3 className="text-[15px] font-semibold text-[#1D1D1F]">幂等检测流水线与已纳管网关节点</h3>
              <Terminal className="h-4 w-4 text-[#86868B]" />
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
                  点击左侧按钮扫描本机或远程 Ubuntu / macOS 节点。若环境已有 NewAPI 或 LiteLLM 将自动跳过安装并无损纳管。
                </div>
              ) : (
                gateways.map((gw) => (
                  <div key={gw.id} className="rounded-xl border border-black/[0.06] bg-[#F5F5F7]/60 p-4 flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="h-2 w-2 rounded-full bg-emerald-500" />
                        <span className="text-[14px] font-semibold text-[#1D1D1F]">{gw.name}</span>
                        <span className="rounded-full bg-white px-2.5 py-0.5 text-[11px] font-mono-tabular border border-black/[0.06]">
                          {gw.skipped_install ? "✓ 已存在 · 跳过重复安装 (Adopted)" : "✓ 全新构建就绪"}
                        </span>
                      </div>
                      <div className="mt-1 text-[12px] text-[#515154] font-mono-tabular">
                        OS: {gw.os_family} · Endpoint: {gw.endpoint} · Responses API: {gw.responses_api_ready ? "Ready" : "Legacy"}
                      </div>
                    </div>
                    <div className="text-right text-[12px]">
                      <div className="font-semibold text-[#1D1D1F]">已注入 {gw.synced_models_count} 个 Foundry 模型</div>
                      <div className="text-[11px] text-[#86868B] font-mono-tabular">{gw.detected_version}</div>
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>

          <div className="rounded-xl bg-[#F5F5F7] p-3.5 text-[12px] text-[#515154]">
            命令行独立一键调用：<code className="font-mono-tabular text-[#1D1D1F]">./packages/bootstrap/bootstrap-gateway.sh --engine litellm --mode auto</code>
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
  onRefresh: () => Promise<void>;
}> = ({ resources, principals, rotations, availableModels, onRefresh }) => {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [newEmail, setNewEmail] = useState("");
  const [newName, setNewName] = useState("");
  const [newTeam, setNewTeam] = useState("AI Product");
  const [oneTimeKeyBanner, setOneTimeKeyBanner] = useState<{ email: string; key: string } | null>(null);

  const switchSecurityMode = async (resourceId: string, mode: SecurityMode) => {
    setBusyId(resourceId);
    try {
      await apiFetch(`/api/v1/foundry/resources/${resourceId}/security-mode`, {
        method: "PATCH",
        body: JSON.stringify({
          security_mode: mode,
          disable_local_auth: mode === "entra_rbac",
          token_renewal_minutes: 45,
          rotation_interval_days: 14,
        }),
      });
      await onRefresh();
    } finally {
      setBusyId(null);
    }
  };

  const triggerKeyRotation = async (resourceId: string) => {
    setBusyId(resourceId + "-rot");
    try {
      await apiFetch(`/api/v1/foundry/resources/${resourceId}/rotate-keys`, { method: "POST" });
      await onRefresh();
    } finally {
      setBusyId(null);
    }
  };

  const triggerStsRefresh = async (resourceId: string) => {
    setBusyId(resourceId + "-sts");
    try {
      await apiFetch(`/api/v1/foundry/resources/${resourceId}/refresh-sts-token`, { method: "POST" });
      await onRefresh();
    } finally {
      setBusyId(null);
    }
  };

  const togglePrincipalModel = async (p: Principal, model: string) => {
    const exists = p.allowed_models.includes(model);
    const nextModels = exists ? p.allowed_models.filter((m) => m !== model) : [...p.allowed_models, model];
    await apiFetch(`/api/v1/principals/${p.id}`, {
      method: "PATCH",
      body: JSON.stringify({ allowed_models: nextModels }),
    });
    await onRefresh();
  };

  const toggleFreeze = async (p: Principal) => {
    await apiFetch(`/api/v1/principals/${p.id}`, {
      method: "PATCH",
      body: JSON.stringify({ status: p.status === "active" ? "frozen" : "active" }),
    });
    await onRefresh();
  };

  const addPrincipal = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newEmail.trim()) return;
    const created = await apiFetch<{ email: string; virtual_key: string }>("/api/v1/principals", {
      method: "POST",
      body: JSON.stringify({
        email: newEmail.trim(),
        display_name: newName.trim() || newEmail.split("@")[0],
        team: newTeam,
        auth_mode: "entra_rbac",
        allowed_regions: ["eastus", "eastus2", "swedencentral"],
        allowed_models: ["gpt-6.2-sol", "gpt-4.1-mini"],
        rpm_limit: 60,
        tpm_limit: 100000,
        daily_budget_usd: 20.0,
      }),
    });
    setOneTimeKeyBanner({ email: created.email, key: created.virtual_key });
    setNewEmail("");
    setNewName("");
    await onRefresh();
  };

  const rotatePrincipalVirtualKey = async (p: Principal) => {
    const rotated = await apiFetch<{ email: string; one_time_virtual_key: string }>(`/api/v1/principals/${p.id}/rotate-key`, {
      method: "POST",
    });
    setOneTimeKeyBanner({ email: rotated.email, key: rotated.one_time_virtual_key });
    await onRefresh();
  };

  return (
    <div className="space-y-6">
      {/* 1. Three Security Modes & Dual-Key Rotation Control */}
      <div className="apple-card p-6">
        <div className="flex items-center justify-between">
          <div>
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">Foundry 资源三重安全鉴权与零停机轮换引擎</h3>
            <p className="text-[12px] text-[#86868B]">按资源独立选择：Entra ID 60m 动态令牌续期 · Key Vault 隔离 · 双 Key 自动轮换</p>
          </div>
          <Shield className="h-4 w-4 text-[#0071E3]" />
        </div>

        <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-3">
          {resources.map((r) => (
            <div key={r.id} className="rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/55 p-4 space-y-3.5">
              <div className="flex items-start justify-between">
                <div>
                  <div className="text-[14px] font-semibold text-[#1D1D1F]">{r.name}</div>
                  <div className="text-[11px] font-mono-tabular text-[#86868B]">{r.region} ·KV: {r.key_vault_name}</div>
                </div>
                <span className="rounded-full bg-white px-2.5 py-0.5 text-[11px] font-mono-tabular border border-black/[0.06]">
                  Active: {r.active_key_slot.toUpperCase()}
                </span>
              </div>

              {/* Segmented Security Mode Selector */}
              <div className="grid grid-cols-3 gap-1 rounded-xl bg-black/[0.05] p-1 text-[11px]">
                {(
                  [
                    ["entra_rbac", "Entra RBAC"],
                    ["key_vault", "Key Vault"],
                    ["auto_rotation", "自动轮换"],
                  ] as const
                ).map(([m, label]) => (
                  <button
                    key={m}
                    type="button"
                    disabled={busyId === r.id}
                    onClick={() => void switchSecurityMode(r.id, m)}
                    className={`rounded-lg py-1.5 font-medium transition ${
                      r.security_mode === m ? "bg-white text-[#1D1D1F] shadow-sm" : "text-[#515154]"
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>

              <div className="space-y-1 text-[11px] font-mono-tabular text-[#515154] bg-white/80 rounded-xl p-2.5">
                <div>KEY1: {r.key1_masked}</div>
                <div>KEY2: {r.key2_masked}</div>
                <div>STS 续期: 每 {r.token_renewal_minutes}m · disableLocalAuth={r.disable_local_auth ? "true" : "false"}</div>
              </div>

              <div className="flex items-center gap-2 pt-1">
                <button
                  type="button"
                  disabled={busyId === r.id + "-sts"}
                  onClick={() => void triggerStsRefresh(r.id)}
                  className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-full border border-black/10 bg-white py-1.5 text-[11px] font-medium text-[#1D1D1F] hover:bg-[#F5F5F7]"
                >
                  <RefreshCw className="h-3 w-3" /> 刷新 STS 令牌
                </button>
                <button
                  type="button"
                  disabled={busyId === r.id + "-rot"}
                  onClick={() => void triggerKeyRotation(r.id)}
                  className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-full bg-[#1D1D1F] py-1.5 text-[11px] font-medium text-white hover:bg-black"
                >
                  <RotateCw className="h-3 w-3" /> 零停机双Key轮换
                </button>
              </div>
            </div>
          ))}
        </div>

        {rotations.length > 0 && (
          <div className="mt-5 rounded-xl border border-emerald-500/20 bg-emerald-50/40 p-4">
            <div className="text-[12px] font-semibold text-emerald-800">
              最近一次零停机轮换流水 ({rotations[0].resource_name}: {rotations[0].previous_slot.toUpperCase()} → {rotations[0].new_slot.toUpperCase()})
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

      {/* 2. Fine-Grained Least-Privilege Principal Matrix */}
      <div className="apple-card p-6 space-y-4">
        {oneTimeKeyBanner && (
          <div className="rounded-xl border border-emerald-500/30 bg-emerald-50/70 p-4 flex flex-wrap items-center justify-between gap-3 text-[12px]">
            <div>
              <div className="font-semibold text-emerald-900">
                ✓ 已为 {oneTimeKeyBanner.email} 签发新受控密钥（仅展示一次 · 数据库仅存 SHA-256 哈希摘要）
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
              复制并关闭
            </button>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">精细化用户权限矩阵（最小权限原则）</h3>
            <p className="text-[12px] text-[#86868B]">精确控制每位成员允许访问的 Foundry Region 与具体模型部署，实时签发独立受控凭证</p>
          </div>
          <form onSubmit={(e) => void addPrincipal(e)} className="flex flex-wrap items-center gap-2">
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
            <button
              type="submit"
              className="inline-flex items-center gap-1 rounded-full bg-[#0071E3] px-3.5 py-1.5 text-[12px] font-medium text-white hover:bg-[#0062C4]"
            >
              <UserPlus className="h-3.5 w-3.5" /> 授予最小权限
            </button>
          </form>
        </div>

        <div className="space-y-3">
          {principals.map((p) => (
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
                    <button
                      type="button"
                      onClick={() => void rotatePrincipalVirtualKey(p)}
                      className="text-[#0071E3] hover:underline"
                    >
                      轮换重签密钥
                    </button>
                  </div>
                </div>

                <button
                  type="button"
                  onClick={() => void toggleFreeze(p)}
                  className={`inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-[12px] font-medium ${
                    p.status === "active"
                      ? "border border-red-500/25 text-red-600 hover:bg-red-50"
                      : "bg-emerald-600 text-white hover:bg-emerald-700"
                  }`}
                >
                  {p.status === "active" ? (
                    <>
                      <Lock className="h-3.5 w-3.5" /> 冻结权限
                    </>
                  ) : (
                    <>
                      <Unlock className="h-3.5 w-3.5" /> 解除冻结
                    </>
                  )}
                </button>
              </div>

              <div className="mt-3 flex flex-wrap items-center gap-1.5">
                <span className="text-[11px] text-[#86868B] mr-1">允许访问模型（点击增删）：</span>
                {availableModels.map((m) => {
                  const granted = p.allowed_models.includes(m);
                  return (
                    <button
                      key={m}
                      type="button"
                      onClick={() => void togglePrincipalModel(p, m)}
                      className={`rounded-full px-2.5 py-0.5 text-[11px] font-mono-tabular transition ${
                        granted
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
          ))}
        </div>
      </div>
    </div>
  );
};
