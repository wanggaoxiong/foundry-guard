import React, { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  Building2,
  Calculator,
  Clock,
  Cpu,
  Download,
  GitBranch,
  KeyRound,
  ListOrdered,
  Play,
  RefreshCw,
  Settings2,
  ShieldBan,
  Sparkles,
  Trash2,
  Wrench,
  X,
} from "lucide-react";
import { API_BASE, apiFetch, formatNumber, formatUsd, getConsoleSessionToken } from "../lib/api";
import type { Principal, TabId, UnifiedLedgerAnalytics, UnifiedStreamRow } from "../types/api";
import { ActionButton, HelpTip, MaskedSecretInput } from "./ActionPrimitives";
import { formatBucketClock } from "./AnalyticsCharts";

type LedgerDim = "stream" | "keys" | "models" | "time" | "org" | "copilot";

export const UnifiedLedgerHubView: React.FC<{
  principals: Principal[];
  scopeKey?: string;
  availableRegions?: string[];
  availableSubscriptions?: Array<{ subscription_id: string; subscription_name: string }>;
  initialDim?: LedgerDim;
  viewScope?: "foundry" | "copilot";
  onNavigateTab?: (tab: TabId) => void;
  onRefreshGlobal: () => Promise<void>;
}> = ({
  principals,
  scopeKey = "all",
  availableRegions = [],
  availableSubscriptions = [],
  initialDim,
  viewScope = "foundry",
  onNavigateTab,
  onRefreshGlobal,
}) => {
  const [dim, setDim] = useState<LedgerDim>(viewScope === "copilot" ? "copilot" : initialDim || "keys");

  useEffect(() => {
    if (viewScope === "copilot") {
      setDim("copilot");
    } else if (initialDim && initialDim !== "copilot") {
      setDim(initialDim);
    } else if (dim === "copilot") {
      setDim("keys");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialDim, viewScope]);

  const [windowHours, setWindowHours] = useState<number>(168);
  const [includeSimulated, setIncludeSimulated] = useState<boolean>(true);
  const [filterRegion, setFilterRegion] = useState<string>("");
  const [filterChannel, setFilterChannel] = useState<string>("all");
  const [onlyLongContext, setOnlyLongContext] = useState<boolean>(false);
  const [data, setData] = useState<UnifiedLedgerAnalytics | null>(null);
  const [selectedRow, setSelectedRow] = useState<UnifiedStreamRow | null>(null);
  const [showDrills, setShowDrills] = useState(false);
  const [showOrgBillingDrawer, setShowOrgBillingDrawer] = useState(false);
  const [copilotTableTab, setCopilotTableTab] = useState<"local_models" | "org_seats">("local_models");
  const [page, setPage] = useState(1);
  const pageSize = 15;

  // GitHub Copilot EMEU / ACR Connector Form State
  const [ghEnabled, setGhEnabled] = useState(false);
  const [ghPreferredUser, setGhPreferredUser] = useState("");
  const [ghScopeType, setGhScopeType] = useState<"org" | "enterprise">("org");
  const [ghOrg, setGhOrg] = useState("");
  const [ghAuthMode, setGhAuthMode] = useState<"gh_cli" | "pat_token">("gh_cli");
  const [ghToken, setGhToken] = useState("");
  const [ghPlan, setGhPlan] = useState<"business" | "enterprise">("enterprise");
  const [ghSeatsOverride, setGhSeatsOverride] = useState(0);
  const [ghAcrSubId, setGhAcrSubId] = useState("");

  const buildAnalyticsQuery = useCallback(() => {
    const sp = new URLSearchParams({
      window_hours: String(windowHours),
      include_simulated: String(includeSimulated),
      utc_offset_minutes: String(-new Date().getTimezoneOffset()),
    });
    if (filterRegion) sp.set("region", filterRegion);
    if (scopeKey.startsWith("acct:")) sp.set("account_id", scopeKey.slice(5));
    if (scopeKey.startsWith("sub:")) sp.set("subscription_id", scopeKey.slice(4));
    return sp.toString();
  }, [filterRegion, includeSimulated, scopeKey, windowHours]);

  const loadAnalytics = useCallback(async () => {
    const res = await apiFetch<UnifiedLedgerAnalytics>(`/api/v1/ledger/analytics?${buildAnalyticsQuery()}`);
    setData(res);
    const cfg = res.github_copilot?.config || {};
    setGhEnabled(Boolean(res.github_copilot?.enabled));
    setGhPreferredUser(String(cfg.preferred_gh_user || res.github_copilot?.detected_github_user || ""));
    setGhScopeType((cfg.scope_type as "org" | "enterprise") || "org");
    setGhOrg(String(cfg.org_or_enterprise || ""));
    setGhAuthMode((cfg.auth_mode as "gh_cli" | "pat_token") || "gh_cli");
    setGhPlan((cfg.plan_tier as "business" | "enterprise") || "enterprise");
    setGhSeatsOverride(Number(cfg.assigned_seats_override || 0));
    setGhAcrSubId(String(cfg.azure_acr_subscription_id || ""));
  }, [buildAnalyticsQuery]);

  useEffect(() => {
    void loadAnalytics();
  }, [loadAnalytics]);

  useEffect(() => {
    setPage(1);
  }, [scopeKey, windowHours, filterRegion, includeSimulated, filterChannel, onlyLongContext]);

  const cleanupSimulatedDrills = async () => {
    await apiFetch("/api/v1/ledger/cleanup-simulated", { method: "POST" });
    await loadAnalytics();
    await onRefreshGlobal();
  };

  const simulateDrill = async (scenario: "normal" | "theft") => {
    await apiFetch(`/api/v1/ledger/simulate?scenario=${scenario}`, { method: "POST" });
    setShowDrills(false);
    await loadAnalytics();
    await onRefreshGlobal();
  };

  const exportCsv = async () => {
    const tok = getConsoleSessionToken();
    const resp = await fetch(`${API_BASE}/api/v1/ledger/export.csv?${buildAnalyticsQuery()}`, {
      headers: tok ? { "X-FG-Session": tok } : {},
    });
    if (!resp.ok) {
      if (resp.status === 401) {
        window.dispatchEvent(new CustomEvent("fg:auth-required"));
      }
      throw new Error(`导出失败 (HTTP ${resp.status})`);
    }
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `foundry-guard-4d-ledger-${windowHours}h.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const saveGitHubCopilotConfig = async () => {
    await apiFetch("/api/v1/github-copilot", {
      method: "PUT",
      body: JSON.stringify({
        enabled: ghEnabled,
        preferred_gh_user: ghPreferredUser,
        org_or_enterprise: ghOrg.trim(),
        scope_type: ghScopeType,
        auth_mode: ghAuthMode,
        github_token: ghToken,
        plan_tier: ghPlan,
        assigned_seats_override: Number(ghSeatsOverride) || 0,
        azure_acr_subscription_id: ghAcrSubId,
        monthly_overage_cap_usd: 500.0,
      }),
    });
    setGhToken("");
    setShowOrgBillingDrawer(false);
    await loadAnalytics();
  };

  const switchGhAccount = async (login: string) => {
    setGhPreferredUser(login);
    await apiFetch(`/api/v1/github-copilot?refresh=true&preferred_gh_user=${encodeURIComponent(login)}`);
    await loadAnalytics();
  };

  const refreshCopilotLive = async () => {
    await apiFetch("/api/v1/github-copilot?refresh=true");
    await loadAnalytics();
  };

  if (!data) {
    return <div className="apple-card p-10 text-center text-[13px] text-[#86868B]">正在汇总多维全链路四维账本...</div>;
  }

  const t = data.totals;
  const gh = data.github_copilot;
  const filteredStream = data.unified_stream.filter((row) => {
    if (filterChannel !== "all" && row.channel !== filterChannel) return false;
    if (onlyLongContext && !row.is_long_context) return false;
    return true;
  });
  const pagedStream = filteredStream.slice((page - 1) * pageSize, page * pageSize);
  const totalPages = Math.max(1, Math.ceil(filteredStream.length / pageSize));

  return (
    <div className="space-y-5">
      {/* 1. Dual-Track Enterprise AI Financial Summary (Azure Foundry 4D + Optional GitHub Copilot EMEU/ACR) */}
      <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
        <div className="apple-card p-4">
          <div className="text-[11px] font-medium text-[#86868B]">
            轨 1 · Azure Foundry 四维实付
            <HelpTip
              term="Azure Foundry 全链路去重实付"
              what="合并云端直连旁路、内置网关 (:8787) 与远端 LiteLLM/NewAPI 流量后的真实账单（已自动剔除跨路径重复计数）。"
            />
          </div>
          <div className="mt-1 flex items-baseline justify-between font-mono-tabular">
            <span className="text-2xl font-semibold text-[#1D1D1F]">{formatUsd(t.foundry_cost_usd)}</span>
            <span className="text-[11px] font-medium text-emerald-700">缓存省 {formatUsd(t.foundry_cache_savings_usd)}</span>
          </div>
          <div className="mt-1 text-[11px] text-[#515154] font-mono-tabular">
            {t.calls} calls · 合计 {formatNumber(t.total_tokens)} tok
          </div>
        </div>

        <div className="apple-card p-4">
          <div className="text-[11px] font-medium text-[#86868B]">四维 Token 全景构成 (In / CR / CW / Out)</div>
          <div className="mt-1.5 grid grid-cols-2 gap-1 text-[11px] font-mono-tabular">
            <div>In: <strong className="text-[#1D1D1F]">{formatNumber(t.uncached_input_tokens)}</strong></div>
            <div className="text-indigo-600">C-Read: <strong>{formatNumber(t.cache_read_tokens)}</strong></div>
            <div className="text-amber-700">C-Write: <strong>{formatNumber(t.cache_write_tokens)}</strong></div>
            <div className="text-[#0071E3]">Out: <strong>{formatNumber(t.output_tokens)}</strong></div>
          </div>
        </div>

        <div className="apple-card p-4">
          <div className="text-[11px] font-medium text-[#86868B]">工作时段 vs 深夜非工作时段消耗</div>
          <div className="mt-1 flex items-baseline justify-between font-mono-tabular">
            <span className="text-xl font-semibold text-[#1D1D1F]">{formatUsd(t.work_hours_cost_usd)}</span>
            <span className={`text-[11px] font-medium ${t.off_hours_calls > 0 ? "text-amber-700" : "text-[#86868B]"}`}>
              夜间 {formatUsd(t.off_hours_cost_usd)} ({t.off_hours_calls} 次)
            </span>
          </div>
          <div className="mt-1 text-[11px] text-[#515154]">识别下班后无人值守脚本或疑似异常盗刷</div>
        </div>

        <button
          type="button"
          onClick={() => (onNavigateTab ? onNavigateTab("copilot_acr") : setDim("copilot"))}
          className="apple-card p-4 text-left hover:border-indigo-500/40 transition"
        >
          <div className="flex items-center justify-between gap-2 text-[11px] font-medium text-[#86868B]">
            <span className="truncate">轨 2 · GitHub Copilot</span>
            <span className="shrink-0 whitespace-nowrap rounded-full bg-indigo-50 px-2 py-0.5 text-[10px] font-semibold text-indigo-700">
              {gh.enabled ? "已并总账" : gh.personal_seat_quota ? "实时已探活" : "查看专账"}
            </span>
          </div>
          <div className="mt-1 flex items-baseline justify-between gap-2 font-mono-tabular">
            <span className="text-2xl font-semibold text-[#1D1D1F]">
              {gh.enabled && gh.total_azure_acr_impact_usd > 0
                ? formatUsd(gh.total_azure_acr_impact_usd)
                : gh.personal_seat_quota && gh.personal_seat_quota.entitlement > 0
                ? `${gh.personal_seat_quota.used_pct}%`
                : "$0.00"}
            </span>
            {gh.personal_seat_quota && gh.personal_seat_quota.entitlement > 0 ? (
              <span className="text-[11px] text-indigo-700 truncate">
                {formatNumber(gh.personal_seat_quota.credits_used)} / {formatNumber(gh.personal_seat_quota.entitlement)}
              </span>
            ) : gh.enabled && gh.zombie_seats_30d > 0 ? (
              <span className="text-[11px] text-amber-700">闲置 {gh.zombie_seats_30d} 席</span>
            ) : null}
          </div>
          <div className="mt-1 text-[11px] text-[#515154] truncate">
            {gh.personal_seat_quota && gh.personal_seat_quota.entitlement > 0
              ? `${gh.personal_seat_quota.login} · 超额 ACR $0.00`
              : gh.enabled
              ? `总 AI 账单 ${formatUsd(t.combined_enterprise_ai_usd)}`
              : "进入 Copilot Credit 与 ACR 专账 →"}
          </div>
        </button>
      </div>

      {/* Compact 1-Line Simulated Drill Pill + ? Popover */}
      {data.simulated_rows_detected > 0 && (
        <div className="rounded-2xl border border-amber-500/20 bg-amber-50/55 px-4 py-2 flex flex-wrap items-center justify-between gap-3 text-[12px]">
          <span className="text-amber-950 font-medium inline-flex items-center">
            含 {data.simulated_rows_detected} 条内置演练记录 (`canary-sim` / 跨国测试 IP)
            <HelpTip
              term="演练测试记录说明"
              what="canary-sim@sandbox.local 及圣保罗 45.90.12.77 / 法兰克福 185.44.91.2 均由右上角「攻防演练」按钮生成，用于验证秒级熔断与四维记账，并非外部入侵。"
            />
          </span>
          <div className="flex items-center gap-2 shrink-0">
            <label className="inline-flex items-center gap-1.5 text-[11px] text-amber-900 cursor-pointer">
              <input
                type="checkbox"
                checked={!includeSimulated}
                onChange={(e) => setIncludeSimulated(!e.target.checked)}
              />
              仅看真实业务流量
            </label>
            <ActionButton
              size="sm"
              variant="amber"
              label="一键清理历史演练数据"
              busyLabel="清理中..."
              doneLabel="已清空演练记录"
              icon={<Trash2 className="h-3 w-3" />}
              onClick={cleanupSimulatedDrills}
            />
          </div>
        </div>
      )}

      {/* 2. Non-Waterfall Dimension Switcher + Time/Region/CSV Toolbar (Only rendered on Foundry 5D Ledger page!) */}
      {viewScope !== "copilot" && (
      <div className="apple-card p-3.5 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap gap-1 rounded-xl bg-[#F5F5F7] p-1 text-[12px]">
          {(
            [
              ["keys", "密钥使用时间与健康度", KeyRound],
              ["models", "模型四维与长程精算", Cpu],
              ["time", "时间与班次热力", Clock],
              ["org", "订阅与资源分摊", Building2],
              ["stream", "全链路逐笔/分桶明细", ListOrdered],
            ] as const
          ).map(([id, lbl, Icon]) => (
            <button
              key={id}
              type="button"
              onClick={() => {
                setDim(id);
                setPage(1);
              }}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition ${
                dim === id ? "bg-white text-[#1D1D1F] shadow-xs" : "text-[#515154] hover:text-[#1D1D1F]"
              }`}
            >
              <Icon className={`h-3.5 w-3.5 ${dim === id ? "text-[#0071E3]" : "text-[#86868B]"}`} />
              {lbl}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-xl bg-[#F5F5F7] p-0.5 text-[11px] font-mono-tabular">
            {(
              [
                [24, "24h"],
                [168, "7d"],
                [720, "30d"],
              ] as const
            ).map(([wh, lbl]) => (
              <button
                key={wh}
                type="button"
                onClick={() => setWindowHours(wh)}
                className={`rounded-lg px-2.5 py-1 font-medium ${
                  windowHours === wh ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
                }`}
              >
                {lbl}
              </button>
            ))}
          </div>

          <select
            value={filterRegion}
            onChange={(e) => setFilterRegion(e.target.value)}
            className="rounded-full border border-black/10 bg-[#F5F5F7] px-3 py-1 text-[11px]"
          >
            <option value="">全部区域</option>
            {Array.from(
              new Set([
                "eastus",
                "eastus2",
                "swedencentral",
                "westus3",
                ...availableRegions,
                ...(data?.unified_stream || []).map((r) => r.region),
              ])
            )
              .filter(Boolean)
              .sort()
              .map((reg) => (
                <option key={reg} value={reg}>
                  {reg}
                </option>
              ))}
          </select>

          <ActionButton
            size="sm"
            variant="secondary"
            label="导出 CSV"
            busyLabel="生成中..."
            doneLabel="已导出"
            icon={<Download className="h-3 w-3" />}
            onClick={exportCsv}
          />

          <div className="relative">
            <button
              type="button"
              onClick={() => setShowDrills((v) => !v)}
              className="inline-flex items-center gap-1 rounded-full border border-black/12 bg-white px-3 py-1 text-[11px] font-medium text-[#515154] hover:text-[#1D1D1F]"
            >
              <Wrench className="h-3 w-3 text-[#0071E3]" /> 演练工具
            </button>
            {showDrills && (
              <div className="absolute right-0 top-full z-30 mt-2 w-68 rounded-2xl border border-black/10 bg-white p-3 shadow-xl space-y-2">
                <div className="text-[11px] text-[#86868B]">生成带标记的沙箱探测记录（可随时一键清空）</div>
                <ActionButton
                  size="full"
                  variant="secondary"
                  label="模拟 80% 缓存命中调用"
                  busyLabel="写入中..."
                  doneLabel="已生成"
                  icon={<Play className="h-3 w-3 text-[#0071E3]" />}
                  onClick={() => simulateDrill("normal")}
                />
                <ActionButton
                  size="full"
                  variant="amber"
                  label="模拟跨三国 IP 异常调用"
                  busyLabel="触发中..."
                  doneLabel="已生成告警"
                  icon={<AlertTriangle className="h-3 w-3" />}
                  onClick={() => simulateDrill("theft")}
                />
              </div>
            )}
          </div>
        </div>
      </div>
      )}

      {/* 3. Active Dimension Table / View (Strictly 1 Focused Surface at a Time — Zero Waterfall!) */}
      {dim === "keys" && (
        <div className="apple-card overflow-hidden">
          <div className="border-b border-black/[0.05] px-5 py-3 flex items-center justify-between">
            <div>
              <h3 className="text-[14px] font-semibold text-[#1D1D1F]">密钥与访问入口生命周期健康账本（含四维 Token 与僵尸 Key 识别）</h3>
              <p className="text-[11px] text-[#86868B]">
                追踪每把密钥创建时间、最近活跃时间、闲置天数、夜间调用比例及完整 Input / Cache Read / Cache Write / Output 消耗
              </p>
            </div>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-[12px]">
              <thead>
                <tr className="border-b border-black/[0.06] bg-[#F5F5F7]/75 text-[11px] text-[#86868B]">
                  <th className="px-4 py-2.5">身份 / 密钥来源说明</th>
                  <th className="px-3 py-2.5">密钥使用时间 & 健康状态</th>
                  <th className="px-3 py-2.5 text-right">调用 (夜间)</th>
                  <th className="px-3 py-2.5 text-right">Input (未命中)</th>
                  <th className="px-3 py-2.5 text-right">Cache Read</th>
                  <th className="px-3 py-2.5 text-right">Cache Write</th>
                  <th className="px-3 py-2.5 text-right">Output 输出</th>
                  <th className="px-4 py-2.5 text-right">实付 / 预算水位</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-black/[0.05]">
                {data.by_key_lifecycle.map((k) => {
                  const badgeCls =
                    k.health === "healthy_active" || k.health === "direct_bypass"
                      ? "bg-emerald-500/12 text-emerald-800"
                      : k.health === "frozen"
                      ? "bg-slate-200 text-slate-600"
                      : "bg-amber-500/15 text-amber-900";
                  return (
                    <tr key={k.principal_email} className="hover:bg-[#F5F5F7]/60">
                      <td className="px-4 py-3">
                        <div className="font-semibold text-[#1D1D1F]">{k.display_name}</div>
                        <div className="font-mono-tabular text-[11px] text-[#515154]">{k.key_label}</div>
                        <div className="text-[10px] text-[#86868B]">{k.origin_desc}</div>
                      </td>
                      <td className="px-3 py-3">
                        <span className={`inline-block rounded-full px-2 py-0.5 text-[10px] font-medium ${badgeCls}`}>
                          {k.health_label}
                        </span>
                        <div className="mt-1 font-mono-tabular text-[10.5px] text-[#515154]">
                          {k.last_used_at
                            ? `最近活跃: ${formatBucketClock(k.last_used_at, k.last_used_at.slice(0, 16), true, true)}`
                            : "尚无通过 :8787 网关调用记录"}
                        </div>
                        {k.created_at && (
                          <div className="font-mono-tabular text-[10px] text-[#86868B]">
                            创建 {k.created_at.slice(0, 10)} (存活 {k.key_age_days}d · {k.distinct_ips} IP)
                          </div>
                        )}
                      </td>
                      <td className="px-3 py-3 text-right font-mono-tabular">
                        <div className="font-semibold text-[#1D1D1F]">{k.calls}</div>
                        {k.off_hours_calls > 0 && <div className="text-[10px] text-amber-700">夜间 {k.off_hours_calls}</div>}
                      </td>
                      <td className="px-3 py-3 text-right font-mono-tabular">{formatNumber(k.uncached_input_tokens)}</td>
                      <td className="px-3 py-3 text-right font-mono-tabular text-indigo-600">{formatNumber(k.cache_read_tokens)}</td>
                      <td className="px-3 py-3 text-right font-mono-tabular text-amber-700">{formatNumber(k.cache_write_tokens)}</td>
                      <td className="px-3 py-3 text-right font-mono-tabular text-[#0071E3]">{formatNumber(k.output_tokens)}</td>
                      <td className="px-4 py-3 text-right font-mono-tabular">
                        <div className="font-semibold text-[#1D1D1F]">{formatUsd(k.cost_usd)}</div>
                        {k.daily_budget_usd > 0 ? (
                          <div className="text-[10px] text-[#86868B]">
                            今日 {formatUsd(k.spent_today_usd)} / ${k.daily_budget_usd}
                          </div>
                        ) : (
                          <div className="text-[10px] text-emerald-700">省 {formatUsd(k.cache_savings_usd)}</div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {dim === "models" && (
        <div className="apple-card overflow-hidden">
          <div className="border-b border-black/[0.05] px-5 py-3">
            <h3 className="text-[14px] font-semibold text-[#1D1D1F]">按模型四维成本、缓存命中率与延迟矩阵</h3>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-[12px]">
              <thead>
                <tr className="border-b border-black/[0.06] bg-[#F5F5F7]/75 text-[11px] text-[#86868B]">
                  <th className="px-4 py-2.5">模型 & 所在 Foundry 资源</th>
                  <th className="px-3 py-2.5 text-right">调用数</th>
                  <th className="px-3 py-2.5 text-right">Input ($/M)</th>
                  <th className="px-3 py-2.5 text-right">Cache Read (命中率)</th>
                  <th className="px-3 py-2.5 text-right">Cache Write</th>
                  <th className="px-3 py-2.5 text-right">Output ($/M)</th>
                  <th className="px-4 py-2.5 text-right">实付总额 / 缓存省</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-black/[0.05]">
                {data.by_model_4d.map((m) => (
                  <tr key={m.model_name} className="hover:bg-[#F5F5F7]/60">
                    <td className="px-4 py-3">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-semibold text-[#1D1D1F]">{m.model_name}</span>
                        {m.pricing_tier_badge && (
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                              (m.long_context_calls || 0) > 0
                                ? "bg-purple-500/15 text-purple-900"
                                : m.pricing_tier_badge.includes("近")
                                ? "bg-amber-500/15 text-amber-900"
                                : "bg-[#F5F5F7] text-[#515154]"
                            }`}
                          >
                            {m.pricing_tier_badge}
                          </span>
                        )}
                      </div>
                      <div className="font-mono-tabular text-[10.5px] text-[#86868B]">{m.resources.join(" · ")}</div>
                    </td>
                    <td className="px-3 py-3 text-right font-mono-tabular font-semibold">{m.calls}</td>
                    <td className="px-3 py-3 text-right font-mono-tabular">
                      <div>{formatNumber(m.uncached_input_tokens)}</div>
                      <div className="text-[10px] text-[#86868B]">@${m.rates.input_per_1m}/M</div>
                    </td>
                    <td className="px-3 py-3 text-right font-mono-tabular">
                      <div className="text-indigo-600">{formatNumber(m.cache_read_tokens)}</div>
                      <div className="text-[10px] text-[#86868B]">{m.cache_hit_pct}% · @${m.rates.cache_read_per_1m}/M</div>
                    </td>
                    <td className="px-3 py-3 text-right font-mono-tabular">
                      <div className="text-amber-700">{formatNumber(m.cache_write_tokens)}</div>
                      <div className="text-[10px] text-[#86868B]">@${m.rates.cache_write_per_1m}/M</div>
                    </td>
                    <td className="px-3 py-3 text-right font-mono-tabular">
                      <div className="text-[#0071E3]">{formatNumber(m.output_tokens)}</div>
                      <div className="text-[10px] text-[#86868B]">@${m.rates.output_per_1m}/M</div>
                    </td>
                    <td className="px-4 py-3 text-right font-mono-tabular">
                      <div className="font-semibold text-[#1D1D1F]">{formatUsd(m.cost_usd)}</div>
                      <div className="text-[10px] text-emerald-700">省 {formatUsd(m.cache_savings_usd)}</div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {dim === "time" && (
        <div className="apple-card overflow-hidden">
          <div className="border-b border-black/[0.05] px-5 py-3">
            <h3 className="text-[14px] font-semibold text-[#1D1D1F]">按时间窗口与工作/夜间班次四维对账表</h3>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-[12px]">
              <thead>
                <tr className="border-b border-black/[0.06] bg-[#F5F5F7]/75 text-[11px] text-[#86868B]">
                  <th className="px-4 py-2.5">本地时段 / 日期</th>
                  <th className="px-3 py-2.5">班次属性</th>
                  <th className="px-3 py-2.5 text-right">调用次数</th>
                  <th className="px-3 py-2.5 text-right">Input</th>
                  <th className="px-3 py-2.5 text-right">Cache Read</th>
                  <th className="px-3 py-2.5 text-right">Cache Write</th>
                  <th className="px-3 py-2.5 text-right">Output</th>
                  <th className="px-4 py-2.5 text-right">时段实付</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-black/[0.05]">
                {data.by_time_shift.map((ts) => (
                  <tr key={ts.period_label} className="hover:bg-[#F5F5F7]/60 font-mono-tabular">
                    <td className="px-4 py-2.5 font-semibold text-[#1D1D1F]">{ts.period_label}</td>
                    <td className="px-3 py-2.5 font-sans">
                      <span
                        className={`rounded-full px-2 py-0.5 text-[10px] ${
                          ts.shift_tag.includes("夜间") ? "bg-amber-500/15 text-amber-900" : "bg-[#F5F5F7] text-[#515154]"
                        }`}
                      >
                        {ts.shift_tag}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 text-right">{ts.calls}</td>
                    <td className="px-3 py-2.5 text-right">{formatNumber(ts.uncached_input_tokens)}</td>
                    <td className="px-3 py-2.5 text-right text-indigo-600">{formatNumber(ts.cache_read_tokens)}</td>
                    <td className="px-3 py-2.5 text-right text-amber-700">{formatNumber(ts.cache_write_tokens)}</td>
                    <td className="px-3 py-2.5 text-right text-[#0071E3]">{formatNumber(ts.output_tokens)}</td>
                    <td className="px-4 py-2.5 text-right font-semibold text-[#1D1D1F]">{formatUsd(ts.cost_usd)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {dim === "org" && (
        <div className="apple-card overflow-hidden">
          <div className="border-b border-black/[0.05] px-5 py-3">
            <h3 className="text-[14px] font-semibold text-[#1D1D1F]">按 Azure 订阅 · Foundry 资源 · 通道覆盖率财务分摊表</h3>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-[12px]">
              <thead>
                <tr className="border-b border-black/[0.06] bg-[#F5F5F7]/75 text-[11px] text-[#86868B]">
                  <th className="px-4 py-2.5">订阅 & Foundry 资源 (Region)</th>
                  <th className="px-3 py-2.5 text-right">直连 vs 受控网关调用</th>
                  <th className="px-3 py-2.5 text-right">Input</th>
                  <th className="px-3 py-2.5 text-right">Cache Read</th>
                  <th className="px-3 py-2.5 text-right">Cache Write</th>
                  <th className="px-3 py-2.5 text-right">Output</th>
                  <th className="px-4 py-2.5 text-right">分摊实付 / 缓存省</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-black/[0.05]">
                {data.by_org_sub.map((o) => (
                  <tr key={o.scope_label} className="hover:bg-[#F5F5F7]/60">
                    <td className="px-4 py-3">
                      <div className="font-semibold text-[#1D1D1F]">{o.resource_name} ({o.region})</div>
                      <div className="text-[11px] text-[#86868B]">订阅: {o.subscription_name}</div>
                    </td>
                    <td className="px-3 py-3 text-right font-mono-tabular text-[11px]">
                      直连 {o.direct_calls} · 网关 {o.governed_calls}
                    </td>
                    <td className="px-3 py-3 text-right font-mono-tabular">{formatNumber(o.uncached_input_tokens)}</td>
                    <td className="px-3 py-3 text-right font-mono-tabular text-indigo-600">{formatNumber(o.cache_read_tokens)}</td>
                    <td className="px-3 py-3 text-right font-mono-tabular text-amber-700">{formatNumber(o.cache_write_tokens)}</td>
                    <td className="px-3 py-3 text-right font-mono-tabular text-[#0071E3]">{formatNumber(o.output_tokens)}</td>
                    <td className="px-4 py-3 text-right font-mono-tabular">
                      <div className="font-semibold text-[#1D1D1F]">{formatUsd(o.cost_usd)}</div>
                      <div className="text-[10px] text-emerald-700">省 {formatUsd(o.cache_savings_usd)}</div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {dim === "stream" && (
        <div className="apple-card overflow-hidden">
          <div className="border-b border-black/[0.05] px-5 py-3 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-[14px] font-semibold text-[#1D1D1F]">
                全链路统一四维账单流（直连旁路 · :8787 网关 · LiteLLM · NewAPI）
                <HelpTip
                  term="如何识别哪些请求触发了长程高阶计费？"
                  what="无需拦截业务请求：每一笔单次总输入跨越模型长程线（GPT/Astra >272K，Claude >200K）的记录都会自动打上紫色「⚡ 长程」标签并按对应长程单价计费；勾选右侧开关可一键只看长程高价请求。"
                />
              </h3>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-[11.5px]">
              <select
                value={filterChannel}
                onChange={(e) => {
                  setFilterChannel(e.target.value);
                  setPage(1);
                }}
                className="rounded-full border border-black/10 bg-[#F5F5F7] px-3 py-1 text-[11px]"
              >
                <option value="all">全部 4 路通道</option>
                <option value="azure_monitor_direct">路径 1 · 云端直连</option>
                <option value="builtin_gateway">路径 2 · :8787 网关</option>
                <option value="litellm_gateway">路径 3 · LiteLLM 代理</option>
                <option value="newapi_gateway">路径 4 · NewAPI 渠道</option>
              </select>
              <label className="inline-flex items-center gap-1.5 rounded-full border border-purple-500/25 bg-purple-50/50 px-3 py-1 text-[11px] font-medium text-purple-900 cursor-pointer">
                <input
                  type="checkbox"
                  checked={onlyLongContext}
                  onChange={(e) => {
                    setOnlyLongContext(e.target.checked);
                    setPage(1);
                  }}
                />
                ⚡ 仅看长程请求 (&gt;阈值)
              </label>
            </div>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-[12px]">
              <thead>
                <tr className="border-b border-black/[0.06] bg-[#F5F5F7]/75 text-[11px] text-[#86868B]">
                  <th className="px-4 py-2.5">本地时间</th>
                  <th className="px-3 py-2.5">通道 & 调用主体</th>
                  <th className="px-3 py-2.5">资源 / 模型 / 计费档位</th>
                  <th className="px-3 py-2.5 text-right">Input (未命中)</th>
                  <th className="px-3 py-2.5 text-right">Cache Read</th>
                  <th className="px-3 py-2.5 text-right">Cache Write</th>
                  <th className="px-3 py-2.5 text-right">Output 输出</th>
                  <th className="px-4 py-2.5 text-right">实付金额</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-black/[0.05]">
                {pagedStream.length === 0 ? (
                  <tr>
                    <td colSpan={8} className="px-4 py-10 text-center text-[#86868B]">
                      {onlyLongContext ? "当前筛选范围内没有触发长程翻倍阈值的请求（全部在标准短程单价档内）。" : "当前筛选范围内暂无调用记录。"}
                    </td>
                  </tr>
                ) : (
                  pagedStream.map((item) => (
                    <tr
                      key={item.id}
                      onClick={() => setSelectedRow(item)}
                      className="cursor-pointer hover:bg-[#F5F5F7]/70 transition"
                    >
                      <td className="px-4 py-2.5 font-mono-tabular text-[11px] text-[#515154]">
                        {formatBucketClock(item.timestamp, item.timestamp.slice(11, 19), true, true)}
                      </td>
                      <td className="px-3 py-2.5">
                        <div className="flex items-center gap-1.5">
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                              item.channel === "azure_monitor_direct"
                                ? "bg-emerald-500/12 text-emerald-800"
                                : item.channel === "builtin_gateway"
                                ? "bg-[#0071E3]/12 text-[#0071E3]"
                                : item.channel === "newapi_gateway"
                                ? "bg-violet-500/15 text-violet-900"
                                : "bg-amber-500/15 text-amber-900"
                            }`}
                          >
                            {item.channel === "azure_monitor_direct"
                              ? "直连旁路"
                              : item.channel === "builtin_gateway"
                              ? "内置网关"
                              : item.channel === "litellm_gateway"
                              ? "LiteLLM"
                              : item.channel === "newapi_gateway"
                              ? "NewAPI"
                              : "远端网关"}
                          </span>
                          <span className="font-medium text-[#1D1D1F]">{item.actor_label}</span>
                          {item.is_simulated && (
                            <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[9.5px] text-amber-900">演练</span>
                          )}
                        </div>
                        <div className="text-[10.5px] text-[#86868B] font-mono-tabular">
                          {item.geo_location} · {item.client_ip}
                        </div>
                      </td>
                      <td className="px-3 py-2.5 font-mono-tabular">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-semibold text-[#1D1D1F]">{item.deployment_name}</span>
                          {item.is_long_context ? (
                            <span className="rounded bg-purple-500/15 px-1.5 py-0.5 font-sans text-[10px] font-medium text-purple-900">
                              ⚡ {item.pricing_tier_label || "长程高阶档"}
                            </span>
                          ) : item.pricing_tier_label ? (
                            <span className="rounded bg-[#F5F5F7] px-1.5 py-0.5 font-sans text-[10px] text-[#515154]">
                              {item.pricing_tier_label}
                            </span>
                          ) : null}
                        </div>
                        <div className="text-[10px] text-[#86868B]">
                          {item.resource_name} ({item.region}) {item.calls > 1 ? `· ${item.calls} calls` : ""}
                        </div>
                      </td>
                      <td className="px-3 py-2.5 text-right font-mono-tabular">{formatNumber(item.uncached_input_tokens)}</td>
                      <td className="px-3 py-2.5 text-right font-mono-tabular text-indigo-600 font-medium">{formatNumber(item.cache_read_tokens)}</td>
                      <td className="px-3 py-2.5 text-right font-mono-tabular text-amber-700">{formatNumber(item.cache_write_tokens)}</td>
                      <td className="px-3 py-2.5 text-right font-mono-tabular text-[#0071E3]">{formatNumber(item.output_tokens)}</td>
                      <td className="px-4 py-2.5 text-right font-mono-tabular">
                        <div className="font-semibold text-[#1D1D1F]">{formatUsd(item.cost_usd)}</div>
                        {item.cache_savings_usd > 0 && (
                          <div className="text-[10px] text-emerald-700">省 {formatUsd(item.cache_savings_usd)}</div>
                        )}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
          {totalPages > 1 && (
            <div className="flex items-center justify-between border-t border-black/[0.06] px-4 py-2.5 text-[11px] text-[#515154]">
              <span>共 {filteredStream.length} 条记录 · 第 {page}/{totalPages} 页</span>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={page <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  className="rounded-lg border border-black/10 px-2.5 py-1 disabled:opacity-40"
                >
                  上一页
                </button>
                <button
                  type="button"
                  disabled={page >= totalPages}
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  className="rounded-lg border border-black/10 px-2.5 py-1 disabled:opacity-40"
                >
                  下一页
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Dedicated Zero-Config GitHub Copilot (EMEU / Mega-Credit / Local 4D AIU / Customer Shadow ACR) Workspace */}
      {dim === "copilot" && (() => {
        const pq = gh.personal_seat_quota;
        const localU = gh.local_client_usage;
        const shadow = gh.commercial_shadow_eval;
        const discAccts = gh.discovered_accounts || [];

        return (
          <div className="space-y-4">
            {/* Compact Header Bar: Multi-Account Pills + Refresh + Optional Org Billing Drawer Button */}
            <div className="apple-card px-5 py-3.5 flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                <GitBranch className="h-4 w-4 text-indigo-600" />
                <span className="text-[15px] font-semibold text-[#1D1D1F]">
                  GitHub Copilot 席位额度与 ACR 对账台
                </span>
                <HelpTip
                  term="零配置自动探测 vs 组织级 ACR 并账"
                  what={gh.boundary_explanation}
                  basis="自动扫描本机 gh 钥匙串中的全部账号（优先识别企业 EMEU 账号），实时读取云端 AI Credit 水位与本机 ~/.copilot 分模型四维消耗，无需手动申请组织管理员 PAT。"
                />

                {discAccts.length > 0 && (
                  <div className="inline-flex flex-wrap items-center gap-1 rounded-full bg-[#F5F5F7] p-0.5 text-[11px]">
                    {discAccts.map((ac) => (
                      <button
                        key={ac.login}
                        type="button"
                        onClick={() => void switchGhAccount(ac.login)}
                        className={`rounded-full px-2.5 py-1 font-mono-tabular transition ${
                          ac.selected
                            ? "bg-[#1D1D1F] text-white font-semibold shadow-2xs"
                            : "text-[#515154] hover:text-[#1D1D1F]"
                        }`}
                      >
                        {ac.login} · {ac.copilot_plan === "enterprise" ? "Enterprise" : ac.copilot_plan === "business" ? "Business" : "Free"}
                      </button>
                    ))}
                  </div>
                )}
              </div>

              <div className="flex items-center gap-2">
                <ActionButton
                  size="sm"
                  variant="secondary"
                  icon={<RefreshCw className="h-3 w-3" />}
                  label="刷新实时额度"
                  busyLabel="同步中..."
                  doneLabel="已刷新"
                  onClick={refreshCopilotLive}
                />
                <button
                  type="button"
                  onClick={() => setShowOrgBillingDrawer((v) => !v)}
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[11.5px] font-medium transition ${
                    showOrgBillingDrawer || gh.enabled
                      ? "border-indigo-500/35 bg-indigo-50/70 text-indigo-900"
                      : "border-black/12 bg-white text-[#515154] hover:text-[#1D1D1F]"
                  }`}
                >
                  <Settings2 className="h-3.5 w-3.5" />
                  {showOrgBillingDrawer ? "收起组织级设置" : "组织级席位与 ACR 设置"}
                </button>
              </div>
            </div>

            {/* Collapsible Org-Admin Billing & ACR Drawer (Hidden by default so zero-config view stays clean!) */}
            {showOrgBillingDrawer && (
              <div className="apple-card p-5 border border-indigo-500/20 space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-[13.5px] font-semibold text-[#1D1D1F]">
                    企业组织级席位清盘与 Azure ACR 并账配置（选填 · 供企业 IT / 账单管理员使用）
                  </div>
                  <label className="inline-flex items-center gap-1.5 text-[12px] font-medium cursor-pointer">
                    <input type="checkbox" checked={ghEnabled} onChange={(e) => setGhEnabled(e.target.checked)} />
                    将组织席位与超额计入企业总账
                  </label>
                </div>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-4 text-[12px]">
                  <div>
                    <label className="block text-[11px] text-[#86868B] mb-1">管理层级</label>
                    <select
                      value={ghScopeType}
                      onChange={(e) => setGhScopeType(e.target.value as "org" | "enterprise")}
                      className="w-full rounded-xl border border-black/10 bg-[#F5F5F7] px-3 py-2"
                    >
                      <option value="org">GitHub Organization</option>
                      <option value="enterprise">GitHub Enterprise (EMEU)</option>
                    </select>
                  </div>
                  <div>
                    <label className="block text-[11px] text-[#86868B] mb-1">席位套餐规格</label>
                    <select
                      value={ghPlan}
                      onChange={(e) => setGhPlan(e.target.value as "business" | "enterprise")}
                      className="w-full rounded-xl border border-black/10 bg-[#F5F5F7] px-3 py-2"
                    >
                      <option value="enterprise">Enterprise ($39 · 1000 PRU)</option>
                      <option value="business">Business ($19 · 300 PRU)</option>
                    </select>
                  </div>
                  <div>
                    <label className="block text-[11px] text-[#86868B] mb-1">Org / Enterprise 标识</label>
                    <input
                      value={ghOrg}
                      onChange={(e) => setGhOrg(e.target.value)}
                      placeholder="如 contoso-emu"
                      className="w-full rounded-xl border border-black/10 bg-[#F5F5F7] px-3 py-2 font-mono-tabular"
                    />
                  </div>
                  <div>
                    <label className="block text-[11px] text-[#86868B] mb-1">采购席位数基线</label>
                    <input
                      type="number"
                      min={0}
                      value={ghSeatsOverride}
                      onChange={(e) => setGhSeatsOverride(Number(e.target.value))}
                      className="w-full rounded-xl border border-black/10 bg-[#F5F5F7] px-3 py-2 font-mono-tabular"
                    />
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-3 text-[12px] items-end">
                  <div>
                    <label className="block text-[11px] text-[#86868B] mb-1">鉴权方式</label>
                    <div className="grid grid-cols-2 gap-1 rounded-xl bg-[#F5F5F7] p-1 text-[11px]">
                      <button
                        type="button"
                        onClick={() => setGhAuthMode("gh_cli")}
                        className={`rounded-lg py-1.5 font-medium ${ghAuthMode === "gh_cli" ? "bg-white shadow-2xs text-[#1D1D1F]" : "text-[#515154]"}`}
                      >
                        本机 gh 登录态
                      </button>
                      <button
                        type="button"
                        onClick={() => setGhAuthMode("pat_token")}
                        className={`rounded-lg py-1.5 font-medium ${ghAuthMode === "pat_token" ? "bg-white shadow-2xs text-[#1D1D1F]" : "text-[#515154]"}`}
                      >
                        Org Billing PAT
                      </button>
                    </div>
                  </div>

                  <div>
                    {ghAuthMode === "pat_token" ? (
                      <>
                        <label className="block text-[11px] text-[#86868B] mb-1">只读 Billing PAT</label>
                        <MaskedSecretInput
                          value={ghToken}
                          onChange={setGhToken}
                          placeholder="github_pat_... (manage_billing:copilot)"
                          ariaLabel="GitHub Copilot Billing PAT"
                          className="rounded-xl border border-black/10 bg-[#F5F5F7] px-3 py-2 text-[12px]"
                        />
                      </>
                    ) : availableSubscriptions.length > 0 ? (
                      <>
                        <label className="block text-[11px] text-[#86868B] mb-1">关联扣费 Azure ACR 订阅</label>
                        <select
                          value={ghAcrSubId}
                          onChange={(e) => setGhAcrSubId(e.target.value)}
                          className="w-full rounded-xl border border-black/10 bg-[#F5F5F7] px-3 py-2 text-[11.5px]"
                        >
                          <option value="">不关联 Cost Management</option>
                          {availableSubscriptions.map((s) => (
                            <option key={s.subscription_id} value={s.subscription_id}>
                              {s.subscription_name}
                            </option>
                          ))}
                        </select>
                      </>
                    ) : null}
                  </div>

                  <ActionButton
                    size="full"
                    label="保存组织级 ACR 设置"
                    busyLabel="同步中..."
                    doneLabel="已保存"
                    onClick={saveGitHubCopilotConfig}
                  />
                </div>
              </div>
            )}

            {/* HERO ROW: Left = Real-Time Seat & Mega-Credit Gauge | Right = External Commercial Customer Shadow Evaluator */}
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
              <div className="apple-card p-5 lg:col-span-6 flex flex-col justify-between space-y-4">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-1.5 text-[14px] font-semibold text-[#1D1D1F]">
                      <Sparkles className="h-4 w-4 text-indigo-600" />
                      <span>当前账号实时 AI Credit 水位</span>
                    </div>
                    <div className="mt-0.5 text-[11.5px] text-[#86868B] font-mono-tabular">
                      {pq
                        ? `${pq.login} · ${pq.copilot_plan.toUpperCase()}${pq.organizations.length > 0 ? ` (${pq.organizations.join(", ")})` : ""}`
                        : gh.api_status_note || "未检测到活跃 Copilot 席位"}
                    </div>
                  </div>
                  {pq?.is_internal_mega_pool && (
                    <span className="shrink-0 whitespace-nowrap rounded-full bg-indigo-500/12 px-2.5 py-0.5 text-[10.5px] font-semibold text-indigo-800">
                      内部超大额度池 (1M)
                    </span>
                  )}
                </div>

                {pq && pq.entitlement > 0 ? (
                  <div className="space-y-3">
                    <div className="flex items-baseline justify-between font-mono-tabular">
                      <div>
                        <span className="text-3xl font-semibold text-[#1D1D1F]">{pq.credits_used.toLocaleString()}</span>
                        <span className="ml-1.5 text-[13px] text-[#86868B]">/ {pq.entitlement.toLocaleString()} Credits</span>
                      </div>
                      <span className="text-[13px] font-semibold text-indigo-600">已用 {pq.used_pct}%</span>
                    </div>

                    <div className="h-2.5 w-full overflow-hidden rounded-full bg-[#F5F5F7]">
                      <div
                        style={{ width: `${Math.max(2, Math.min(100, pq.used_pct))}%` }}
                        className={`h-full rounded-full transition-all ${
                          pq.used_pct >= 85 ? "bg-red-500" : pq.used_pct >= 65 ? "bg-amber-500" : "bg-indigo-600"
                        }`}
                      />
                    </div>

                    <div className="grid grid-cols-3 gap-2.5 pt-1 text-[11.5px] font-mono-tabular">
                      <div className="rounded-xl bg-[#F5F5F7]/80 px-3 py-2">
                        <div className="font-sans text-[10.5px] text-[#86868B]">当前剩余额度</div>
                        <div className="mt-0.5 font-semibold text-[#1D1D1F]">{pq.remaining.toLocaleString()}</div>
                      </div>
                      <div className="rounded-xl bg-[#F5F5F7]/80 px-3 py-2">
                        <div className="font-sans text-[10.5px] text-[#86868B]">实际超额转 ACR</div>
                        <div className="mt-0.5 font-semibold text-emerald-700">
                          {pq.overage_count} ({formatUsd(pq.overage_count * 0.04)})
                        </div>
                      </div>
                      <div className="rounded-xl bg-[#F5F5F7]/80 px-3 py-2">
                        <div className="font-sans text-[10.5px] text-[#86868B]">下次重置日期</div>
                        <div className="mt-0.5 font-semibold text-[#1D1D1F]">{pq.quota_reset_date || "每月 1 日"}</div>
                      </div>
                    </div>
                  </div>
                ) : (
                  <div className="rounded-2xl bg-[#F5F5F7]/70 p-5 text-[12px] text-[#515154]">
                    当前账号未分配企业 Copilot Premium 额度。可点击顶栏切换你的企业 EMEU 账号，或切至 Demo 沙箱体验。
                  </div>
                )}
              </div>

              {/* Right Hero Card: Commercial Customer Shadow FinOps Evaluator */}
              <div className="apple-card p-5 lg:col-span-6 flex flex-col justify-between space-y-3.5">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-[14px] font-semibold text-[#1D1D1F]">
                    <Calculator className="h-4 w-4 text-[#0071E3]" />
                    <span>外部商业客户同等用量折算评估</span>
                    <HelpTip
                      term="为什么需要外部商业客户影子折算？"
                      what="微软内部等超大额度池（如 1,000,000 Token-Based Credits）日常不会触发超额账单；但外部商业客户购买的是 Enterprise ($39 · 含 1,000 PRU) 或 Business ($19 · 含 300 PRU)，超出部分按 $0.04/PRU 计入 Azure ACR。"
                      basis="根据本机实测请求乘数 (request_multiplier) 与四维缓存 Token，自动对标三种客户采购方式。"
                    />
                  </div>
                  {shadow && (
                    <span className="font-mono-tabular text-[11px] text-[#86868B]">
                      等效 {shadow.observed_classic_pru.toLocaleString()} 标准 PRU
                    </span>
                  )}
                </div>

                {shadow ? (
                  <>
                    <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3 text-[12px] font-mono-tabular">
                      <div className="rounded-xl border border-black/[0.06] bg-[#F5F5F7]/65 p-3">
                        <div className="font-sans text-[10.5px] text-[#86868B]">外部 Enterprise 单席位</div>
                        <div className="mt-1 text-[17px] font-semibold text-[#1D1D1F]">
                          {formatUsd(shadow.external_enterprise_1seat_usd)}
                        </div>
                        <div className="mt-0.5 font-sans text-[10px] text-[#515154]">
                          $39 基线 + 超额 {formatUsd(shadow.external_enterprise_overage_usd)}
                        </div>
                      </div>

                      <div className="rounded-xl border border-black/[0.06] bg-[#F5F5F7]/65 p-3">
                        <div className="font-sans text-[10.5px] text-[#86868B]">外部 Business 单席位</div>
                        <div className="mt-1 text-[17px] font-semibold text-[#1D1D1F]">
                          {formatUsd(shadow.external_business_1seat_usd)}
                        </div>
                        <div className="mt-0.5 font-sans text-[10px] text-[#515154]">$19 基线 (含 300 PRU)</div>
                      </div>

                      <div className="rounded-xl border border-[#0071E3]/20 bg-[#0071E3]/[0.04] p-3">
                        <div className="font-sans text-[10.5px] text-[#0071E3] font-medium">同负载走自家 Foundry</div>
                        <div className="mt-1 text-[17px] font-semibold text-[#0071E3]">
                          {formatUsd(shadow.self_hosted_foundry_cached_usd)}
                        </div>
                        <div className="mt-0.5 font-sans text-[10px] text-[#515154]">含四维缓存与长程阶梯价</div>
                      </div>
                    </div>

                    <div className="rounded-xl bg-[#F5F5F7]/80 px-3.5 py-2 text-[11px] text-[#515154]">
                      <strong className="text-[#1D1D1F]">选型建议：</strong>
                      {shadow.verdict}
                    </div>
                  </>
                ) : null}
              </div>
            </div>

            {/* Bottom Focused Table: Local Copilot Per-Model 4D & AIU Breakdown vs Optional Org Seats */}
            <div className="apple-card overflow-hidden">
              <div className="border-b border-black/[0.05] px-5 py-3 flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <h3 className="text-[14px] font-semibold text-[#1D1D1F]">
                    {copilotTableTab === "local_models"
                      ? `本机 Copilot 客户端分模型 4D Token & AI Credit 明细 ${localU?.cycle_label ? `· ${localU.cycle_label}` : ""}`
                      : `企业组织席位活跃度与超额监控 (${gh.seats.length} 席)`}
                  </h3>
                  <HelpTip
                    term="本机只读遥测隐私边界"
                    what="仅以只读模式聚合 ~/.copilot/session-store.db 中的模型名、推理档位、四维 Token 计数与 AIU 倍率，100% 不读取任何对话文本或代码内容。"
                  />
                </div>

                {gh.seats.length > 0 && (
                  <div className="inline-flex rounded-xl bg-[#F5F5F7] p-0.5 text-[11.5px]">
                    <button
                      type="button"
                      onClick={() => setCopilotTableTab("local_models")}
                      className={`rounded-lg px-3 py-1 font-medium ${
                        copilotTableTab === "local_models" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
                      }`}
                    >
                      本机分模型 4D 消耗
                    </button>
                    <button
                      type="button"
                      onClick={() => setCopilotTableTab("org_seats")}
                      className={`rounded-lg px-3 py-1 font-medium ${
                        copilotTableTab === "org_seats" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
                      }`}
                    >
                      组织席位列表 ({gh.seats.length})
                    </button>
                  </div>
                )}
              </div>

              {copilotTableTab === "local_models" ? (
                localU?.available && localU.by_model.length > 0 ? (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-[12px]">
                      <thead>
                        <tr className="border-b border-black/[0.06] bg-[#F5F5F7]/75 text-[11px] text-[#86868B]">
                          <th className="px-4 py-2.5">Copilot 模型 & 推理强度</th>
                          <th className="px-3 py-2.5 text-right">调用轮数</th>
                          <th className="px-3 py-2.5 text-right">Input (未命中)</th>
                          <th className="px-3 py-2.5 text-right">Cache Read (命中率)</th>
                          <th className="px-3 py-2.5 text-right">Cache Write</th>
                          <th className="px-3 py-2.5 text-right">Output 输出</th>
                          <th className="px-4 py-2.5 text-right">消耗 AI Credits / 等效 Foundry</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-black/[0.05] font-mono-tabular">
                        {localU.by_model.map((row) => (
                          <tr key={`${row.model}-${row.reasoning_effort}`} className="hover:bg-[#F5F5F7]/60">
                            <td className="px-4 py-2.5 font-sans">
                              <span className="font-semibold text-[#1D1D1F]">{row.model}</span>
                              <span className="ml-1.5 rounded bg-[#F5F5F7] px-1.5 py-0.5 font-mono-tabular text-[10px] text-[#515154]">
                                {row.reasoning_effort}
                              </span>
                            </td>
                            <td className="px-3 py-2.5 text-right font-semibold">{row.calls.toLocaleString()}</td>
                            <td className="px-3 py-2.5 text-right">{formatNumber(row.uncached_input_tokens)}</td>
                            <td className="px-3 py-2.5 text-right text-indigo-600">
                              {formatNumber(row.cache_read_tokens)}{" "}
                              <span className="text-[10px] text-[#86868B]">({row.cache_hit_pct}%)</span>
                            </td>
                            <td className="px-3 py-2.5 text-right text-amber-700">{formatNumber(row.cache_write_tokens)}</td>
                            <td className="px-3 py-2.5 text-right text-[#0071E3]">{formatNumber(row.output_tokens)}</td>
                            <td className="px-4 py-2.5 text-right">
                              <div className="font-semibold text-[#1D1D1F]">{row.ai_credits.toLocaleString()} Credits</div>
                              <div className="text-[10px] text-[#86868B]">
                                {row.classic_pru} PRU · 直连约 {formatUsd(row.equivalent_foundry_usd)}
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <div className="p-8 text-center text-[12px] text-[#86868B]">
                    尚未检测到本机 `~/.copilot/session-store.db` 模型调用统计（当你在本机使用 Copilot CLI 或 Copilot App 对话后将自动聚合展示）。
                  </div>
                )
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-[12px]">
                    <thead>
                      <tr className="bg-[#F5F5F7] text-[11px] text-[#86868B]">
                        <th className="px-4 py-2.5">EMEU 账号 & 编辑器</th>
                        <th className="px-3 py-2.5">套餐</th>
                        <th className="px-3 py-2.5 text-right">内置 Credit 消耗</th>
                        <th className="px-3 py-2.5 text-right">溢出 ACR 费用</th>
                        <th className="px-4 py-2.5 text-right">状态</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-black/[0.05]">
                      {gh.seats.map((st) => (
                        <tr key={st.login}>
                          <td className="px-4 py-2.5">
                            <div className="font-semibold text-[#1D1D1F]">{st.login}</div>
                            <div className="text-[10.5px] text-[#86868B]">{st.editor}</div>
                          </td>
                          <td className="px-3 py-2.5 font-mono-tabular uppercase text-[11px]">{st.plan}</td>
                          <td className="px-3 py-2.5 text-right font-mono-tabular">
                            {st.used_pru} / {st.included_pru}
                          </td>
                          <td className="px-3 py-2.5 text-right font-mono-tabular font-semibold">
                            {formatUsd(st.overage_acr_usd)}
                          </td>
                          <td className="px-4 py-2.5 text-right">
                            <span
                              className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                                st.idle_days >= 30
                                  ? "bg-amber-500/15 text-amber-900"
                                  : st.overage_pru > 0
                                  ? "bg-indigo-500/15 text-indigo-800"
                                  : "bg-emerald-500/12 text-emerald-800"
                              }`}
                            >
                              {st.idle_days >= 30 ? `闲置 ${st.idle_days}d 建议回收` : st.overage_pru > 0 ? "Credit 已超额转 ACR" : "正常额度内"}
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>
        );
      })()}

      {/* Slide-Over 4D Formula Inspector Drawer */}
      {selectedRow && (
        <div className="fixed inset-0 z-50 flex justify-end bg-black/25 backdrop-blur-xs" onClick={() => setSelectedRow(null)}>
          <div className="h-full w-full max-w-md bg-white p-6 shadow-2xl overflow-y-auto space-y-4" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-start justify-between border-b border-black/[0.06] pb-3">
              <div>
                <div className="text-[11px] font-mono-tabular text-[#86868B]">{selectedRow.id}</div>
                <h3 className="text-[16px] font-semibold text-[#1D1D1F]">四维 Token 计费算式核验单</h3>
              </div>
              <button type="button" onClick={() => setSelectedRow(null)} className="rounded-full p-1 hover:bg-[#F5F5F7]">
                <X className="h-4 w-4 text-[#86868B]" />
              </button>
            </div>

            <div className="rounded-2xl bg-[#F5F5F7] p-3.5 text-[12px] space-y-2.5">
              <div className="text-[11px] font-semibold uppercase tracking-wide text-[#86868B]">
                全链路四跳追踪显化 (End-to-End Hop Trace)
              </div>
              <div className="space-y-1.5 text-[11.5px]">
                <div className="flex items-center justify-between rounded-xl bg-white px-3 py-2 border border-black/[0.05]">
                  <span className="text-[#86868B]">① 调用身份</span>
                  <span className="font-mono-tabular font-semibold text-[#1D1D1F] text-right">
                    {selectedRow.hop_trace?.caller || `${selectedRow.actor_label} (${selectedRow.client_ip})`}
                  </span>
                </div>
                <div className="flex items-center justify-between rounded-xl bg-white px-3 py-2 border border-black/[0.05]">
                  <span className="text-[#86868B]">② 所持凭证掩码</span>
                  <span className="font-mono-tabular text-[#515154]">
                    {selectedRow.hop_trace?.key_masked || "受控凭证"}
                  </span>
                </div>
                <div className="flex items-center justify-between rounded-xl bg-white px-3 py-2 border border-black/[0.05]">
                  <span className="text-[#86868B]">③ 接入网关与授信</span>
                  <span className="font-medium text-[#0071E3] text-right">
                    {selectedRow.hop_trace?.entry_gateway || selectedRow.channel} → {selectedRow.hop_trace?.fg_plane || selectedRow.auth_mode}
                  </span>
                </div>
                <div className="flex items-center justify-between rounded-xl bg-emerald-50/70 px-3 py-2 border border-emerald-500/20">
                  <span className="text-emerald-900 font-medium">④ 云端落点</span>
                  <span className="font-mono-tabular font-semibold text-emerald-900 text-right">
                    {selectedRow.hop_trace?.foundry_target || `${selectedRow.resource_name} (${selectedRow.region}) · ${selectedRow.deployment_name}`}
                  </span>
                </div>
              </div>
              {selectedRow.latency_ms > 0 && (
                <div className="pt-0.5 text-[11px] font-mono-tabular text-[#515154] flex justify-between">
                  <span>首字 TTFT: {selectedRow.ttft_ms}ms</span>
                  <span>总耗时: {selectedRow.latency_ms}ms · HTTP {selectedRow.status_code}</span>
                </div>
              )}
            </div>

            <div className="rounded-2xl border border-black/[0.08] p-4 space-y-2 text-[12px] font-mono-tabular">
              <div className="flex justify-between">
                <span>Input ({selectedRow.uncached_input_tokens.toLocaleString()} × ${selectedRow.input_rate_per_1m}/M)</span>
                <span>${((selectedRow.uncached_input_tokens * selectedRow.input_rate_per_1m) / 1e6).toFixed(6)}</span>
              </div>
              <div className="flex justify-between text-indigo-600">
                <span>Cache Read ({selectedRow.cache_read_tokens.toLocaleString()} × ${selectedRow.cache_read_rate_per_1m}/M)</span>
                <span>${((selectedRow.cache_read_tokens * selectedRow.cache_read_rate_per_1m) / 1e6).toFixed(6)}</span>
              </div>
              <div className="flex justify-between text-amber-700">
                <span>Cache Write ({selectedRow.cache_write_tokens.toLocaleString()} × ${selectedRow.cache_write_rate_per_1m}/M)</span>
                <span>${((selectedRow.cache_write_tokens * selectedRow.cache_write_rate_per_1m) / 1e6).toFixed(6)}</span>
              </div>
              <div className="flex justify-between text-[#0071E3]">
                <span>Output ({selectedRow.output_tokens.toLocaleString()} × ${selectedRow.output_rate_per_1m}/M)</span>
                <span>${((selectedRow.output_tokens * selectedRow.output_rate_per_1m) / 1e6).toFixed(6)}</span>
              </div>
              <div className="border-t border-black/10 pt-2 flex justify-between font-semibold text-[13px] text-[#1D1D1F]">
                <span>本条实付 / 缓存净省</span>
                <span>{formatUsd(selectedRow.cost_usd)} (省 {formatUsd(selectedRow.cache_savings_usd)})</span>
              </div>
            </div>

            {principals.some((p) => p.email === selectedRow.actor_label && p.id !== "usr-admin-live") && (
              <ActionButton
                size="full"
                variant="danger"
                label={`冻结调用方 (${selectedRow.actor_label})`}
                busyLabel="冻结中..."
                doneLabel="已冻结"
                icon={<ShieldBan className="h-3.5 w-3.5" />}
                onClick={async () => {
                  const target = principals.find((p) => p.email === selectedRow.actor_label && p.id !== "usr-admin-live");
                  if (target) {
                    await apiFetch(`/api/v1/principals/${target.id}`, {
                      method: "PATCH",
                      body: JSON.stringify({ status: "frozen" }),
                    });
                    await loadAnalytics();
                    await onRefreshGlobal();
                    setSelectedRow(null);
                  }
                }}
              />
            )}
          </div>
        </div>
      )}
    </div>
  );
};
