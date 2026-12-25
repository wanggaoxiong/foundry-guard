import React, { useEffect, useMemo, useState } from "react";
import {
  ArrowUpRight,
  CheckCircle2,
  Clock,
  Cloud,
  Cpu,
  Globe,
  HardDrive,
  Laptop,
  LayoutGrid,
  Plus,
  Search,
  ShieldCheck,
  Sparkles,
  Table as TableIcon,
} from "lucide-react";
import { apiFetch, formatNumber, formatUsd } from "../lib/api";
import type {
  CacheMeta,
  FoundryResource,
  LocalEdgeMetrics,
  PathFilter,
  PulseSummary,
  QuotaCell,
  SecurityMode,
  TabId,
  TimeWindowHours,
  Watermark,
} from "../types/api";
import { ActionButton, EstimateBadge, FreshnessBadge, HelpTip, ModuleGuideBanner } from "./ActionPrimitives";
import { Model4DBreakdownCard, MultiDimensionBreakdownCard, TrendTimeSeriesCard } from "./AnalyticsCharts";
import { LiveTopologyDiagram } from "./LiveTopologyDiagram";

export const PulseView: React.FC<{
  pulse: PulseSummary;
  pathFilter: PathFilter;
  windowHours: TimeWindowHours;
  stepMinutes?: number | null;
  scopeKey?: string;
  gatewaysCount?: number;
  isRevalidating?: boolean;
  onChangePathFilter: (pf: PathFilter) => void;
  onChangeWindowHours: (wh: TimeWindowHours) => void;
  onChangeStepMinutes?: (sm: number | null) => void;
  onRefreshPulse: () => Promise<void>;
  onForceCloudSync: () => Promise<void>;
  onNavigateTab: (tab: TabId) => void;
}> = ({
  pulse,
  pathFilter,
  windowHours,
  stepMinutes = null,
  scopeKey = "all",
  isRevalidating = false,
  onChangePathFilter,
  onChangeWindowHours,
  onChangeStepMinutes,
  onRefreshPulse,
  onForceCloudSync,
  onNavigateTab,
}) => {
  const [domain, setDomain] = useState<"cloud" | "local">("cloud");
  const [useLocalTz, setUseLocalTz] = useState<boolean>(true);
  const [showIdleWatermarks, setShowIdleWatermarks] = useState<boolean>(false);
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
  const s = pulse.three_path_sources;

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

  const syncAllCloudAndMonitor = async () => {
    await apiFetch(`/api/v1/telemetry/sync-cloud-monitor?window_hours=${windowHours}`, { method: "POST" });
    await onForceCloudSync();
  };

  const activeWatermarks = useMemo(
    () => pulse.watermarks.filter((wm) => wm.live_tpm > 0 || (wm.window_calls || 0) > 0),
    [pulse.watermarks]
  );
  const idleWatermarks = useMemo(
    () => pulse.watermarks.filter((wm) => wm.live_tpm <= 0 && (wm.window_calls || 0) <= 0),
    [pulse.watermarks]
  );
  const visibleWatermarks = showIdleWatermarks || activeWatermarks.length === 0
    ? (activeWatermarks.length === 0 && !showIdleWatermarks ? pulse.watermarks.slice(0, 6) : pulse.watermarks)
    : activeWatermarks;

  const allCombined = s?.all_combined || {
    calls:
      (s?.azure_monitor_direct.calls || 0) +
      (s?.builtin_gateway.calls || 0) +
      (s?.external_gateways.calls || 0),
    tokens:
      (s?.azure_monitor_direct.total_tokens || 0) +
      (s?.builtin_gateway.tokens || 0) +
      (s?.external_gateways.tokens || 0),
    cost_usd:
      (s?.azure_monitor_direct.cost_usd || 0) +
      (s?.builtin_gateway.cost_usd || 0) +
      (s?.external_gateways.cost_usd || 0),
  };

  const pathCards: Array<{
    id: PathFilter;
    badge: string;
    title: string;
    subtitle: string;
    calls: number;
    tokens: number;
    cost: number;
    accentRing: string;
    dotCls: string;
  }> = [
    {
      id: "all",
      badge: "4路去重",
      title: "全景合流总览",
      subtitle: "直连 + :8787 + LiteLLM + NewAPI",
      calls: allCombined.calls,
      tokens: allCombined.tokens,
      cost: allCombined.cost_usd,
      accentRing: "ring-2 ring-[#1D1D1F] bg-white shadow-sm",
      dotCls: "bg-[#1D1D1F]",
    },
    {
      id: "direct",
      badge: "Monitor",
      title: "1 · 云端直连",
      subtitle: "零侵入捕获原生调用",
      calls: s?.azure_monitor_direct.calls || 0,
      tokens: s?.azure_monitor_direct.total_tokens || 0,
      cost: s?.azure_monitor_direct.cost_usd || 0,
      accentRing: "ring-2 ring-emerald-600 bg-white shadow-sm",
      dotCls: "bg-emerald-500",
    },
    {
      id: "builtin",
      badge: "5W1H",
      title: "2 · 内置 :8787",
      subtitle: "逐笔身份 · 最小权限 · 长程精算",
      calls: s?.builtin_gateway.calls || 0,
      tokens: s?.builtin_gateway.tokens || 0,
      cost: s?.builtin_gateway.cost_usd || 0,
      accentRing: "ring-2 ring-[#0071E3] bg-white shadow-sm",
      dotCls: "bg-[#0071E3]",
    },
    {
      id: "litellm",
      badge: "API代理",
      title: "3 · LiteLLM",
      subtitle: "后端 /spend/logs + Webhook",
      calls: s?.litellm_gateway?.calls || 0,
      tokens: s?.litellm_gateway?.tokens || 0,
      cost: s?.litellm_gateway?.cost_usd || 0,
      accentRing: "ring-2 ring-amber-500 bg-white shadow-sm",
      dotCls: "bg-amber-500",
    },
    {
      id: "newapi",
      badge: "门户分发",
      title: "4 · NewAPI",
      subtitle: "多团队额度 /api/log 同步",
      calls: s?.newapi_gateway?.calls || 0,
      tokens: s?.newapi_gateway?.tokens || 0,
      cost: s?.newapi_gateway?.cost_usd || 0,
      accentRing: "ring-2 ring-violet-600 bg-white shadow-sm",
      dotCls: "bg-violet-500",
    },
  ];

  return (
    <div className="space-y-5">
      <ModuleGuideBanner
        storageKey="pulse_overview_v36"
        title="双域态势监控大盘"
        summary="点击下方任一路径卡片即可全局联动下方趋势标尺、模型 4D 单价明细、归因饼图与配额水位"
        steps={[
          { label: "① 点击路径卡全局联动", detail: "选中「仅云端直连 / 仅内置网关 / 仅远端网关」后，下方所有数字、告警与图表 100% 严格按该路径过滤。" },
          { label: "② 透明 4D 单价与算式", detail: "模型明细表直接列出 Input / Cache Read / Write / Output 用量与 $/1M 单价，点击任意行可核验公式并改价。" },
          { label: "③ 资产基线与流量解耦", detail: "静态 Foundry 资源安全评分独立展示在顶栏，不再与动态流量指标混排。" },
        ]}
      />

      {/* Top Control Bar: Domain Switch + Static Asset Posture Pill + Time Window + Local TZ + Single Sync Button */}
      <div className="apple-card px-4 py-3 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="flex items-center gap-1 rounded-xl bg-[#F5F5F7] p-1 text-[12px]">
            <button
              type="button"
              onClick={() => setDomain("cloud")}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition ${
                domain === "cloud" ? "bg-white text-[#1D1D1F] shadow-xs" : "text-[#515154] hover:text-[#1D1D1F]"
              }`}
            >
              <Cloud className="h-3.5 w-3.5 text-[#0071E3]" /> 云端 Foundry
            </button>
            <button
              type="button"
              onClick={() => setDomain("local")}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition ${
                domain === "local" ? "bg-white text-[#1D1D1F] shadow-xs" : "text-[#515154] hover:text-[#1D1D1F]"
              }`}
            >
              <Laptop className="h-3.5 w-3.5 text-emerald-600" /> 本机 Local Edge
            </button>
          </div>

          {/* Static Asset Security Posture Badge (Cleanly decoupled from dynamic path filters!) */}
          {domain === "cloud" && (
            <div
              className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[11px] font-medium ${
                pulse.security_findings.length === 0
                  ? "bg-emerald-500/10 text-emerald-800"
                  : "bg-amber-500/15 text-amber-800"
              }`}
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              <span>资产安全基线 {pulse.security_score}/100</span>
              <span className="opacity-75">
                · {pulse.security_findings.length === 0 ? "已加固" : `${pulse.security_findings.length} 项待收敛`}
              </span>
              <HelpTip
                term="静态资产安全基线（独立于流量路径）"
                what="评估纳管 Foundry 资源是否已开启 Diagnostic 审计日志、是否禁用静态明文 Key (disableLocalAuth=true)。此项为资源配置属性，不随流量路径切换变化。"
              />
            </div>
          )}
        </div>

        {domain === "cloud" ? (
          <div className="flex flex-wrap items-center gap-2">
            {/* Global Time Window Switcher (1h..1y) */}
            <div className="inline-flex items-center rounded-xl bg-[#F5F5F7] p-0.5 text-[11px]">
              <Clock className="h-3 w-3 text-[#86868B] ml-2 mr-1" />
              {(
                [
                  [1, "1h"],
                  [6, "6h"],
                  [24, "24h"],
                  [168, "7d"],
                  [720, "30d"],
                  [8760, "1y"],
                ] as const
              ).map(([wh, lbl]) => (
                <button
                  key={wh}
                  type="button"
                  onClick={() => onChangeWindowHours(wh)}
                  className={`rounded-lg px-2 py-1 font-mono-tabular font-medium transition ${
                    windowHours === wh ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154] hover:text-[#1D1D1F]"
                  }`}
                >
                  {lbl}
                </button>
              ))}
            </div>

            {/* Local Timezone <-> UTC Toggle */}
            <button
              type="button"
              onClick={() => setUseLocalTz((v) => !v)}
              title="切换时间轴显示为本地时区或 UTC 标准时间"
              className="inline-flex items-center gap-1 rounded-xl bg-[#F5F5F7] px-2.5 py-1.5 text-[11px] font-medium text-[#515154] hover:text-[#1D1D1F]"
            >
              <Globe className="h-3 w-3 text-[#0071E3]" />
              {useLocalTz ? "本地时区" : "UTC"}
            </button>

            <FreshnessBadge
              cacheMeta={pulse.cache_meta}
              provenanceLabel="遥测与拓扑同步"
              onForceSync={syncAllCloudAndMonitor}
            />
          </div>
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
          {/* Actionable Posture Banner (Only appears if unhardened resources exist) */}
          {pulse.security_findings.length > 0 && (
            <div className="apple-card p-4 border-l-4 border-l-amber-500 flex flex-col gap-2">
              <div className="text-[12px] font-semibold uppercase tracking-wider text-amber-700">
                待加固资产基线建议 · One-Click Remediation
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
                      onClick={() => handleQuickFix(f.resource_id, f.action)}
                    />
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Interactive Live End-to-End Architecture & Traffic Topology Diagram */}
          <LiveTopologyDiagram
            pulse={pulse}
            windowHours={windowHours}
            scopeKey={scopeKey}
            activePathFilter={pathFilter}
            onSelectPath={onChangePathFilter}
            onNavigateTab={onNavigateTab}
            onRefreshPulse={onRefreshPulse}
          />

          {/* Zero-Config Single-VM / Host Runtime & IMDS Isolation Health Bar */}
          {pulse.daemon?.host_health && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-black/[0.05] bg-white/85 px-4 py-2 text-[11px] text-[#515154]">
              <div className="flex flex-wrap items-center gap-3 font-mono-tabular">
                <span className="inline-flex items-center gap-1.5 font-sans font-medium text-[#1D1D1F]">
                  <span
                    className={`h-2 w-2 rounded-full ${
                      pulse.daemon.background_collector_alive ? "bg-emerald-500" : "bg-amber-500"
                    }`}
                  />
                  治理宿主机稳态 ({pulse.daemon.os}/{pulse.daemon.arch})
                </span>
                {pulse.daemon.host_health.mem_total_mb > 0 && (
                  <span>
                    内存可用 {(pulse.daemon.host_health.mem_avail_mb / 1024).toFixed(1)}G /{" "}
                    {(pulse.daemon.host_health.mem_total_mb / 1024).toFixed(1)}G
                    {pulse.daemon.host_health.swap_total_mb > 0
                      ? ` · Swap ${(pulse.daemon.host_health.swap_total_mb / 1024).toFixed(1)}G`
                      : ""}
                  </span>
                )}
                {pulse.daemon.host_health.disk_free_gb > 0 && (
                  <span>磁盘余量 {pulse.daemon.host_health.disk_free_gb}GB</span>
                )}
                <span>账本库 {pulse.daemon.host_health.sqlite_size_mb}MB</span>
              </div>
              <span
                className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-[11px] font-medium ${
                  pulse.daemon.host_health.imds_docker_isolated
                    ? "bg-emerald-500/10 text-emerald-800"
                    : "bg-amber-500/15 text-amber-900"
                }`}
              >
                <span>
                  {pulse.daemon.host_health.imds_docker_isolated
                    ? "✓ 同机容器云令牌隔离已生效"
                    : "提示：同机部署网关容器建议开启云令牌隔离"}
                </span>
                <HelpTip
                  term="什么是「同机混跑」与「容器云令牌隔离 (IMDS)」？"
                  what="当同一台云服务器同时运行 Foundry Guard (:8787) 与 LiteLLM/NewAPI Docker 容器时，Linux 默认允许容器直接访问云主机隐藏令牌接口 (169.254.169.254)。开启隔离后，容器只能经 :8787 受控网关调用模型，无法越权偷取整机 Azure 托管身份令牌。"
                  basis="在 Ubuntu 服务器执行一次 sudo bash deploy/install-ubuntu.sh --host 0.0.0.0 --port 8787 即可自动写入防火墙隔离规则（不影响任何现有数据与容器）。"
                />
              </span>
            </div>
          )}

          {/* Compact 1-Line Drill Attribution Pill + ? Popover */}
          {(pulse.top_callers || []).some(
            (bp) => bp.principal_email === "canary-sim@sandbox.local" || bp.principal_email === "admin@local.foundry"
          ) && (
            <div className="rounded-2xl border border-amber-500/20 bg-amber-50/60 px-4 py-2 flex flex-wrap items-center justify-between gap-2 text-[12px]">
              <span className="text-amber-950 font-medium inline-flex items-center">
                检测到内置模拟演练记录 (`canary-sim` / 默认管理槽)
                <HelpTip
                  term="canary-sim 与 admin@local.foundry 来源"
                  what="canary-sim@sandbox.local 是点击「攻防演练」生成的模拟金丝雀流水；admin@local.foundry 是本机默认受控密钥经 :8787/v1 转发至云端模型的调用身份（并非本机运行模型）。"
                />
              </span>
              <ActionButton
                size="sm"
                variant="amber"
                label="清理演练数据"
                busyLabel="清理中..."
                doneLabel="已清理"
                onClick={async () => {
                  await apiFetch("/api/v1/ledger/cleanup-simulated", { method: "DELETE" });
                  await onRefreshPulse();
                }}
              />
            </div>
          )}

          {/* LAYER 1: Interactive 4-Path Command Selector Cards (Single Source of Truth for Path Switching!) */}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
            {pathCards.map((pc) => {
              const selected = pathFilter === pc.id;
              return (
                <button
                  key={pc.id}
                  type="button"
                  onClick={() => onChangePathFilter(pc.id)}
                  className={`text-left rounded-2xl p-4 transition-all border ${
                    selected
                      ? `${pc.accentRing} border-transparent`
                      : "border-black/[0.06] bg-white/75 opacity-80 hover:opacity-100 hover:bg-white"
                  }`}
                >
                  <div className="flex items-center justify-between gap-1.5 text-[11px]">
                    <span className="inline-flex items-center gap-1.5 font-semibold text-[#1D1D1F] whitespace-nowrap truncate">
                      <span className={`h-2 w-2 shrink-0 rounded-full ${pc.dotCls}`} />
                      {pc.title}
                    </span>
                    <span
                      className={`shrink-0 whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-medium ${
                        selected ? "bg-[#1D1D1F] text-white" : "bg-[#F5F5F7] text-[#86868B]"
                      }`}
                    >
                      {selected ? "聚焦" : pc.badge}
                    </span>
                  </div>

                  <div className="mt-2 flex items-baseline tabular-nums text-[22px] font-semibold leading-tight tracking-tight text-[#1D1D1F]">
                    {formatUsd(pc.cost)}
                    <EstimateBadge />
                  </div>

                  <div className="mt-1 flex items-center justify-between gap-1 font-mono-tabular text-[12px] font-medium text-[#515154] whitespace-nowrap">
                    <span>{pc.calls} calls</span>
                    <span className="text-[#86868B]">· {formatNumber(pc.tokens)} tok</span>
                  </div>

                  <div className="mt-1 text-[11px] text-[#86868B] truncate">{pc.subtitle}</div>
                </button>
              );
            })}
          </div>

          {/* Smart Day-0 Onboarding Guide when total traffic is 0 */}
          {allCombined.calls === 0 ? (
            <div className="apple-card p-7 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h3 className="text-[16px] font-semibold text-[#1D1D1F]">当前时间窗内暂无模型调用流量 · 3 步快速点亮全链路可观测</h3>
                  <p className="text-[12px] text-[#86868B] mt-0.5">
                    无需先安装 LiteLLM 或 NewAPI！只要你的 Azure 账号下有直连调用，Azure Monitor 旁路会自动在 5~15 分钟内捕获。
                  </p>
                </div>
                <ActionButton
                  size="sm"
                  variant="blue"
                  label="立即拉取云端直连指标"
                  busyLabel="拉取中..."
                  doneLabel="已完成同步"
                  onClick={syncAllCloudAndMonitor}
                />
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3 text-[12px]">
                <button
                  type="button"
                  onClick={() => onNavigateTab("settings")}
                  className="rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/70 p-4 text-left hover:bg-white transition"
                >
                  <div className="font-semibold text-[#1D1D1F]">① 核验 Azure 账号与订阅 →</div>
                  <div className="mt-1 text-[#515154]">前往「连接与授权」确认已登录 Azure CLI 或配置 SP，支持多租户与世纪互联。</div>
                </button>
                <button
                  type="button"
                  onClick={() => onNavigateTab("access")}
                  className="rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/70 p-4 text-left hover:bg-white transition"
                >
                  <div className="font-semibold text-[#1D1D1F]">② 签发受控 Virtual Key 或挂载网关 →</div>
                  <div className="mt-1 text-[#515154]">前往「权限与网关」签发员工最小权限凭证，或一键装配 LiteLLM / NewAPI。</div>
                </button>
                <button
                  type="button"
                  onClick={() => onNavigateTab("ledger")}
                  className="rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/70 p-4 text-left hover:bg-white transition"
                >
                  <div className="font-semibold text-[#1D1D1F]">③ 发送首笔验证请求 →</div>
                  <div className="mt-1 text-[#515154]">前往「全链路账本」点击右上角「攻防与探测演练」，秒级验证四维缓存计费。</div>
                </button>
              </div>
            </div>
          ) : (
            <div className={`space-y-5 transition-opacity duration-150 ${isRevalidating ? "opacity-75" : "opacity-100"}`}>
              {/* LAYER 2: Calibrated Time-Series Chart + Reference Summary Strip */}
              {pulse.timeseries_24h && pulse.timeseries_24h.length > 0 && (
                <TrendTimeSeriesCard
                  buckets={pulse.timeseries_24h}
                  meta={pulse.timeseries_meta}
                  window24h={w}
                  pathFilter={pathFilter}
                  useLocalTz={useLocalTz}
                  selectedStepMinutes={stepMinutes}
                  onSelectStepMinutes={onChangeStepMinutes}
                />
              )}

              {/* LAYER 3: Transparent 4D Model Billing & Unit-Price Calibration Matrix */}
              <Model4DBreakdownCard
                window24h={w}
                byModel={pulse.by_model || []}
                pathFilter={pathFilter}
                onRefreshPulse={onRefreshPulse}
              />
            </div>
          )}

          {/* LAYER 4: Dual-Column Attribution Donut/Bar + Active-First TPM/RPM Quota Watermarks */}
          <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
            <div className="lg:col-span-5">
              <MultiDimensionBreakdownCard pulse={pulse} pathFilter={pathFilter} />
            </div>

            <div className="apple-card p-6 lg:col-span-7 flex flex-col justify-between">
              <div>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
                      已部署模型 TPM / RPM 实时限额水位
                      <HelpTip
                        term="活跃优先的配额滑动水位"
                        what="自动将有实际调用流量的模型置顶展示，空闲零流量部署默认折叠收纳，避免瀑布流干扰视线。"
                        basis="分母源自 Azure Deployment SKU Capacity；分子严格按当前所选流量路径计算滑动窗口吞吐。"
                      />
                    </h3>
                    <p className="text-[12px] text-[#86868B] mt-0.5">
                      当前窗口活跃部署 <span className="font-mono-tabular font-semibold text-[#1D1D1F]">{activeWatermarks.length}</span> 个 · 共纳管 {pulse.watermarks.length} 个（分母读取自 Azure 配额上限，分子源自真实流量，零主动压测）
                    </p>
                  </div>

                  {idleWatermarks.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setShowIdleWatermarks((v) => !v)}
                      className="rounded-full bg-[#F5F5F7] px-3 py-1 text-[11px] font-medium text-[#515154] hover:text-[#1D1D1F]"
                    >
                      {showIdleWatermarks ? "收起零流量空闲部署" : `展开其余 ${idleWatermarks.length} 个空闲部署`}
                    </button>
                  )}
                </div>

                <div className="mt-4 space-y-3.5 max-h-80 overflow-y-auto pr-1">
                  {visibleWatermarks.map((wm) => {
                    const isActive = wm.live_tpm > 0 || (wm.window_calls || 0) > 0;
                    return (
                      <div
                        key={wm.id}
                        className={`rounded-xl p-2.5 transition ${
                          isActive ? "bg-[#F5F5F7]/70 border border-black/[0.05]" : "opacity-75"
                        }`}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2 text-[13px]">
                          <div className="flex items-center gap-2 min-w-0">
                            <span className="rounded-md bg-white px-2 py-0.5 text-[11px] font-mono-tabular text-[#515154] border border-black/[0.05]">
                              {wm.region} · {wm.resource_name}
                            </span>
                            <span className="font-semibold text-[#1D1D1F] truncate">{wm.deployment_name}</span>
                            {(wm.window_calls || 0) > 0 && (
                              <span className="rounded-full bg-emerald-500/12 px-2 py-0.5 text-[11px] font-mono-tabular font-medium text-emerald-800">
                                区间 {wm.window_calls} calls · {formatNumber(wm.window_tokens || 0)}
                              </span>
                            )}
                            {wm.is_voice_brain === 1 && (
                              <span className="inline-flex items-center gap-1 rounded-full bg-[#0071E3]/10 px-2 py-0.5 text-[11px] font-medium text-[#0071E3]">
                                <Sparkles className="h-2.5 w-2.5" /> 自举大脑
                              </span>
                            )}
                          </div>
                          <div className="font-mono-tabular text-[11px] text-[#515154]">
                            TPM {formatNumber(wm.live_tpm)} / {formatNumber(wm.allocated_tpm)} ({wm.tpm_utilization_pct}%) · RPM {wm.live_rpm}/{wm.allocated_rpm}
                          </div>
                        </div>
                        <div className="mt-1.5 h-2 w-full overflow-hidden rounded-full bg-black/[0.06]">
                          <div
                            style={{ width: `${wm.live_tpm > 0 ? Math.max(3, wm.tpm_utilization_pct) : 0}%` }}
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
                    );
                  })}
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
                    <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-semibold text-emerald-700">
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
  const [studioSection, setStudioSection] = useState<"quotas" | "deployments">("quotas");
  const [depPage, setDepPage] = useState(1);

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

  const depPageSize = 8;
  const totalDepPages = Math.max(1, Math.ceil(deployments.length / depPageSize));
  const safeDepPage = Math.min(depPage, totalDepPages);
  const pagedDeployments = deployments.slice((safeDepPage - 1) * depPageSize, safeDepPage * depPageSize);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <ModuleGuideBanner
          storageKey="foundry_studio"
          title="模型目录、区域配额与装配"
          summary="先按厂商/区域查看订阅真实剩余 TPM，点击单元格自动带入右侧装配单"
          steps={[
            { label: "① 配额依据", detail: "读取微软官方 ARM Usages API 的订阅级真实限额。" },
            { label: "② 分组过滤", detail: "自动剥离 AccountCount 指标，按已部署优先与厂商分组。" },
            { label: "③ 动作边界", detail: "默认控制面预装配并生成等效 az 命令，不盲改云端。" },
          ]}
        />

        <div className="inline-flex rounded-2xl border border-black/[0.06] bg-white p-1 text-[12px] shadow-2xs">
          <button
            type="button"
            onClick={() => setStudioSection("quotas")}
            className={`rounded-xl px-4 py-1.5 font-medium transition ${
              studioSection === "quotas" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
            }`}
          >
            区域配额与新建装配
          </button>
          <button
            type="button"
            onClick={() => setStudioSection("deployments")}
            className={`rounded-xl px-4 py-1.5 font-medium transition ${
              studioSection === "deployments" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
            }`}
          >
            已纳管模型部署 ({deployments.length})
          </button>
        </div>
      </div>

      {studioSection === "quotas" && (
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
                      <div className="flex items-center justify-between text-[11px] font-mono-tabular text-[#86868B]">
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
                          <span className="shrink-0 rounded-full bg-emerald-500/15 px-1.5 py-0.5 text-[11px] font-semibold text-emerald-700">
                            已部署
                          </span>
                        )}
                      </div>
                      <div className="mt-2 flex items-baseline justify-between font-mono-tabular">
                        <span className={`text-[13px] font-semibold ${q.available_tpm_k >= 150 ? "text-emerald-600" : "text-amber-600"}`}>
                          {q.available_tpm_k}K TPM 可用
                        </span>
                        <span className="text-[11px] text-[#86868B]">上限 {q.total_tpm_k}K</span>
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
      )}

      {/* Active Deployments & Live Scaling (Paginated in Dedicated View) */}
      {studioSection === "deployments" && (
      <div className="apple-card p-6">
        <div className="flex items-center justify-between">
          <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
            已纳管模型部署列表 ({deployments.length})
            <HelpTip term="快捷容量调整" what="点击 ±50K 可调整受控网关侧配额水位，按钮自带执行冷却保护。" />
          </h3>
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
              {pagedDeployments.map((d) => (
                <tr key={d.id}>
                  <td className="py-3 font-medium text-[#1D1D1F]">
                    <div className="flex items-center gap-2">
                      <span>{d.deployment_name}</span>
                      {d.is_voice_brain === 1 && (
                        <span className="rounded-full bg-[#0071E3]/10 px-2 py-0.5 text-[11px] text-[#0071E3]">AI Brain</span>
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
          {totalDepPages > 1 && (
            <div className="mt-3 flex items-center justify-between border-t border-black/[0.05] pt-3 text-[11px] text-[#515154]">
              <span>
                共 {deployments.length} 个部署 · 第 {safeDepPage}/{totalDepPages} 页
              </span>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={safeDepPage <= 1}
                  onClick={() => setDepPage((p) => Math.max(1, p - 1))}
                  className="rounded-lg border border-black/10 bg-white px-2.5 py-1 disabled:opacity-40"
                >
                  上一页
                </button>
                <button
                  type="button"
                  disabled={safeDepPage >= totalDepPages}
                  onClick={() => setDepPage((p) => Math.min(totalDepPages, p + 1))}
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
    </div>
  );
};
