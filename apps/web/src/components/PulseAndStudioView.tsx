import React, { useState } from "react";
import { ArrowUpRight, CheckCircle2, Cpu, Layers, Plus, ShieldAlert, ShieldCheck, Sparkles } from "lucide-react";
import { apiFetch, formatNumber, formatUsd } from "../lib/api";
import type { PulseSummary, QuotaCell, SecurityMode, Watermark } from "../types/api";

export const PulseView: React.FC<{
  pulse: PulseSummary;
  onRefresh: () => Promise<void>;
}> = ({ pulse, onRefresh }) => {
  const [fixingId, setFixingId] = useState<string | null>(null);
  const w = pulse.window_24h;
  const total4d = Math.max(1, w.uncached_input_tokens + w.cache_read_tokens + w.cache_write_tokens + w.output_tokens);

  const handleQuickFix = async (resourceId: string, action: string) => {
    setFixingId(resourceId + action);
    try {
      if (action === "enable_diagnostics") {
        await apiFetch(`/api/v1/foundry/resources/${resourceId}/enable-diagnostics`, { method: "POST" });
      } else {
        await apiFetch(`/api/v1/foundry/resources/${resourceId}/security-mode`, {
          method: "PATCH",
          body: JSON.stringify({ security_mode: "entra_rbac", disable_local_auth: true, token_renewal_minutes: 45, rotation_interval_days: 14 }),
        });
      }
      await onRefresh();
    } finally {
      setFixingId(null);
    }
  };

  return (
    <div className="space-y-6">
      {/* Top 4 Minimalist Metric Cards */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="apple-card p-5">
          <div className="flex items-center justify-between text-[12px] font-medium text-[#86868B]">
            <span>Security Posture · 安全评分</span>
            <ShieldCheck className="h-4 w-4 text-emerald-600" />
          </div>
          <div className="mt-2 flex items-baseline gap-2">
            <span className="text-3xl font-semibold tracking-tight font-mono-tabular text-[#1D1D1F]">
              {pulse.security_score}
            </span>
            <span className="text-[12px] text-[#86868B]">/ 100</span>
          </div>
          <p className="mt-2 text-[12px] text-[#515154]">
            {pulse.security_findings.length === 0 ? "全部 Foundry 资源均已加固" : `${pulse.security_findings.length} 项安全基线可一键收敛`}
          </p>
        </div>

        <div className="apple-card p-5">
          <div className="flex items-center justify-between text-[12px] font-medium text-[#86868B]">
            <span>24h Real Spend · 实付费用</span>
            <span className="rounded-full bg-indigo-50 px-2 py-0.5 text-[11px] font-medium text-indigo-600 font-mono-tabular">
              省 {formatUsd(w.cache_savings_usd)}
            </span>
          </div>
          <div className="mt-2 flex items-baseline gap-2">
            <span className="text-3xl font-semibold tracking-tight font-mono-tabular text-[#1D1D1F]">
              {formatUsd(w.total_cost_usd)}
            </span>
            <span className="text-[12px] line-through text-[#86868B] font-mono-tabular">
              {formatUsd(w.baseline_cost_usd)}
            </span>
          </div>
          <p className="mt-2 text-[12px] text-[#515154]">
            Prompt 缓存读取命中率 <span className="font-mono-tabular font-semibold text-[#1D1D1F]">{w.cache_hit_rate_pct}%</span>
          </p>
        </div>

        <div className="apple-card p-5">
          <div className="flex items-center justify-between text-[12px] font-medium text-[#86868B]">
            <span>Total Volume · 四维总吞吐</span>
            <Layers className="h-4 w-4 text-[#0071E3]" />
          </div>
          <div className="mt-2 flex items-baseline gap-2">
            <span className="text-3xl font-semibold tracking-tight font-mono-tabular text-[#1D1D1F]">
              {formatNumber(w.total_tokens)}
            </span>
            <span className="text-[12px] text-[#86868B] font-mono-tabular">{w.total_requests} reqs</span>
          </div>
          <p className="mt-2 text-[12px] text-[#515154]">
            含推理思考 <span className="font-mono-tabular font-medium">{formatNumber(w.reasoning_tokens)}</span> tokens
          </p>
        </div>

        <div className="apple-card p-5">
          <div className="flex items-center justify-between text-[12px] font-medium text-[#86868B]">
            <span>Active Defense · 拦截与告警</span>
            <ShieldAlert className={`h-4 w-4 ${w.blocked_or_error_count > 0 ? "text-amber-500" : "text-emerald-600"}`} />
          </div>
          <div className="mt-2 flex items-baseline gap-2">
            <span className="text-3xl font-semibold tracking-tight font-mono-tabular text-[#1D1D1F]">
              {w.blocked_or_error_count}
            </span>
            <span className="text-[12px] text-[#86868B]">次越权/异常阻断</span>
          </div>
          <p className="mt-2 text-[12px] text-[#515154]">
            24h 触发多通道安全告警 <span className="font-mono-tabular font-semibold">{w.alerts_triggered}</span> 次
          </p>
        </div>
      </div>

      {/* Actionable Posture Banner (Only if findings exist) */}
      {pulse.security_findings.length > 0 && (
        <div className="apple-card p-4 border-l-4 border-l-amber-500 flex flex-col gap-2.5">
          <div className="text-[12px] font-semibold uppercase tracking-wider text-amber-700">
            待加固基线建议 · One-Click Remediation
          </div>
          <div className="divide-y divide-black/[0.05]">
            {pulse.security_findings.map((f) => (
              <div key={f.resource_id + f.action} className="flex flex-wrap items-center justify-between gap-3 py-2 first:pt-0 last:pb-0">
                <span className="text-[13px] text-[#1D1D1F]">{f.issue}</span>
                <button
                  type="button"
                  disabled={fixingId === f.resource_id + f.action}
                  onClick={() => void handleQuickFix(f.resource_id, f.action)}
                  className="rounded-full bg-[#1D1D1F] px-3.5 py-1 text-[12px] font-medium text-white hover:bg-black disabled:opacity-50"
                >
                  {fixingId === f.resource_id + f.action ? "加固中..." : "一键加固"}
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* 4D Cache Token Distribution Card */}
      <div className="apple-card p-6">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">4D Token 缓存与计费结构拆解</h3>
            <p className="text-[12px] text-[#86868B]">精准区分常规输入、缓存命中读取（Read）、缓存创建写入（Write）与模型输出</p>
          </div>
          <span className="text-[12px] font-mono-tabular text-[#515154]">
            Total {formatNumber(w.total_tokens)} tokens
          </span>
        </div>

        <div className="mt-4 flex h-3.5 w-full overflow-hidden rounded-full bg-[#F5F5F7]">
          <div
            style={{ width: `${(w.uncached_input_tokens / total4d) * 100}%` }}
            className="bg-[#1D1D1F] transition-all"
            title="Uncached Input"
          />
          <div
            style={{ width: `${(w.cache_read_tokens / total4d) * 100}%` }}
            className="bg-indigo-500 transition-all"
            title="Cache Read"
          />
          <div
            style={{ width: `${(w.cache_write_tokens / total4d) * 100}%` }}
            className="bg-amber-500 transition-all"
            title="Cache Write"
          />
          <div
            style={{ width: `${(w.output_tokens / total4d) * 100}%` }}
            className="bg-[#0071E3] transition-all"
            title="Output"
          />
        </div>

        <div className="mt-4 grid grid-cols-2 gap-4 sm:grid-cols-4">
          <div className="rounded-xl bg-[#F5F5F7]/70 p-3">
            <div className="flex items-center gap-1.5 text-[11px] text-[#86868B]">
              <span className="h-2 w-2 rounded-full bg-[#1D1D1F]" /> Uncached Input
            </div>
            <div className="mt-1 text-[16px] font-semibold font-mono-tabular">{formatNumber(w.uncached_input_tokens)}</div>
          </div>
          <div className="rounded-xl bg-[#F5F5F7]/70 p-3">
            <div className="flex items-center gap-1.5 text-[11px] text-[#86868B]">
              <span className="h-2 w-2 rounded-full bg-indigo-500" /> Cache Read (省费主力)
            </div>
            <div className="mt-1 text-[16px] font-semibold font-mono-tabular text-indigo-600">{formatNumber(w.cache_read_tokens)}</div>
          </div>
          <div className="rounded-xl bg-[#F5F5F7]/70 p-3">
            <div className="flex items-center gap-1.5 text-[11px] text-[#86868B]">
              <span className="h-2 w-2 rounded-full bg-amber-500" /> Cache Write (构建写)
            </div>
            <div className="mt-1 text-[16px] font-semibold font-mono-tabular">{formatNumber(w.cache_write_tokens)}</div>
          </div>
          <div className="rounded-xl bg-[#F5F5F7]/70 p-3">
            <div className="flex items-center gap-1.5 text-[11px] text-[#86868B]">
              <span className="h-2 w-2 rounded-full bg-[#0071E3]" /> Output + Reasoning
            </div>
            <div className="mt-1 text-[16px] font-semibold font-mono-tabular">{formatNumber(w.output_tokens)}</div>
          </div>
        </div>
      </div>

      {/* Live Region x Deployment TPM / RPM Watermarks + Top Callers */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="apple-card p-6 lg:col-span-2">
          <div className="flex items-center justify-between">
            <div>
              <h3 className="text-[15px] font-semibold text-[#1D1D1F]">各 Region 模型 TPM / RPM 实时限额水位</h3>
              <p className="text-[12px] text-[#86868B]">基于 Azure 分配容量与实时滑动窗口吞吐测算</p>
            </div>
          </div>

          <div className="mt-4 space-y-4">
            {pulse.watermarks.map((wm) => (
              <div key={wm.id} className="space-y-1.5">
                <div className="flex flex-wrap items-center justify-between gap-2 text-[13px]">
                  <div className="flex items-center gap-2">
                    <span className="rounded-md bg-[#F5F5F7] px-2 py-0.5 text-[11px] font-mono-tabular text-[#515154]">
                      {wm.region}
                    </span>
                    <span className="font-medium text-[#1D1D1F]">{wm.deployment_name}</span>
                    {wm.is_voice_brain === 1 && (
                      <span className="inline-flex items-center gap-1 rounded-full bg-[#0071E3]/10 px-2 py-0.5 text-[10px] font-medium text-[#0071E3]">
                        <Sparkles className="h-2.5 w-2.5" /> 语音大脑
                      </span>
                    )}
                  </div>
                  <div className="font-mono-tabular text-[12px] text-[#515154]">
                    TPM {formatNumber(wm.live_tpm)} / {formatNumber(wm.allocated_tpm)} ({wm.tpm_utilization_pct}%) · RPM {wm.live_rpm}/{wm.allocated_rpm} · TTFT {wm.avg_ttft_ms}ms
                  </div>
                </div>
                <div className="h-2 w-full overflow-hidden rounded-full bg-[#F5F5F7]">
                  <div
                    style={{ width: `${Math.max(3, wm.tpm_utilization_pct)}%` }}
                    className={`h-full rounded-full transition-all ${
                      wm.tpm_utilization_pct >= 85
                        ? "bg-red-500"
                        : wm.tpm_utilization_pct >= 65
                        ? "bg-amber-500"
                        : "bg-emerald-500"
                    }`}
                  />
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className="apple-card p-6 flex flex-col justify-between space-y-6">
          <div>
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">Top 调用身份排行</h3>
            <p className="text-[12px] text-[#86868B]">按实付美元成本归因</p>
            <div className="mt-4 divide-y divide-black/[0.05]">
              {pulse.top_callers.map((c) => (
                <div key={c.principal_email} className="flex items-center justify-between py-2.5">
                  <div>
                    <div className="text-[13px] font-medium text-[#1D1D1F]">{c.principal_email}</div>
                    <div className="text-[11px] text-[#86868B]">{c.team} · {c.calls} calls</div>
                  </div>
                  <div className="text-right font-mono-tabular">
                    <div className="text-[13px] font-semibold text-[#1D1D1F]">{formatUsd(c.cost_usd)}</div>
                    <div className="text-[11px] text-[#86868B]">{formatNumber(c.tokens)} tok</div>
                  </div>
                </div>
              ))}
            </div>
          </div>

          <div className="border-t border-black/[0.06] pt-4">
            <div className="text-[12px] font-medium text-[#86868B] mb-2">Foundry Region 成本分布</div>
            <div className="space-y-1.5">
              {pulse.by_region.map((r) => (
                <div key={r.region} className="flex items-center justify-between text-[12px]">
                  <span className="font-mono-tabular text-[#515154]">{r.region}</span>
                  <span className="font-mono-tabular font-medium text-[#1D1D1F]">
                    {r.calls} calls · {formatUsd(r.cost_usd)}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};

export const FoundryStudioView: React.FC<{
  quotas: QuotaCell[];
  deployments: Watermark[];
  onRefresh: () => Promise<void>;
}> = ({ quotas, deployments, onRefresh }) => {
  const [region, setRegion] = useState("swedencentral");
  const [modelName, setModelName] = useState("gpt-5.4");
  const [deploymentName, setDeploymentName] = useState("gpt-5.4-prod-eu");
  const [capacityK, setCapacityK] = useState(150);
  const [secMode, setSecMode] = useState<SecurityMode>("entra_rbac");
  const [syncCodex, setSyncCodex] = useState(true);
  const [voiceBrain, setVoiceBrain] = useState(false);
  const [creating, setCreating] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);

  const handleSelectCell = (q: QuotaCell) => {
    setRegion(q.region);
    setModelName(q.model_family);
    setDeploymentName(`${q.model_family}-${q.region}`);
    setCapacityK(Math.min(150, Math.max(20, q.available_tpm_k)));
  };

  const handleProvision = async (e: React.FormEvent) => {
    e.preventDefault();
    setCreating(true);
    setFeedback(null);
    try {
      const res = await apiFetch<{
        region: string;
        auto_switched_region: boolean;
        deployment_name: string;
        capacity_tpm_k: number;
      }>("/api/v1/foundry/deployments", {
        method: "POST",
        body: JSON.stringify({
          region,
          deployment_name: deploymentName,
          model_name: modelName,
          capacity_tpm_k: capacityK,
          security_mode: secMode,
          enable_diagnostics: true,
          sync_gateway: true,
          sync_codex: syncCodex,
          set_as_voice_brain: voiceBrain,
        }),
      });
      setFeedback(
        res.auto_switched_region
          ? `已智能切换至配额充足的 ${res.region} 并创建部署 ${res.deployment_name} (${res.capacity_tpm_k}K TPM)，已同步网关与日志！`
          : `已在 ${res.region} 成功创建部署 ${res.deployment_name} (${res.capacity_tpm_k}K TPM) 并完成全链路装配！`
      );
      await onRefresh();
    } catch (err) {
      setFeedback(`错误：${(err as Error).message}`);
    } finally {
      setCreating(false);
    }
  };

  const handleScale = async (depId: string, nextK: number) => {
    if (nextK < 10) return;
    await apiFetch(`/api/v1/foundry/deployments/${depId}`, {
      method: "PATCH",
      body: JSON.stringify({ capacity_tpm_k: nextK }),
    });
    await onRefresh();
  };

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        {/* Left 2 cols: Region x Model Available Quota Radar */}
        <div className="apple-card p-6 lg:col-span-2">
          <div className="flex items-center justify-between">
            <div>
              <h3 className="text-[15px] font-semibold text-[#1D1D1F]">Azure Foundry 全球 Region 剩余 TPM 配额雷达</h3>
              <p className="text-[12px] text-[#86868B]">点击任意配额单元格自动带入右侧创建表单（若配额不足系统将自动跨区优选）</p>
            </div>
            <Cpu className="h-4 w-4 text-[#86868B]" />
          </div>

          <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2 md:grid-cols-3">
            {quotas.map((q) => {
              const selected = q.region === region && q.model_family === modelName;
              return (
                <button
                  key={`${q.region}-${q.model_family}`}
                  type="button"
                  onClick={() => handleSelectCell(q)}
                  className={`rounded-xl border p-3.5 text-left transition ${
                    selected
                      ? "border-[#0071E3] bg-[#0071E3]/[0.04] ring-1 ring-[#0071E3]"
                      : "border-black/[0.06] bg-[#F5F5F7]/50 hover:bg-white"
                  }`}
                >
                  <div className="flex items-center justify-between text-[11px] font-mono-tabular text-[#86868B]">
                    <span>{q.region}</span>
                    <span>{q.sku}</span>
                  </div>
                  <div className="mt-1 text-[13px] font-semibold text-[#1D1D1F]">{q.model_family}</div>
                  <div className="mt-2 flex items-baseline justify-between font-mono-tabular">
                    <span className={`text-[14px] font-semibold ${q.available_tpm_k >= 150 ? "text-emerald-600" : "text-amber-600"}`}>
                      {q.available_tpm_k}K 可用
                    </span>
                    <span className="text-[11px] text-[#86868B]">总 {q.total_tpm_k}K</span>
                  </div>
                </button>
              );
            })}
          </div>
        </div>

        {/* Right col: Direct Azure Foundry Model Provisioner */}
        <form onSubmit={(e) => void handleProvision(e)} className="apple-card p-6 space-y-4">
          <div className="flex items-center gap-2">
            <Plus className="h-4 w-4 text-[#0071E3]" />
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">直接创建 Azure Foundry 模型</h3>
          </div>

          <div className="space-y-3 text-[13px]">
            <div>
              <label className="block text-[11px] font-medium text-[#86868B] mb-1">目标 Region</label>
              <select
                value={region}
                onChange={(e) => setRegion(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 text-[13px]"
              >
                <option value="swedencentral">swedencentral (Sweden Central)</option>
                <option value="eastus2">eastus2 (East US 2)</option>
                <option value="westus3">westus3 (West US 3)</option>
                <option value="japaneast">japaneast (Japan East)</option>
              </select>
            </div>

            <div>
              <label className="block text-[11px] font-medium text-[#86868B] mb-1">Foundry 模型家族</label>
              <select
                value={modelName}
                onChange={(e) => {
                  setModelName(e.target.value);
                  setDeploymentName(`${e.target.value}-${region}`);
                }}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 text-[13px]"
              >
                <option value="gpt-5.4">gpt-5.4 (Responses & Reasoning)</option>
                <option value="gpt-4.1-mini">gpt-4.1-mini (Low Latency)</option>
                <option value="gpt-realtime">gpt-realtime (WebRTC Voice)</option>
                <option value="claude-sonnet-4.5">claude-sonnet-4.5 (Foundry Catalog)</option>
                <option value="deepseek-r1">deepseek-r1 (Foundry Catalog)</option>
              </select>
            </div>

            <div>
              <label className="block text-[11px] font-medium text-[#86868B] mb-1">Deployment 名称</label>
              <input
                value={deploymentName}
                onChange={(e) => setDeploymentName(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular text-[13px]"
              />
            </div>

            <div>
              <div className="flex justify-between text-[11px] text-[#86868B] mb-1">
                <span>分配 TPM 配额容量</span>
                <span className="font-mono-tabular font-semibold text-[#1D1D1F]">{capacityK}K TPM ({capacityK * 6} RPM)</span>
              </div>
              <input
                type="range"
                min={20}
                max={500}
                step={10}
                value={capacityK}
                onChange={(e) => setCapacityK(Number(e.target.value))}
                className="w-full accent-[#1D1D1F]"
              />
            </div>

            <div>
              <label className="block text-[11px] font-medium text-[#86868B] mb-1">绑定安全治理模式</label>
              <select
                value={secMode}
                onChange={(e) => setSecMode(e.target.value as SecurityMode)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 text-[13px]"
              >
                <option value="entra_rbac">Entra ID + RBAC (60m STS 免密续期)</option>
                <option value="key_vault">Azure Key Vault + Virtual Key 隔离</option>
                <option value="auto_rotation">双 Key 定时零停机轮换</option>
              </select>
            </div>

            <label className="flex items-center gap-2 text-[12px] text-[#515154]">
              <input type="checkbox" checked={syncCodex} onChange={(e) => setSyncCodex(e.target.checked)} />
              创建后同步更新 Codex 默认模型配置
            </label>

            <label className="flex items-center gap-2 text-[12px] text-[#515154]">
              <input type="checkbox" checked={voiceBrain} onChange={(e) => setVoiceBrain(e.target.checked)} />
              设为本平台自举语音智能体大脑
            </label>
          </div>

          <button
            type="submit"
            disabled={creating}
            className="w-full rounded-full bg-[#1D1D1F] py-2.5 text-[13px] font-medium text-white hover:bg-black disabled:opacity-50"
          >
            {creating ? "正在预检配额并装配..." : "一键在 Azure Foundry 创建并纳管"}
          </button>

          {feedback && (
            <div className="rounded-xl bg-[#F5F5F7] p-3 text-[12px] text-[#1D1D1F] flex items-start gap-2">
              <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 mt-0.5" />
              <span>{feedback}</span>
            </div>
          )}
        </form>
      </div>

      {/* Active Deployments & Live Scaling */}
      <div className="apple-card p-6">
        <h3 className="text-[15px] font-semibold text-[#1D1D1F]">已部署模型与在线 TPM 弹性扩缩容</h3>
        <div className="mt-4 overflow-x-auto">
          <table className="w-full text-left text-[13px]">
            <thead>
              <tr className="border-b border-black/[0.06] text-[11px] uppercase tracking-wider text-[#86868B]">
                <th className="pb-2.5">Deployment</th>
                <th className="pb-2.5">Foundry 资源 & Region</th>
                <th className="pb-2.5">底层模型版本</th>
                <th className="pb-2.5">当前配额 (TPM / RPM)</th>
                <th className="pb-2.5 text-right">快捷扩缩容</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-black/[0.05]">
              {deployments.map((d) => (
                <tr key={d.id}>
                  <td className="py-3 font-medium text-[#1D1D1F]">
                    <div className="flex items-center gap-2">
                      <span>{d.deployment_name}</span>
                      {d.is_voice_brain === 1 && (
                        <span className="rounded-full bg-[#0071E3]/10 px-2 py-0.5 text-[10px] text-[#0071E3]">Voice Brain</span>
                      )}
                    </div>
                  </td>
                  <td className="py-3 font-mono-tabular text-[12px] text-[#515154]">
                    {d.resource_name} · {d.region}
                  </td>
                  <td className="py-3 font-mono-tabular text-[12px] text-[#86868B]">
                    {d.model_name} ({d.model_version})
                  </td>
                  <td className="py-3 font-mono-tabular text-[12px] font-semibold">
                    {d.capacity_tpm_k}K TPM · {d.allocated_rpm} RPM
                  </td>
                  <td className="py-3 text-right space-x-1.5">
                    <button
                      type="button"
                      onClick={() => void handleScale(d.id, Math.max(20, d.capacity_tpm_k - 50))}
                      className="rounded-full border border-black/10 px-2.5 py-0.5 text-[11px] font-mono-tabular hover:bg-[#F5F5F7]"
                    >
                      -50K
                    </button>
                    <button
                      type="button"
                      onClick={() => void handleScale(d.id, d.capacity_tpm_k + 50)}
                      className="rounded-full border border-black/10 px-2.5 py-0.5 text-[11px] font-mono-tabular hover:bg-[#F5F5F7]"
                    >
                      +50K
                    </button>
                    <span className="inline-flex items-center text-[11px] text-[#0071E3] pl-1">
                      Live <ArrowUpRight className="h-3 w-3" />
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
