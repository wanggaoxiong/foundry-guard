import React, { useEffect, useMemo, useState } from "react";
import {
  ArrowUpRight,
  CheckCircle2,
  Cloud,
  Cpu,
  HardDrive,
  Laptop,
  Layers,
  LayoutGrid,
  Plus,
  Search,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Table as TableIcon,
} from "lucide-react";
import { apiFetch, formatNumber, formatUsd } from "../lib/api";
import type {
  CacheMeta,
  FoundryResource,
  LocalEdgeMetrics,
  PulseSummary,
  QuotaCell,
  SecurityMode,
  TabId,
  Watermark,
} from "../types/api";
import { ActionButton, FreshnessBadge, HelpTip, ModuleGuideBanner } from "./ActionPrimitives";

export const PulseView: React.FC<{
  pulse: PulseSummary;
  onRefreshPulse: () => Promise<void>;
  onForceCloudSync: () => Promise<void>;
  onNavigateTab: (tab: TabId) => void;
}> = ({ pulse, onRefreshPulse, onForceCloudSync, onNavigateTab }) => {
  const [domain, setDomain] = useState<"cloud" | "local">("cloud");
  const [localEdge, setLocalEdge] = useState<LocalEdgeMetrics | null>(null);

  useEffect(() => {
    if (domain === "local" && !localEdge) {
      void apiFetch<LocalEdgeMetrics>("/api/v1/pulse/local-edge").then(setLocalEdge);
    }
  }, [domain, localEdge]);

  const refreshLocalEdge = async () => {
    const data = await apiFetch<LocalEdgeMetrics>("/api/v1/pulse/local-edge");
    setLocalEdge(data);
  };

  const w = pulse.window_24h;
  const total4d = Math.max(1, w.uncached_input_tokens + w.cache_read_tokens + w.cache_write_tokens + w.output_tokens);

  const handleQuickFix = async (resourceId: string, action: string) => {
    if (action === "enable_diagnostics") {
      await apiFetch(`/api/v1/foundry/resources/${resourceId}/enable-diagnostics`, { method: "POST" });
    } else {
      await apiFetch(`/api/v1/foundry/resources/${resourceId}/security-mode`, {
        method: "PATCH",
        body: JSON.stringify({
          security_mode: "entra_rbac",
          disable_local_auth: true,
          token_renewal_minutes: 45,
          rotation_interval_days: 14,
        }),
      });
    }
    await onRefreshPulse();
  };

  return (
    <div className="space-y-6">
      <ModuleGuideBanner
        storageKey="pulse_overview"
        title="双域态势监控大盘 (Cloud Foundry & Local Edge)"
        summary="云端看账单、4D 缓存省费与防盗刷水位；本机看 Apple Silicon 算力负载、零成本折算与隐私合规"
        steps={[
          { label: "① 实时账单 vs 5m 拓扑缓存", detail: "调用流水、RPM/TPM 与拦截数据毫秒级实时更新；云端资源拓扑默认 5 分钟缓存免卡顿。" },
          { label: "② 四维 Token 精准算费", detail: "自动拆分未命中输入、缓存读取（通常享 90% 折扣）、缓存写入与推理输出，防糊涂账。" },
          { label: "③ 云端与本机独立视角", detail: "点击下方分段开关可随时在「微软云 Foundry 大盘」与「本机 Local Edge 大盘」间切换。" },
        ]}
      />

      {/* Dual-Domain Dashboard Switcher + SWR Freshness Bar */}
      <div className="apple-card px-5 py-3.5 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-1.5 rounded-xl bg-[#F5F5F7] p-1 text-[12px]">
          <button
            type="button"
            onClick={() => setDomain("cloud")}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 font-medium transition ${
              domain === "cloud" ? "bg-white text-[#1D1D1F] shadow-xs" : "text-[#515154] hover:text-[#1D1D1F]"
            }`}
          >
            <Cloud className="h-3.5 w-3.5 text-[#0071E3]" /> 云端 Azure Foundry 大盘
          </button>
          <button
            type="button"
            onClick={() => setDomain("local")}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 font-medium transition ${
              domain === "local" ? "bg-white text-[#1D1D1F] shadow-xs" : "text-[#515154] hover:text-[#1D1D1F]"
            }`}
          >
            <Laptop className="h-3.5 w-3.5 text-emerald-600" /> 本机 Local Edge 算力大盘
          </button>
        </div>

        {domain === "cloud" ? (
          <FreshnessBadge
            cacheMeta={pulse.cache_meta}
            provenanceLabel="云端拓扑 5m 缓存 · 账本实时"
            onForceSync={onForceCloudSync}
          />
        ) : (
          <ActionButton
            size="sm"
            variant="secondary"
            label="刷新本机硬件与算力探针"
            busyLabel="探测中..."
            doneLabel="已刷新"
            onClick={refreshLocalEdge}
          />
        )}
      </div>

      {domain === "cloud" ? (
        <>
          {/* Cloud Top 4 Minimalist Metric Cards */}
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <div className="apple-card p-5">
              <div className="flex items-center justify-between text-[12px] font-medium text-[#86868B]">
                <span>
                  Security Posture · 安全评分
                  <HelpTip
                    term="云端安全态势评分"
                    what="评估所有纳管 Azure Foundry 资源是否已开启 Diagnostic 审计日志、是否禁用静态明文 Key (disableLocalAuth=true)。"
                    basis="满分 100 分；未开日志扣 8 分/资源，保留明文静态 Key 扣 4 分/资源。"
                  />
                </span>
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
                <span>
                  24h Real Spend · 实付费用
                  <HelpTip
                    term="24h 实付账单与缓存节省"
                    what="扣除 Prompt Caching 命中折扣后的真实预估账单，划线数字为未命中缓存时的原价基准。"
                    basis="依据模型单价表 × 过去 24 小时网关记录的四维 Token 用量实时汇总。"
                  />
                </span>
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

          {/* Actionable Posture Banner */}
          {pulse.security_findings.length > 0 && (
            <div className="apple-card p-4 border-l-4 border-l-amber-500 flex flex-col gap-2.5">
              <div className="text-[12px] font-semibold uppercase tracking-wider text-amber-700">
                待加固基线建议 · One-Click Remediation
              </div>
              <div className="divide-y divide-black/[0.05]">
                {pulse.security_findings.map((f) => (
                  <div key={f.resource_id + f.action} className="flex flex-wrap items-center justify-between gap-3 py-2 first:pt-0 last:pb-0">
                    <span className="text-[13px] text-[#1D1D1F]">{f.issue}</span>
                    <ActionButton
                      size="sm"
                      label="一键收敛加固"
                      busyLabel="正在加固..."
                      doneLabel="已加固"
                      actionHint={
                        f.action === "enable_diagnostics"
                          ? "开启该 Foundry 资源的 Diagnostic Settings 调用审计基线"
                          : "将该资源切换至 Entra ID RBAC 免密模式并设置 disableLocalAuth=true"
                      }
                      onClick={() => handleQuickFix(f.resource_id, f.action)}
                    />
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* 3-Path Omni-Telemetry Strip (Direct Cloud + Built-in :8787 + Remote LiteLLM/NewAPI) */}
          {pulse.three_path_sources && (
            <div className="apple-card p-6 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
                    三路全景流量采集中心（直连云端 + 内置网关 + 远端 LiteLLM/NewAPI）
                    <HelpTip
                      term="为什么分三路采集？"
                      what="1) 直连云端旁路：无需修改客户端配置（如你现有的 Codex -sts），自动从 Azure Monitor 拉取真实云端指标；2) 内置网关 (:8787/v1)：进程内毫秒级 5W1H 明细与秒级熔断；3) 远端网关：主动穿透内网轮询或 Webhook 接收远端 LiteLLM / NewAPI 日志。"
                    />
                  </h3>
                  <p className="text-[12px] text-[#86868B]">无论客户端是直连微软云还是走本地/远端网关，消耗均无盲区呈现</p>
                </div>

                <ActionButton
                  size="sm"
                  variant="secondary"
                  label="立即拉取 Azure Monitor 直连流量"
                  busyLabel="拉取云端指标..."
                  doneLabel="直连指标已同步"
                  actionHint="向 Azure Monitor 查询所有纳管资源过去 24h 的真实直连调用次数与 Token 消耗（免改 ~/.codex 配置）"
                  onClick={async () => {
                    await apiFetch("/api/v1/telemetry/sync-cloud-monitor", { method: "POST" });
                    await onRefreshPulse();
                  }}
                />
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3 text-[12px]">
                <div className="rounded-2xl border border-emerald-500/20 bg-emerald-50/40 p-4 space-y-1">
                  <div className="flex items-center justify-between text-[11px] font-medium text-emerald-800">
                    <span>路径 1 · 直连微软云旁路 (Azure Monitor)</span>
                    <span className="font-mono-tabular">零侵入</span>
                  </div>
                  <div className="text-xl font-semibold font-mono-tabular text-[#1D1D1F]">
                    {pulse.three_path_sources.azure_monitor_direct.calls} calls · {formatNumber(pulse.three_path_sources.azure_monitor_direct.total_tokens)} tok
                  </div>
                  <div className="text-[11px] font-mono-tabular text-emerald-700">
                    预估云端直连成本 {formatUsd(pulse.three_path_sources.azure_monitor_direct.cost_usd)}
                  </div>
                </div>

                <div className="rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/70 p-4 space-y-1">
                  <div className="flex items-center justify-between text-[11px] font-medium text-[#515154]">
                    <span>路径 2 · 内置受控网关 (:8787/v1)</span>
                    <span className="font-mono-tabular">毫秒级 5W1H</span>
                  </div>
                  <div className="text-xl font-semibold font-mono-tabular text-[#1D1D1F]">
                    {pulse.three_path_sources.builtin_gateway.calls} calls · {formatNumber(pulse.three_path_sources.builtin_gateway.tokens)} tok
                  </div>
                  <div className="text-[11px] font-mono-tabular text-[#515154]">
                    网关实付 {formatUsd(pulse.three_path_sources.builtin_gateway.cost_usd)}
                  </div>
                </div>

                <div className="rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/70 p-4 space-y-1">
                  <div className="flex items-center justify-between text-[11px] font-medium text-[#515154]">
                    <span>路径 3 · 远端独立网关 (LiteLLM / NewAPI)</span>
                    <span className="font-mono-tabular">Pull + Webhook</span>
                  </div>
                  <div className="text-xl font-semibold font-mono-tabular text-[#1D1D1F]">
                    {pulse.three_path_sources.external_gateways.calls} calls · {formatNumber(pulse.three_path_sources.external_gateways.tokens)} tok
                  </div>
                  <div className="text-[11px] font-mono-tabular text-[#515154]">
                    远端网关归集 {formatUsd(pulse.three_path_sources.external_gateways.cost_usd)}
                  </div>
                </div>
              </div>

              {pulse.three_path_sources.azure_monitor_direct.by_deployment.length > 0 && (
                <div className="rounded-xl bg-[#F5F5F7]/60 p-3.5 space-y-2">
                  <div className="text-[11px] font-semibold text-[#515154]">
                    Azure Monitor 捕获到的真实云端模型调用明细（含未经过本机网关的 Codex / SDK 直连流量）
                  </div>
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3 text-[12px] font-mono-tabular">
                    {pulse.three_path_sources.azure_monitor_direct.by_deployment.map((d) => (
                      <div
                        key={`${d.resource_name}-${d.deployment_name}`}
                        className="rounded-lg bg-white border border-black/[0.05] px-3 py-2 flex items-center justify-between"
                      >
                        <div className="truncate pr-2">
                          <div className="font-sans font-semibold text-[#1D1D1F]">{d.deployment_name}</div>
                          <div className="text-[10px] text-[#86868B]">{d.resource_name} ({d.region})</div>
                        </div>
                        <div className="text-right shrink-0">
                          <div className="font-semibold text-[#0071E3]">{d.calls} calls · {formatNumber(d.total_tokens)}</div>
                          <div className="text-[10px] text-emerald-700">{formatUsd(d.cost_usd)}</div>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}

          {/* 4D Cache Token Distribution Card */}
          <div className="apple-card p-6">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
                  4D Token 缓存与计费结构拆解
                  <HelpTip
                    term="四维 (4D) Token 拆解原理"
                    what="传统监控只看 Input/Output 两维；但现代模型中 Cache Read 单价仅为常规输入的 10%，而 Claude 等模型的 Cache Write 单价是输入的 1.25 倍。"
                    basis="自动兼容解析 OpenAI Responses API (cached_tokens) 与 Anthropic (cache_creation_input_tokens / cache_read_input_tokens)。"
                  />
                </h3>
                <p className="text-[12px] text-[#86868B]">精准区分未命中输入、缓存读取（Read）、缓存构建写（Write）与模型输出</p>
              </div>
              <span className="text-[12px] font-mono-tabular text-[#515154]">
                Total {formatNumber(w.total_tokens)} tokens
              </span>
            </div>

            <div className="mt-4 flex h-3.5 w-full overflow-hidden rounded-full bg-[#F5F5F7]">
              <div style={{ width: `${(w.uncached_input_tokens / total4d) * 100}%` }} className="bg-[#1D1D1F] transition-all" title="Uncached Input" />
              <div style={{ width: `${(w.cache_read_tokens / total4d) * 100}%` }} className="bg-indigo-500 transition-all" title="Cache Read" />
              <div style={{ width: `${(w.cache_write_tokens / total4d) * 100}%` }} className="bg-amber-500 transition-all" title="Cache Write" />
              <div style={{ width: `${(w.output_tokens / total4d) * 100}%` }} className="bg-[#0071E3] transition-all" title="Output" />
            </div>

            <div className="mt-4 grid grid-cols-2 gap-4 sm:grid-cols-4">
              <div className="rounded-xl bg-[#F5F5F7]/70 p-3">
                <div className="flex items-center gap-1.5 text-[11px] text-[#86868B]">
                  <span className="h-2 w-2 rounded-full bg-[#1D1D1F]" /> Uncached Input (原价)
                </div>
                <div className="mt-1 text-[16px] font-semibold font-mono-tabular">{formatNumber(w.uncached_input_tokens)}</div>
              </div>
              <div className="rounded-xl bg-[#F5F5F7]/70 p-3">
                <div className="flex items-center gap-1.5 text-[11px] text-[#86868B]">
                  <span className="h-2 w-2 rounded-full bg-indigo-500" /> Cache Read (享 ~90% 折扣)
                </div>
                <div className="mt-1 text-[16px] font-semibold font-mono-tabular text-indigo-600">{formatNumber(w.cache_read_tokens)}</div>
              </div>
              <div className="rounded-xl bg-[#F5F5F7]/70 p-3">
                <div className="flex items-center gap-1.5 text-[11px] text-[#86868B]">
                  <span className="h-2 w-2 rounded-full bg-amber-500" /> Cache Write (显式构建写)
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
                  <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
                    已部署模型 TPM / RPM 实时限额水位
                    <HelpTip
                      term="TPM / RPM 滑动水位"
                      what="对比每个模型部署在 Azure 上分配的容量上限与网关实时滑动窗口请求吞吐，提前预警 429 限流。"
                      basis="分母源自 Azure Deployment SKU Capacity；分子源自本网关过去 15m 滑动窗口实测吞吐。"
                    />
                  </h3>
                  <p className="text-[12px] text-[#86868B]">共纳管 {pulse.watermarks.length} 个云端模型部署</p>
                </div>
              </div>

              <div className="mt-4 space-y-3.5 max-h-96 overflow-y-auto pr-1">
                {pulse.watermarks.map((wm) => (
                  <div key={wm.id} className="space-y-1.5">
                    <div className="flex flex-wrap items-center justify-between gap-2 text-[13px]">
                      <div className="flex items-center gap-2">
                        <span className="rounded-md bg-[#F5F5F7] px-2 py-0.5 text-[11px] font-mono-tabular text-[#515154]">
                          {wm.region} · {wm.resource_name}
                        </span>
                        <span className="font-medium text-[#1D1D1F]">{wm.deployment_name}</span>
                        {wm.is_voice_brain === 1 && (
                          <span className="inline-flex items-center gap-1 rounded-full bg-[#0071E3]/10 px-2 py-0.5 text-[10px] font-medium text-[#0071E3]">
                            <Sparkles className="h-2.5 w-2.5" /> 自举大脑
                          </span>
                        )}
                      </div>
                      <div className="font-mono-tabular text-[11px] text-[#515154]">
                        TPM {formatNumber(wm.live_tpm)} / {formatNumber(wm.allocated_tpm)} ({wm.tpm_utilization_pct}%) · RPM {wm.live_rpm}/{wm.allocated_rpm}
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
                <h3 className="text-[15px] font-semibold text-[#1D1D1F]">Top 调用身份归因</h3>
                <p className="text-[12px] text-[#86868B]">按实付美元成本排序</p>
                {pulse.top_callers.length === 0 ? (
                  <div className="mt-4 rounded-xl bg-[#F5F5F7]/70 p-4 text-[12px] text-[#515154] space-y-2">
                    <div>当前真实环境账本暂无新请求。</div>
                    <button
                      type="button"
                      onClick={() => onNavigateTab("ledger")}
                      className="text-[#0071E3] font-medium hover:underline"
                    >
                      前往「全链路账本」发起验证调用 →
                    </button>
                  </div>
                ) : (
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
                )}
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
        </>
      ) : (
        /* Dedicated Local Edge Dashboard (Separate Metrics Universe!) */
        <div className="space-y-6">
          {!localEdge ? (
            <div className="apple-card p-10 text-center text-[13px] text-[#86868B]">正在读取本机算力与模型探针...</div>
          ) : (
            <>
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
                <div className="apple-card p-5">
                  <div className="flex items-center justify-between text-[12px] font-medium text-[#86868B]">
                    <span>Host Silicon · 本机芯片与负载</span>
                    <Cpu className="h-4 w-4 text-[#0071E3]" />
                  </div>
                  <div className="mt-2 text-xl font-semibold tracking-tight text-[#1D1D1F] truncate">
                    {localEdge.hardware.chip_model}
                  </div>
                  <p className="mt-2 text-[12px] font-mono-tabular text-[#515154]">
                    {localEdge.hardware.cpu_cores} 核 · CPU 负载 {localEdge.hardware.cpu_load_pct}%
                  </p>
                </div>

                <div className="apple-card p-5">
                  <div className="flex items-center justify-between text-[12px] font-medium text-[#86868B]">
                    <span>Unified Memory · 统一内存/磁盘</span>
                    <HardDrive className="h-4 w-4 text-indigo-600" />
                  </div>
                  <div className="mt-2 flex items-baseline gap-2 font-mono-tabular">
                    <span className="text-3xl font-semibold text-[#1D1D1F]">{localEdge.hardware.unified_memory_gb}</span>
                    <span className="text-[12px] text-[#86868B]">GB RAM</span>
                  </div>
                  <p className="mt-2 text-[12px] font-mono-tabular text-[#515154]">
                    可用模型缓存空间 {localEdge.hardware.disk_free_gb} GB
                  </p>
                </div>

                <div className="apple-card p-5">
                  <div className="flex items-center justify-between text-[12px] font-medium text-[#86868B]">
                    <span>
                      Shadow Savings · 本机折算省费
                      <HelpTip
                        term="Shadow Cloud Savings (影子节省)"
                        what="将本机回环处理的敏感/高频请求若发往旗舰云模型所需的等价 API 账单折算出来，量化端侧部署 ROI。"
                        basis="本机 Token 吞吐 × $3.50 / 1M 混合云端基准价。"
                      />
                    </span>
                    <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700">
                      $0 API 账单
                    </span>
                  </div>
                  <div className="mt-2 flex items-baseline gap-2 font-mono-tabular">
                    <span className="text-3xl font-semibold text-emerald-600">
                      {formatUsd(localEdge.telemetry.shadow_cloud_savings_usd)}
                    </span>
                    <span className="text-[12px] text-[#86868B]">等价节省</span>
                  </div>
                  <p className="mt-2 text-[12px] text-[#515154]">{localEdge.telemetry.privacy_locality}</p>
                </div>

                <div className="apple-card p-5">
                  <div className="flex items-center justify-between text-[12px] font-medium text-[#86868B]">
                    <span>Local Security · 端侧配置防线</span>
                    <ShieldCheck className="h-4 w-4 text-emerald-600" />
                  </div>
                  <div className="mt-2 flex items-baseline gap-2 font-mono-tabular">
                    <span className="text-3xl font-semibold text-[#1D1D1F]">
                      {localEdge.security_and_vault.sandbox_posture_score}
                    </span>
                    <span className="text-[12px] text-[#86868B]">/ 100</span>
                  </div>
                  <p className="mt-2 text-[12px] text-[#515154]">
                    Vault 快照 {localEdge.security_and_vault.vault_snapshots_count} 个 · 暴露端口 {localEdge.security_and_vault.exposed_lan_services} 个
                  </p>
                </div>
              </div>

              <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
                <div className="apple-card p-6 space-y-4">
                  <h3 className="text-[15px] font-semibold text-[#1D1D1F]">本机运行中的 AI 推理服务（Foundry Local / Ollama / vLLM）</h3>
                  {localEdge.runtime.running_services.length === 0 ? (
                    <div className="rounded-2xl border border-dashed border-black/12 bg-[#F5F5F7]/60 p-6 space-y-3 text-[12px] text-[#515154]">
                      <div className="font-semibold text-[#1D1D1F]">当前本机暂无活跃的本地推理端口</div>
                      <p>当你启动 Microsoft Foundry Local（动态端口）或 Ollama 时，此处会自动发现其实时模型、监听网卡与速率指标。</p>
                      <div className="rounded-xl bg-[#1D1D1F] px-3 py-2 font-mono-tabular text-[11px] text-white/90">
                        # 快速体验 Foundry Local 本地模型{"\n"}foundry run qwen2.5-0.5b
                      </div>
                    </div>
                  ) : (
                    <div className="space-y-2.5">
                      {localEdge.runtime.running_services.map((svc) => (
                        <div key={svc.port} className="rounded-xl border border-black/[0.06] bg-[#F5F5F7]/60 p-4 flex justify-between items-center">
                          <div>
                            <div className="font-semibold text-[13px] text-[#1D1D1F]">{svc.label}</div>
                            <div className="text-[11px] font-mono-tabular text-[#515154] mt-0.5">
                              {svc.endpoint} · Models: {svc.models.join(", ") || "active"}
                            </div>
                          </div>
                          <span
                            className={`rounded-full px-2.5 py-0.5 text-[11px] font-mono-tabular ${
                              svc.exposed_lan ? "bg-red-500/15 text-red-700" : "bg-emerald-500/15 text-emerald-700"
                            }`}
                          >
                            {svc.exposed_lan ? "⚠ 局域网暴露" : "✓ 127.0.0.1 安全隔离"}
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                <div className="apple-card p-6 flex flex-col justify-between space-y-4">
                  <div>
                    <h3 className="text-[15px] font-semibold text-[#1D1D1F]">本机权重缓存包与安全治理快捷入口</h3>
                    <div className="mt-3 space-y-2.5">
                      {localEdge.runtime.cached_weights.length === 0 ? (
                        <div className="rounded-xl bg-[#F5F5F7]/70 p-4 text-[12px] text-[#86868B]">
                          尚未在 `~/.foundry/cache` 或 `~/.ollama` 发现已下载的离线模型权重。
                        </div>
                      ) : (
                        localEdge.runtime.cached_weights.map((cw) => (
                          <div key={cw.cache_dir} className="rounded-xl bg-[#F5F5F7]/70 p-3.5 text-[12px]">
                            <div className="flex justify-between font-semibold">
                              <span>{cw.source}</span>
                              <span className="font-mono-tabular">{cw.size_mb} MB</span>
                            </div>
                            <div className="mt-1 font-mono-tabular text-[11px] text-[#515154] truncate">{cw.models.join(", ")}</div>
                          </div>
                        ))
                      )}
                    </div>
                  </div>

                  <div className="flex items-center justify-between rounded-xl bg-[#F5F5F7] p-3.5 text-[12px]">
                    <span className="text-[#515154]">需要扫描本机散落明文 Key 或回滚历史配置？</span>
                    <button
                      type="button"
                      onClick={() => onNavigateTab("local")}
                      className="rounded-full bg-[#1D1D1F] px-3.5 py-1.5 text-[11px] font-medium text-white hover:bg-black"
                    >
                      进入本机体检与时间机器 →
                    </button>
                  </div>
                </div>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
};

export const FoundryStudioView: React.FC<{
  quotas: QuotaCell[];
  resources: FoundryResource[];
  accountSlots?: Record<string, { used: number; limit: number; available: number }>;
  cacheMeta?: CacheMeta;
  deployments: Watermark[];
  onRefreshInventory: (force?: boolean) => Promise<void>;
}> = ({ quotas, resources, accountSlots, cacheMeta, deployments, onRefreshInventory }) => {
  const [providerFilter, setProviderFilter] = useState<string>("deployed");
  const [regionFilter, setRegionFilter] = useState<string>("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [viewMode, setViewMode] = useState<"cards" | "matrix">("cards");
  const [visibleLimit, setVisibleLimit] = useState(12);

  // Dynamic creation form synced with real discovered resources!
  const defaultRegion = resources[0]?.region || quotas[0]?.region || "eastus";
  const [region, setRegion] = useState(defaultRegion);
  const [resourceName, setResourceName] = useState(resources[0]?.name || "");
  const [modelName, setModelName] = useState("gpt-6.2-sol");
  const [deploymentName, setDeploymentName] = useState("gpt-6.2-sol");
  const [capacityK, setCapacityK] = useState(150);
  const [secMode, setSecMode] = useState<SecurityMode>("entra_rbac");
  const [syncCodex, setSyncCodex] = useState(true);
  const [voiceBrain, setVoiceBrain] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);

  const uniqueRegions = useMemo(
    () => Array.from(new Set([...resources.map((r) => r.region), ...quotas.map((q) => q.region)])).sort(),
    [resources, quotas]
  );

  const uniqueModelsForForm = useMemo(() => {
    const set = new Set<string>(["gpt-6.2-sol", "gpt-6.2-astra", "gpt-5.4", "gpt-5.4-mini", "DeepSeek-V4-Pro", "claude-sonnet-4.5", "gpt-realtime-2.1"]);
    deployments.forEach((d) => set.add(d.model_name));
    quotas.slice(0, 60).forEach((q) => set.add(q.model_family));
    return Array.from(set);
  }, [deployments, quotas]);

  const filteredQuotas = useMemo(() => {
    return quotas.filter((q) => {
      if (regionFilter !== "all" && q.region !== regionFilter) return false;
      if (searchQuery && !q.model_family.toLowerCase().includes(searchQuery.toLowerCase())) return false;
      if (providerFilter === "deployed") {
        return Boolean(q.is_deployed || q.is_deployed_any_region || q.provider === "OpenAI" && q.model_family.startsWith("gpt-"));
      }
      if (providerFilter === "multimodal") {
        return q.capability === "voice_audio" || q.capability === "image_video" || q.capability === "embedding_rerank";
      }
      if (providerFilter !== "all" && q.provider !== providerFilter) return false;
      return true;
    });
  }, [quotas, providerFilter, regionFilter, searchQuery]);

  // Matrix pivot by model_family across regions
  const matrixRows = useMemo(() => {
    const map = new Map<string, { model: string; provider: string; sku: string; byRegion: Record<string, QuotaCell> }>();
    for (const q of filteredQuotas) {
      const existing = map.get(q.model_family) || {
        model: q.model_family,
        provider: q.provider || "OpenAI",
        sku: q.sku,
        byRegion: {},
      };
      existing.byRegion[q.region] = q;
      map.set(q.model_family, existing);
    }
    return Array.from(map.values());
  }, [filteredQuotas]);

  const handleSelectCell = (q: QuotaCell) => {
    setRegion(q.region);
    const matchedRes = resources.find((r) => r.region === q.region);
    if (matchedRes) setResourceName(matchedRes.name);
    setModelName(q.model_family);
    setDeploymentName(q.model_family);
    setCapacityK(Math.min(150, Math.max(10, q.available_tpm_k)));
  };

  const handleProvision = async () => {
    setFeedback(null);
    const res = await apiFetch<{
      region: string;
      resource_name: string;
      auto_switched_region: boolean;
      deployment_name: string;
      capacity_tpm_k: number;
    }>("/api/v1/foundry/deployments", {
      method: "POST",
      body: JSON.stringify({
        region,
        resource_name: resourceName || `foundry-${region}-prod`,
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
        ? `已智能切换至配额充足的 ${res.region} (${res.resource_name}) 并创建 ${res.deployment_name} (${res.capacity_tpm_k}K TPM)！`
        : `已在 ${res.region} (${res.resource_name}) 创建部署 ${res.deployment_name} (${res.capacity_tpm_k}K TPM) 并同步网关！`
    );
    await onRefreshInventory(false);
  };

  const handleScale = async (depId: string, nextK: number) => {
    if (nextK < 5) return;
    await apiFetch(`/api/v1/foundry/deployments/${depId}`, {
      method: "PATCH",
      body: JSON.stringify({ capacity_tpm_k: nextK }),
    });
    await onRefreshInventory(false);
  };

  const providerTabs = [
    { id: "deployed", label: "★ 已部署与主力 GPT" },
    { id: "OpenAI", label: "OpenAI" },
    { id: "DeepSeek", label: "DeepSeek" },
    { id: "Anthropic", label: "Anthropic" },
    { id: "Cohere", label: "Cohere" },
    { id: "Mistral", label: "Mistral" },
    { id: "multimodal", label: "语音/图像/向量" },
    { id: "all", label: `全部 (${quotas.length})` },
  ];

  return (
    <div className="space-y-6">
      <ModuleGuideBanner
        storageKey="foundry_studio"
        title="模型目录、官方配额矩阵与一键装配中心"
        summary="告别盲选 Region 报错：先按厂商/区域看清订阅真实剩余 TPM，点击单元格自动带入右侧装配单"
        steps={[
          { label: "① 配额数字依据什么？", detail: "直接读取微软官方 ARM Usages API 的订阅级真实限额（总配额 − 已分配容量 = 剩余可用 TPM）。" },
          { label: "② 告别瀑布流乱序", detail: "已自动剥离 AccountCount 资源个数指标，并按「已部署优先 + 模型厂商 + 能力」分组检索。" },
          { label: "③ 动作边界说明", detail: "右侧默认在平台控制面沙箱预装配并生成等效 az 命令；如需直写云端可在顶部语音菜单勾选。" },
        ]}
      />

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        {/* Left 2 cols: Grouped & Filtered Regional Quota Studio */}
        <div className="apple-card p-6 lg:col-span-2 space-y-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
                Azure Foundry 订阅级剩余 TPM 配额矩阵
                <HelpTip
                  term="订阅级 TPM 配额来源"
                  what="每个数值均来自你的订阅在对应 Region 的 Microsoft.CognitiveServices/locations/{region}/usages 实查结果。"
                  basis="单位 K 代表千 Tokens/分钟（例如 1000K = 1,000,000 TPM）。AccountCount（资源创建数上限）已独立剥离展示。"
                />
              </h3>
              {accountSlots && Object.keys(accountSlots).length > 0 && (
                <div className="mt-1 flex flex-wrap gap-2 text-[11px] font-mono-tabular text-[#515154]">
                  <span>订阅可建资源槽位余量:</span>
                  {Object.entries(accountSlots).map(([reg, slot]) => (
                    <span key={reg} className="rounded bg-[#F5F5F7] px-2 py-0.5">
                      {reg}: 剩 {slot.available}/{slot.limit} 个资源
                    </span>
                  ))}
                </div>
              )}
            </div>

            <FreshnessBadge
              cacheMeta={cacheMeta}
              provenanceLabel="ARM 配额 5m 缓存"
              onForceSync={() => onRefreshInventory(true)}
            />
          </div>

          {/* Filter Pills: Provider / Capability */}
          <div className="flex flex-wrap gap-1.5">
            {providerTabs.map((t) => (
              <button
                key={t.id}
                type="button"
                onClick={() => {
                  setProviderFilter(t.id);
                  setVisibleLimit(12);
                }}
                className={`rounded-full px-3 py-1 text-[11px] font-medium transition ${
                  providerFilter === t.id
                    ? "bg-[#1D1D1F] text-white"
                    : "bg-[#F5F5F7] text-[#515154] hover:bg-black/[0.08]"
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>

          {/* Secondary Filter Bar: Region + Search + View Switcher */}
          <div className="flex flex-wrap items-center justify-between gap-2.5 pt-1">
            <div className="flex flex-wrap items-center gap-2">
              <select
                value={regionFilter}
                onChange={(e) => setRegionFilter(e.target.value)}
                className="rounded-xl border border-black/10 bg-[#F5F5F7]/80 px-3 py-1.5 text-[12px] font-mono-tabular"
              >
                <option value="all">全部区域 ({uniqueRegions.length})</option>
                {uniqueRegions.map((r) => (
                  <option key={r} value={r}>{r}</option>
                ))}
              </select>

              <div className="relative">
                <Search className="h-3.5 w-3.5 text-[#86868B] absolute left-2.5 top-2" />
                <input
                  placeholder="搜索模型名 (如 gpt-6.2 / deepseek)..."
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  className="w-52 rounded-xl border border-black/10 bg-[#F5F5F7]/80 pl-8 pr-3 py-1.5 text-[12px]"
                />
              </div>
            </div>

            <div className="inline-flex rounded-xl bg-[#F5F5F7] p-0.5 text-[11px]">
              <button
                type="button"
                onClick={() => setViewMode("cards")}
                className={`inline-flex items-center gap-1 rounded-lg px-2.5 py-1 font-medium ${
                  viewMode === "cards" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
                }`}
              >
                <LayoutGrid className="h-3 w-3" /> 分组卡片
              </button>
              <button
                type="button"
                onClick={() => setViewMode("matrix")}
                className={`inline-flex items-center gap-1 rounded-lg px-2.5 py-1 font-medium ${
                  viewMode === "matrix" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
                }`}
              >
                <TableIcon className="h-3 w-3" /> 跨区对比表
              </button>
            </div>
          </div>

          {/* Quota Content: Clean Paginated Grid OR Cross-Region Matrix Table */}
          {viewMode === "cards" ? (
            <>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 md:grid-cols-3">
                {filteredQuotas.slice(0, visibleLimit).map((q) => {
                  const selected = q.region === region && q.model_family === modelName;
                  return (
                    <button
                      key={`${q.region}-${q.model_family}-${q.sku}`}
                      type="button"
                      onClick={() => handleSelectCell(q)}
                      className={`rounded-xl border p-3.5 text-left transition ${
                        selected
                          ? "border-[#0071E3] bg-[#0071E3]/[0.04] ring-1 ring-[#0071E3]"
                          : "border-black/[0.06] bg-[#F5F5F7]/50 hover:bg-white"
                      }`}
                    >
                      <div className="flex items-center justify-between text-[10px] font-mono-tabular text-[#86868B]">
                        <span className="rounded bg-white px-1.5 py-0.5 border border-black/[0.05] text-[#1D1D1F]">
                          {q.provider || "Model"}
                        </span>
                        <span>{q.region} · {q.sku}</span>
                      </div>
                      <div className="mt-1.5 flex items-center justify-between gap-1">
                        <span className="text-[13px] font-semibold text-[#1D1D1F] truncate" title={q.model_family}>
                          {q.model_family}
                        </span>
                        {q.is_deployed && (
                          <span className="shrink-0 rounded-full bg-emerald-500/15 px-1.5 py-0.5 text-[9px] font-semibold text-emerald-700">
                            已部署
                          </span>
                        )}
                      </div>
                      <div className="mt-2 flex items-baseline justify-between font-mono-tabular">
                        <span className={`text-[13px] font-semibold ${q.available_tpm_k >= 150 ? "text-emerald-600" : "text-amber-600"}`}>
                          {q.available_tpm_k}K TPM 可用
                        </span>
                        <span className="text-[10px] text-[#86868B]">上限 {q.total_tpm_k}K</span>
                      </div>
                    </button>
                  );
                })}
              </div>

              {filteredQuotas.length > visibleLimit && (
                <div className="text-center pt-1">
                  <button
                    type="button"
                    onClick={() => setVisibleLimit((v) => v + 18)}
                    className="rounded-full border border-black/10 bg-white px-4 py-1.5 text-[12px] font-medium text-[#515154] hover:bg-[#F5F5F7]"
                  >
                    展开更多配额项（当前显示 {visibleLimit} / {filteredQuotas.length}）
                  </button>
                </div>
              )}
            </>
          ) : (
            <div className="overflow-x-auto max-h-96">
              <table className="w-full text-left text-[12px]">
                <thead>
                  <tr className="border-b border-black/[0.06] text-[11px] text-[#86868B]">
                    <th className="pb-2">模型家族</th>
                    <th className="pb-2">厂商</th>
                    {uniqueRegions.map((reg) => (
                      <th key={reg} className="pb-2 font-mono-tabular">{reg} 可用 TPM</th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-black/[0.05] font-mono-tabular">
                  {matrixRows.slice(0, 25).map((row) => (
                    <tr key={row.model}>
                      <td className="py-2.5 font-sans font-semibold text-[#1D1D1F]">{row.model}</td>
                      <td className="py-2.5 font-sans text-[11px] text-[#515154]">{row.provider}</td>
                      {uniqueRegions.map((reg) => {
                        const cell = row.byRegion[reg];
                        return (
                          <td key={reg} className="py-2.5">
                            {cell ? (
                              <button
                                type="button"
                                onClick={() => handleSelectCell(cell)}
                                className="rounded-md bg-[#F5F5F7] px-2 py-0.5 text-[11px] text-emerald-700 hover:bg-[#0071E3] hover:text-white transition"
                              >
                                {cell.available_tpm_k}K / {cell.total_tpm_k}K
                              </button>
                            ) : (
                              <span className="text-[#86868B]">—</span>
                            )}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {/* Right col: Dynamic Direct Azure Foundry Model Provisioner */}
        <div className="apple-card p-6 space-y-4">
          <div className="flex items-center gap-2">
            <Plus className="h-4 w-4 text-[#0071E3]" />
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">创建并纳管 Foundry 模型部署</h3>
          </div>

          <div className="space-y-3 text-[13px]">
            <div>
              <label className="block text-[11px] font-medium text-[#86868B] mb-1">
                目标 Foundry 资源与区域
                <HelpTip
                  term="目标资源联动"
                  what="自动列出你当前订阅下真实发现的 Foundry 资源；选择资源时会自动匹配其所在的 Azure Region。"
                />
              </label>
              <select
                value={resourceName}
                onChange={(e) => {
                  const val = e.target.value;
                  setResourceName(val);
                  const matched = resources.find((r) => r.name === val);
                  if (matched) setRegion(matched.region);
                }}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular text-[12px]"
              >
                {resources.map((r) => (
                  <option key={r.id} value={r.name}>
                    {r.name} ({r.region})
                  </option>
                ))}
                <option value={`foundry-${region}-prod`}>+ 自动新建资源 ({region})</option>
              </select>
            </div>

            <div>
              <label className="block text-[11px] font-medium text-[#86868B] mb-1">Foundry 模型家族</label>
              <select
                value={modelName}
                onChange={(e) => {
                  setModelName(e.target.value);
                  setDeploymentName(e.target.value);
                }}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular text-[12px]"
              >
                {uniqueModelsForForm.map((m) => (
                  <option key={m} value={m}>{m}</option>
                ))}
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
                <span>
                  分配 TPM 容量
                  <HelpTip
                    term="TPM 与 RPM 自动折算比例"
                    what="Azure OpenAI GlobalStandard 默认按每 1K TPM 自动配套授予 6 RPM（每分钟请求数上限）。"
                  />
                </span>
                <span className="font-mono-tabular font-semibold text-[#1D1D1F]">{capacityK}K TPM ({capacityK * 6} RPM)</span>
              </div>
              <input
                type="range"
                min={10}
                max={1000}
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
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 text-[12px]"
              >
                <option value="entra_rbac">Entra ID + RBAC (60m STS 免密续期)</option>
                <option value="key_vault">Azure Key Vault + Virtual Key 隔离</option>
                <option value="auto_rotation">双 Key 定时零停机轮换</option>
              </select>
            </div>

            <label className="flex items-center gap-2 text-[12px] text-[#515154]">
              <input type="checkbox" checked={syncCodex} onChange={(e) => setSyncCodex(e.target.checked)} />
              创建后同步设为受管 Codex 默认模型
            </label>

            <label className="flex items-center gap-2 text-[12px] text-[#515154]">
              <input type="checkbox" checked={voiceBrain} onChange={(e) => setVoiceBrain(e.target.checked)} />
              设为本平台自举 AI 纠偏大脑
            </label>
          </div>

          <ActionButton
            size="full"
            label="一键预检配额并装配纳管"
            busyLabel="正在校验配额并装配..."
            doneLabel="模型已装配就绪"
            actionHint="自动预检目标 Region 剩余 TPM（不足时跨区优选）、开启审计基线、挂载网关路由并生成等效 az 命令"
            onClick={handleProvision}
          />

          {feedback && (
            <div className="rounded-xl bg-[#F5F5F7] p-3 text-[12px] text-[#1D1D1F] flex items-start gap-2">
              <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 mt-0.5" />
              <span>{feedback}</span>
            </div>
          )}
        </div>
      </div>

      {/* Active Deployments & Live Scaling */}
      <div className="apple-card p-6">
        <div className="flex items-center justify-between">
          <div>
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">当前已纳管模型部署列表 ({deployments.length})</h3>
            <p className="text-[12px] text-[#86868B]">支持快捷调整管控配额水位，按钮自带执行冷却反馈</p>
          </div>
        </div>
        <div className="mt-4 overflow-x-auto">
          <table className="w-full text-left text-[13px]">
            <thead>
              <tr className="border-b border-black/[0.06] text-[11px] uppercase tracking-wider text-[#86868B]">
                <th className="pb-2.5">Deployment</th>
                <th className="pb-2.5">所属资源 & Region</th>
                <th className="pb-2.5">模型版本 & SKU</th>
                <th className="pb-2.5">分配容量 (TPM / RPM)</th>
                <th className="pb-2.5 text-right">快捷容量调整</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-black/[0.05]">
              {deployments.map((d) => (
                <tr key={d.id}>
                  <td className="py-3 font-medium text-[#1D1D1F]">
                    <div className="flex items-center gap-2">
                      <span>{d.deployment_name}</span>
                      {d.is_voice_brain === 1 && (
                        <span className="rounded-full bg-[#0071E3]/10 px-2 py-0.5 text-[10px] text-[#0071E3]">AI Brain</span>
                      )}
                    </div>
                  </td>
                  <td className="py-3 font-mono-tabular text-[12px] text-[#515154]">
                    {d.resource_name} · {d.region}
                  </td>
                  <td className="py-3 font-mono-tabular text-[12px] text-[#86868B]">
                    {d.model_name} ({d.model_version}) · {d.sku}
                  </td>
                  <td className="py-3 font-mono-tabular text-[12px] font-semibold">
                    {d.capacity_tpm_k}K TPM · {d.allocated_rpm} RPM
                  </td>
                  <td className="py-3 text-right space-x-1.5">
                    <ActionButton
                      size="sm"
                      variant="secondary"
                      label="-50K"
                      busyLabel="..."
                      doneLabel="已缩容"
                      cooldownMs={1200}
                      onClick={() => handleScale(d.id, Math.max(10, d.capacity_tpm_k - 50))}
                    />
                    <ActionButton
                      size="sm"
                      variant="secondary"
                      label="+50K"
                      busyLabel="..."
                      doneLabel="已扩容"
                      cooldownMs={1200}
                      onClick={() => handleScale(d.id, d.capacity_tpm_k + 50)}
                    />
                    <span className="inline-flex items-center text-[11px] text-[#0071E3] pl-1">
                      Active <ArrowUpRight className="h-3 w-3" />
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
