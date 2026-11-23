import React, { useState } from "react";
import { AlertTriangle, Bell, Copy, Check, Play, ShieldBan, Sliders, X } from "lucide-react";
import { apiFetch, formatNumber, formatUsd } from "../lib/api";
import type { LedgerEntry, Principal } from "../types/api";

export const LiveLedgerView: React.FC<{
  entries: LedgerEntry[];
  pricing: Record<string, { input_per_1m: number; cache_read_per_1m: number; cache_write_per_1m: number; output_per_1m: number }>;
  principals: Principal[];
  onRefresh: () => Promise<void>;
}> = ({ entries, pricing, principals, onRefresh }) => {
  const [selected, setSelected] = useState<LedgerEntry | null>(null);
  const [filterRegion, setFilterRegion] = useState("");
  const [simulating, setSimulating] = useState(false);

  const filtered = entries.filter((e) => !filterRegion || e.region === filterRegion);

  const simulateNormalCall = async () => {
    const activeP = principals.find((p) => p.status === "active") || principals[0];
    if (!activeP) return;
    setSimulating(true);
    try {
      await apiFetch("/v1/responses", {
        method: "POST",
        headers: {
          Authorization: `Bearer ${activeP.virtual_key}`,
          "X-Forwarded-For": "103.21.244.18",
          "User-Agent": "codex-cli/1.0.28",
        },
        body: JSON.stringify({
          model: activeP.allowed_models[0] || "gpt-5.4",
          input: "Analyze Azure Foundry telemetry and optimize prompt caching efficiency.",
        }),
      });
      await onRefresh();
    } finally {
      setSimulating(false);
    }
  };

  const simulateTheftAttack = async () => {
    const bob = principals.find((p) => p.email.startsWith("bob")) || principals[0];
    if (!bob) return;
    setSimulating(true);
    try {
      const attackIps = ["103.21.11.8", "185.44.91.2", "45.90.12.77"];
      for (const ip of attackIps) {
        await fetch("/v1/responses", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${bob.virtual_key}`,
            "X-Forwarded-For": ip,
            "User-Agent": "curl/8.7.1-stolen-token",
          },
          body: JSON.stringify({
            model: bob.allowed_models[0] || "gpt-4.1-mini",
            input: "High frequency token scraping attempt",
          }),
        });
      }
      await onRefresh();
    } finally {
      setSimulating(false);
    }
  };

  const freezePrincipalByEmail = async (email: string) => {
    const target = principals.find((p) => p.email === email);
    if (!target) return;
    await apiFetch(`/api/v1/principals/${target.id}`, {
      method: "PATCH",
      body: JSON.stringify({ status: "frozen" }),
    });
    await onRefresh();
  };

  return (
    <div className="space-y-5">
      {/* Top Filter & Live Verification Bar */}
      <div className="apple-card p-4 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <span className="text-[13px] font-semibold text-[#1D1D1F]">5W1H 全链路调用账本</span>
          <select
            value={filterRegion}
            onChange={(e) => setFilterRegion(e.target.value)}
            className="rounded-full border border-black/10 bg-[#F5F5F7] px-3 py-1 text-[12px]"
          >
            <option value="">全部 Foundry Regions</option>
            <option value="eastus2">eastus2</option>
            <option value="swedencentral">swedencentral</option>
            <option value="westus3">westus3</option>
          </select>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={simulating}
            onClick={() => void simulateNormalCall()}
            className="inline-flex items-center gap-1.5 rounded-full bg-[#F5F5F7] px-3.5 py-1.5 text-[12px] font-medium text-[#1D1D1F] hover:bg-black/10"
          >
            <Play className="h-3.5 w-3.5 text-[#0071E3]" /> 发起真实受控调用 (/v1/responses)
          </button>
          <button
            type="button"
            disabled={simulating}
            onClick={() => void simulateTheftAttack()}
            className="inline-flex items-center gap-1.5 rounded-full border border-red-500/25 bg-red-50/70 px-3.5 py-1.5 text-[12px] font-medium text-red-700 hover:bg-red-100"
          >
            <AlertTriangle className="h-3.5 w-3.5" /> 模拟跨国多 IP 盗刷（验证秒级自动熔断）
          </button>
        </div>
      </div>

      {/* Minimalist High-Density Ledger Table */}
      <div className="apple-card overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-[12px]">
            <thead>
              <tr className="border-b border-black/[0.06] bg-[#F5F5F7]/70 text-[11px] uppercase tracking-wider text-[#86868B]">
                <th className="px-4 py-3">时间 (UTC)</th>
                <th className="px-4 py-3">谁调用 (Who)</th>
                <th className="px-4 py-3">来源与终端 (Where)</th>
                <th className="px-4 py-3">鉴权模式</th>
                <th className="px-4 py-3">Region / 模型</th>
                <th className="px-4 py-3">四维 Tokens (In / C-Read / C-Write / Out)</th>
                <th className="px-4 py-3">费用 / 缓存省</th>
                <th className="px-4 py-3 text-right">状态</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-black/[0.05]">
              {filtered.map((item) => (
                <tr
                  key={item.id}
                  onClick={() => setSelected(item)}
                  className="cursor-pointer transition hover:bg-[#F5F5F7]/70"
                >
                  <td className="px-4 py-3 font-mono-tabular text-[#86868B]">
                    {item.timestamp.slice(11, 19)}
                  </td>
                  <td className="px-4 py-3">
                    <div className="font-medium text-[#1D1D1F]">{item.principal_email}</div>
                    <div className="text-[11px] text-[#86868B]">{item.team}</div>
                  </td>
                  <td className="px-4 py-3 font-mono-tabular">
                    <div className="text-[#1D1D1F]">{item.geo_location}</div>
                    <div className="text-[11px] text-[#86868B]">{item.client_ip} · {item.client_tool}</div>
                  </td>
                  <td className="px-4 py-3 font-mono-tabular text-[11px] text-[#515154]">
                    {item.auth_mode}
                  </td>
                  <td className="px-4 py-3 font-mono-tabular">
                    <span className="rounded bg-[#F5F5F7] px-1.5 py-0.5 text-[11px] mr-1">{item.region}</span>
                    <span className="font-medium text-[#1D1D1F]">{item.deployment_name}</span>
                  </td>
                  <td className="px-4 py-3 font-mono-tabular text-[11px]">
                    <span>{formatNumber(item.uncached_input_tokens)}</span>
                    <span className="mx-1 text-[#86868B]">/</span>
                    <span className="text-indigo-600 font-semibold">{formatNumber(item.cache_read_tokens)}</span>
                    <span className="mx-1 text-[#86868B]">/</span>
                    <span className="text-amber-600">{formatNumber(item.cache_write_tokens)}</span>
                    <span className="mx-1 text-[#86868B]">/</span>
                    <span>{formatNumber(item.output_tokens)}</span>
                  </td>
                  <td className="px-4 py-3 font-mono-tabular">
                    <div className="font-semibold text-[#1D1D1F]">{formatUsd(item.cost_usd)}</div>
                    {item.cache_savings_usd > 0 && (
                      <div className="text-[10px] text-emerald-600">省 {formatUsd(item.cache_savings_usd)}</div>
                    )}
                  </td>
                  <td className="px-4 py-3 text-right font-mono-tabular">
                    <span
                      className={`inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-medium ${
                        item.status_code < 400
                          ? "bg-emerald-500/10 text-emerald-700"
                          : "bg-red-500/10 text-red-700"
                      }`}
                    >
                      {item.status_code} · {item.latency_ms}ms
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* Apple Slide-Over Request Inspector Drawer */}
      {selected && (
        <div className="fixed inset-0 z-50 flex justify-end bg-black/20 backdrop-blur-xs" onClick={() => setSelected(null)}>
          <div
            className="h-full w-full max-w-lg bg-white p-6 shadow-2xl overflow-y-auto space-y-5"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between border-b border-black/[0.06] pb-4">
              <div>
                <div className="text-[11px] font-mono-tabular uppercase tracking-wider text-[#86868B]">{selected.id}</div>
                <h3 className="text-[17px] font-semibold text-[#1D1D1F] mt-0.5">请求全链路审计与四维算费单</h3>
              </div>
              <button type="button" onClick={() => setSelected(null)} className="rounded-full p-1 hover:bg-[#F5F5F7]">
                <X className="h-5 w-5 text-[#86868B]" />
              </button>
            </div>

            <div className="grid grid-cols-2 gap-3 text-[12px]">
              <div className="rounded-xl bg-[#F5F5F7] p-3">
                <div className="text-[#86868B]">调用身份 (Who)</div>
                <div className="font-semibold text-[#1D1D1F] mt-0.5">{selected.principal_email}</div>
                <div className="text-[11px] text-[#515154]">{selected.team} · {selected.auth_mode}</div>
              </div>
              <div className="rounded-xl bg-[#F5F5F7] p-3">
                <div className="text-[#86868B]">地理位置与客户端 (Where)</div>
                <div className="font-semibold text-[#1D1D1F] mt-0.5">{selected.geo_location}</div>
                <div className="font-mono-tabular text-[11px] text-[#515154]">{selected.client_ip} · {selected.client_tool}</div>
              </div>
              <div className="rounded-xl bg-[#F5F5F7] p-3">
                <div className="text-[#86868B]">Foundry 目标资源</div>
                <div className="font-semibold text-[#1D1D1F] mt-0.5">{selected.region} / {selected.deployment_name}</div>
                <div className="font-mono-tabular text-[11px] text-[#515154]">{selected.resource_name} ({selected.wire_api})</div>
              </div>
              <div className="rounded-xl bg-[#F5F5F7] p-3">
                <div className="text-[#86868B]">响应时延拆解</div>
                <div className="font-semibold font-mono-tabular text-[#1D1D1F] mt-0.5">TTFT {selected.ttft_ms}ms / 总 {selected.latency_ms}ms</div>
                <div className="font-mono-tabular text-[11px] text-[#515154]">HTTP {selected.status_code}</div>
              </div>
            </div>

            {(() => {
              const rate = pricing[selected.model_name] || {
                input_per_1m: 2.5,
                cache_read_per_1m: 0.25,
                cache_write_per_1m: 2.5,
                output_per_1m: 10.0,
              };
              return (
                <div className="rounded-2xl border border-black/[0.07] p-4 space-y-2.5 text-[12px] font-mono-tabular">
                  <div className="font-sans font-semibold text-[#1D1D1F]">4D Token 计费公式明细</div>
                  <div className="flex justify-between">
                    <span>Uncached Input ({selected.uncached_input_tokens.toLocaleString()} × ${rate.input_per_1m}/1M)</span>
                    <span>${((selected.uncached_input_tokens * rate.input_per_1m) / 1e6).toFixed(6)}</span>
                  </div>
                  <div className="flex justify-between text-indigo-600">
                    <span>Cache Read ({selected.cache_read_tokens.toLocaleString()} × ${rate.cache_read_per_1m}/1M)</span>
                    <span>${((selected.cache_read_tokens * rate.cache_read_per_1m) / 1e6).toFixed(6)}</span>
                  </div>
                  <div className="flex justify-between text-amber-600">
                    <span>Cache Write ({selected.cache_write_tokens.toLocaleString()} × ${rate.cache_write_per_1m}/1M)</span>
                    <span>${((selected.cache_write_tokens * rate.cache_write_per_1m) / 1e6).toFixed(6)}</span>
                  </div>
                  <div className="flex justify-between">
                    <span>Output ({selected.output_tokens.toLocaleString()} [含推理 {selected.reasoning_tokens}] × ${rate.output_per_1m}/1M)</span>
                    <span>${((selected.output_tokens * rate.output_per_1m) / 1e6).toFixed(6)}</span>
                  </div>
                  <div className="border-t border-black/10 pt-2 flex justify-between font-semibold text-[13px] text-[#1D1D1F]">
                    <span>本次实付 / 缓存净省</span>
                    <span>{formatUsd(selected.cost_usd)} (省 {formatUsd(selected.cache_savings_usd)})</span>
                  </div>
                </div>
              );
            })()}

            <div className="flex items-center justify-between pt-2">
              <button
                type="button"
                onClick={() => {
                  void freezePrincipalByEmail(selected.principal_email);
                  setSelected(null);
                }}
                className="inline-flex items-center gap-1.5 rounded-full bg-red-600 px-4 py-2 text-[12px] font-medium text-white hover:bg-red-700"
              >
                <ShieldBan className="h-4 w-4" /> 一键冻结该调用方 ({selected.principal_email})
              </button>
              <button
                type="button"
                onClick={() => setSelected(null)}
                className="rounded-full bg-[#F5F5F7] px-4 py-2 text-[12px] font-medium text-[#1D1D1F]"
              >
                关闭
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

export const FleetAndGuardrailsView: React.FC<{
  codexFleet: Record<string, unknown>;
  alertsData: {
    rules: Array<{
      id: string;
      name: string;
      metric_type: string;
      threshold: number;
      window_minutes: number;
      channels: string[];
      auto_freeze: number;
      auto_rotate_keys: number;
      enabled: number;
    }>;
    events: Array<{
      id: string;
      severity: string;
      title: string;
      detail: string;
      channels_dispatched: string[];
      auto_action_taken: string;
      created_at: string;
    }>;
    channels_config: {
      email_to: string;
      smtp_host: string;
      sms_to: string;
      sms_webhook_url: string;
      teams_webhook_url: string;
    };
  };
  availableModels: string[];
  onRefresh: () => Promise<void>;
}> = ({ codexFleet, alertsData, availableModels, onRefresh }) => {
  const [model, setModel] = useState(String(codexFleet.model || "gpt-5.4"));
  const [effort, setEffort] = useState(String(codexFleet.reasoning_effort || "medium"));
  const [baseUrl, setBaseUrl] = useState(String(codexFleet.base_url || "http://127.0.0.1:8787/v1"));
  const [wireApi, setWireApi] = useState(String(codexFleet.wire_api || "responses"));
  const [copied, setCopied] = useState(false);

  const [emailTo, setEmailTo] = useState(alertsData.channels_config.email_to || "secops@contoso.com");
  const [smsTo, setSmsTo] = useState(alertsData.channels_config.sms_to || "+8613800138000");
  const [teamsUrl, setTeamsUrl] = useState(alertsData.channels_config.teams_webhook_url || "");
  const [savedMsg, setSavedMsg] = useState<string | null>(null);

  const saveCodexFleet = async (e: React.FormEvent) => {
    e.preventDefault();
    await apiFetch("/api/v1/codex/fleet", {
      method: "PUT",
      body: JSON.stringify({
        provider_id: "foundry-guard",
        provider_name: "Azure Foundry (Guard Managed)",
        model,
        reasoning_effort: effort,
        base_url: baseUrl,
        wire_api: wireApi,
        multi_agent: true,
        sync_to_gateway: true,
      }),
    });
    setSavedMsg("Codex 全局参数已保存并递增版本号，终端同步即刻生效！");
    await onRefresh();
  };

  const saveChannelsAndTest = async () => {
    await apiFetch("/api/v1/alerts/channels", {
      method: "PUT",
      body: JSON.stringify({
        email_to: emailTo,
        smtp_host: alertsData.channels_config.smtp_host || "",
        sms_to: smsTo,
        sms_webhook_url: alertsData.channels_config.sms_webhook_url || "",
        teams_webhook_url: teamsUrl,
      }),
    });
    await apiFetch("/api/v1/alerts/test", { method: "POST" });
    setSavedMsg("已保存通知通道并成功触发 Email + 短信 + Teams 连通性测试告警！");
    await onRefresh();
  };

  const syncCommand = `python3 packages/codex-sync/foundry-codex-sync.py --sandbox --server http://127.0.0.1:8787 --email alice@contoso.com`;
  const rollbackCommand = `python3 packages/codex-sync/foundry-codex-sync.py --rollback`;
  const [sandboxStatus, setSandboxStatus] = useState<string | null>(null);

  const runSandboxSync = async () => {
    const res = await apiFetch<{ snapshot_id: string; config_file: string }>("/api/v1/codex/sandbox-sync", { method: "POST" });
    setSandboxStatus(`沙箱同步完成（快照 ${res.snapshot_id}），隔离写入 ${res.config_file}，本机 ~/.codex 未受任何改动。`);
  };

  const runSandboxRollback = async () => {
    try {
      const res = await apiFetch<{ snapshot_id: string }>("/api/v1/codex/sandbox-rollback", { method: "POST" });
      setSandboxStatus(`已一键回滚至快照 ${res.snapshot_id}，配置文件与环境块已精确还原！`);
    } catch (err) {
      setSandboxStatus(`提示：${(err as Error).message}`);
    }
  };

  const tomlPreview = `# Managed by Foundry Guard (revision ${String(codexFleet.revision || 1)})
model = "${model}"
model_provider = "foundry-guard"
model_reasoning_effort = "${effort}"

[model_providers.foundry-guard]
name = "Azure Foundry (Guard Managed)"
base_url = "${baseUrl}"
env_key = "AZURE_API_KEY"
wire_api = "${wireApi}"`;

  return (
    <div className="space-y-6">
      {savedMsg && (
        <div className="apple-card p-3.5 text-[13px] text-emerald-700 bg-emerald-50/70 border-emerald-500/20">
          ✓ {savedMsg}
        </div>
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        {/* 1. Codex Fleet Remote Parameter Management */}
        <form onSubmit={(e) => void saveCodexFleet(e)} className="apple-card p-6 space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Sliders className="h-4 w-4 text-[#0071E3]" />
              <div>
                <h3 className="text-[15px] font-semibold text-[#1D1D1F]">Codex 终端参数远程管控中心</h3>
                <p className="text-[12px] text-[#86868B]">修改参数即刻更新受管 `~/.codex/config.toml` 与网关默认路由</p>
              </div>
            </div>
            <span className="rounded-full bg-[#F5F5F7] px-2.5 py-0.5 text-[11px] font-mono-tabular">
              Rev #{String(codexFleet.revision || 1)}
            </span>
          </div>

          <div className="grid grid-cols-2 gap-3 text-[13px]">
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">默认模型部署</label>
              <select
                value={model}
                onChange={(e) => setModel(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2"
              >
                {availableModels.map((m) => (
                  <option key={m} value={m}>{m}</option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">Reasoning Effort</label>
              <select
                value={effort}
                onChange={(e) => setEffort(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2"
              >
                <option value="low">low</option>
                <option value="medium">medium</option>
                <option value="high">high</option>
              </select>
            </div>
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">受控网关 Base URL</label>
              <input
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular text-[12px]"
              />
            </div>
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">Wire API 协议</label>
              <select
                value={wireApi}
                onChange={(e) => setWireApi(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular text-[12px]"
              >
                <option value="responses">responses (/v1/responses)</option>
                <option value="chat">chat (/v1/chat/completions)</option>
              </select>
            </div>
          </div>

          <pre className="rounded-xl bg-[#1D1D1F] p-3.5 text-[11px] text-white/90 font-mono-tabular overflow-x-auto">
            {tomlPreview}
          </pre>

          <div className="space-y-2 rounded-xl bg-[#F5F5F7] p-3 text-[11px] font-mono-tabular">
            <div className="flex items-center justify-between gap-2">
              <span className="truncate" title={syncCommand}>沙箱测试: {syncCommand}</span>
              <button
                type="button"
                onClick={() => {
                  void navigator.clipboard?.writeText(syncCommand);
                  setCopied(true);
                  setTimeout(() => setCopied(false), 1500);
                }}
                className="shrink-0 inline-flex items-center gap-1 text-[#0071E3]"
              >
                {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />} 复制沙箱命令
              </button>
            </div>
            <div className="text-[#515154]">正式环境一键回滚: {rollbackCommand}</div>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <button
              type="button"
              onClick={() => void runSandboxSync()}
              className="rounded-full border border-black/10 bg-white py-2 text-[12px] font-medium text-[#1D1D1F] hover:bg-[#F5F5F7]"
            >
              沙箱试同步 (不碰真实 ~/.codex)
            </button>
            <button
              type="button"
              onClick={() => void runSandboxRollback()}
              className="rounded-full border border-amber-500/30 bg-amber-50/70 py-2 text-[12px] font-medium text-amber-800 hover:bg-amber-100"
            >
              一键回滚快照验证
            </button>
          </div>

          {sandboxStatus && (
            <div className="rounded-xl bg-[#F5F5F7] px-3 py-2 text-[12px] text-[#1D1D1F]">
              {sandboxStatus}
            </div>
          )}

          <button
            type="submit"
            className="w-full rounded-full bg-[#1D1D1F] py-2.5 text-[13px] font-medium text-white hover:bg-black"
          >
            保存并推送 Codex 全局配置
          </button>
        </form>

        {/* 2. Multi-Channel Alerting & Guardrail Rules */}
        <div className="apple-card p-6 space-y-4">
          <div className="flex items-center gap-2">
            <Bell className="h-4 w-4 text-[#0071E3]" />
            <div>
              <h3 className="text-[15px] font-semibold text-[#1D1D1F]">多通道安全告警与自动熔断策略</h3>
              <p className="text-[12px] text-[#86868B]">支持 Microsoft Teams Adaptive Card · 短信网关 · 邮件实时联动</p>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 text-[12px]">
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">安全告警接收邮箱</label>
              <input
                value={emailTo}
                onChange={(e) => setEmailTo(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular"
              />
            </div>
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">紧急短信通知号码 (ACS / Webhook)</label>
              <input
                value={smsTo}
                onChange={(e) => setSmsTo(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular"
              />
            </div>
            <div className="sm:col-span-2">
              <label className="block text-[11px] text-[#86868B] mb-1">Microsoft Teams Incoming Webhook URL (选填)</label>
              <input
                placeholder="https://contoso.webhook.office.com/webhookb2/..."
                value={teamsUrl}
                onChange={(e) => setTeamsUrl(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular"
              />
            </div>
          </div>

          <button
            type="button"
            onClick={() => void saveChannelsAndTest()}
            className="w-full rounded-full bg-[#0071E3] py-2 text-[12px] font-medium text-white hover:bg-[#0062C4]"
          >
            保存告警通道并发送全渠道测试通知
          </button>

          <div className="divide-y divide-black/[0.05] pt-1">
            {alertsData.rules.map((r) => (
              <div key={r.id} className="py-2.5 flex items-center justify-between text-[12px]">
                <div>
                  <div className="font-medium text-[#1D1D1F]">{r.name}</div>
                  <div className="text-[11px] text-[#86868B] font-mono-tabular">
                    阈值: {r.threshold} ({r.window_minutes}m 窗口) · 渠道: {r.channels.join("+")} · {r.auto_freeze ? "自动冻结账号" : "仅告警"}
                  </div>
                </div>
                <span className="rounded-full bg-emerald-500/10 px-2.5 py-0.5 text-[11px] font-medium text-emerald-700">
                  已启用
                </span>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Recent Alert Audit Log */}
      <div className="apple-card p-6">
        <h3 className="text-[15px] font-semibold text-[#1D1D1F]">实时告警与自动熔断处置流水</h3>
        <div className="mt-3 space-y-2.5">
          {alertsData.events.length === 0 ? (
            <div className="text-[13px] text-[#86868B]">暂无告警记录。可在「全链路账本」点击模拟多 IP 盗刷或点击上方发送测试通知。</div>
          ) : (
            alertsData.events.map((ev) => (
              <div key={ev.id} className="rounded-xl border border-black/[0.06] bg-[#F5F5F7]/50 p-3.5 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="flex items-center gap-2">
                    <span
                      className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${
                        ev.severity === "critical" ? "bg-red-600 text-white" : "bg-amber-500/20 text-amber-800"
                      }`}
                    >
                      {ev.severity}
                    </span>
                    <span className="text-[13px] font-semibold text-[#1D1D1F]">{ev.title}</span>
                  </div>
                  <div className="mt-1 text-[12px] text-[#515154]">{ev.detail}</div>
                </div>
                <div className="text-right font-mono-tabular text-[11px] text-[#86868B]">
                  <div className="text-[#1D1D1F] font-medium">{ev.auto_action_taken}</div>
                  <div>已投递: {ev.channels_dispatched.join(", ")} · {ev.created_at.slice(11, 19)}</div>
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
};
