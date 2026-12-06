import React, { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  Building2,
  Calculator,
  Clock,
  Copy,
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
  Terminal,
  Trash2,
  Wrench,
  X,
} from "lucide-react";
import { API_BASE, apiFetch, copyTextSafely, formatNumber, formatUsd, getConsoleSessionToken } from "../lib/api";
import type {
  GitHubCopilotAccountView,
  GitHubCopilotLocalUsage,
  GitHubCopilotQuotaSnapshot,
  GitHubCopilotShadowEval,
  Principal,
  TabId,
  UnifiedLedgerAnalytics,
  UnifiedStreamRow,
} from "../types/api";
import { ActionButton, HelpTip, MaskedSecretInput } from "./ActionPrimitives";
import { formatBucketClock } from "./AnalyticsCharts";

type LedgerDim = "stream" | "keys" | "models" | "time" | "org" | "copilot";

function buildClientShadowEval(
  pq: GitHubCopilotQuotaSnapshot | null | undefined,
  localU: GitHubCopilotLocalUsage | undefined
): GitHubCopilotShadowEval {
  const lt = localU?.totals || {};
  const planNorm = String(pq?.copilot_plan || "enterprise").toLowerCase();
  const creditsUsed = Number(pq?.credits_used || Math.round(Number(lt.ai_credits || 0)));
  const entitlement = Number(pq?.entitlement || 0);
  let observedPru = Number(lt.classic_pru || 0);
  if (observedPru <= 0 && creditsUsed > 0) {
    observedPru =
      pq?.token_based_billing && entitlement >= 10000
        ? Math.round((creditsUsed / 10) * 10) / 10
        : creditsUsed;
  }
  if (planNorm === "free" && creditsUsed <= 0 && observedPru <= 0) {
    return {
      observed_ai_credits: 0,
      observed_classic_pru: 0,
      internal_actual_overage_usd: 0,
      external_enterprise_1seat_usd: 0,
      external_enterprise_overage_usd: 0,
      external_business_1seat_usd: 0,
      self_hosted_foundry_cached_usd: 0,
      verdict: "当前个人 Free / Basic 账号未消耗高级请求 (PRU / AI Credit)，不纳入企业席位月费或微软云 ACR 结算。",
    };
  }
  const entOver = Math.max(0, observedPru - 1000);
  const entUsd = Math.round((39 + entOver * 0.04) * 100) / 100;
  const bizOver = Math.max(0, observedPru - 300);
  const bizUsd = Math.round((19 + bizOver * 0.04) * 100) / 100;
  const eqFoundry = Math.round(Number(lt.equivalent_foundry_usd || observedPru * 0.065) * 100) / 100;
  return {
    observed_ai_credits: creditsUsed,
    observed_classic_pru: Math.round(observedPru * 10) / 10,
    internal_actual_overage_usd: Math.round(Number(pq?.overage_count || 0) * 0.04 * 100) / 100,
    external_enterprise_1seat_usd: entUsd,
    external_enterprise_overage_usd: Math.round(entOver * 0.04 * 100) / 100,
    external_business_1seat_usd: bizUsd,
    self_hosted_foundry_cached_usd: eqFoundry,
    verdict:
      eqFoundry > 0 && entUsd < eqFoundry * 0.75
        ? "高频交互式 Agent 编程在商业版 Copilot Enterprise ($39+PRU) 下比纯 API 按量直连更省成本；批量无人值守任务建议接自家 Azure Foundry。"
        : "重度长上下文批处理可结合自家 Azure Foundry Prompt Cache (1折缓存读) 分流，避免单席位超额 PRU 持续冲高客户 ACR。",
  };
}

function aggregateCheckedAccountViews(
  accountViews: Record<string, GitHubCopilotAccountView>,
  checkedLogins: string[]
): GitHubCopilotAccountView {
  const views = checkedLogins.map((lg) => accountViews[lg]).filter(Boolean);
  if (views.length === 0) {
    const emptyQ: GitHubCopilotQuotaSnapshot = {
      login: "未勾选账号",
      copilot_plan: "free",
      organizations: [],
      seat_price_usd: 0,
      counts_toward_org_acr: false,
      governance_channel: "请勾选上方至少一个 GitHub 账号纳入统计",
      token_based_billing: false,
      quota_reset_date: "",
      entitlement: 0,
      credits_used: 0,
      remaining: 0,
      used_pct: 0,
      remaining_pct: 0,
      unlimited_chat: false,
      overage_count: 0,
      overage_permitted: false,
      is_internal_mega_pool: false,
    };
    const emptyU: GitHubCopilotLocalUsage = {
      available: false,
      cycle_label: "",
      attribution_note: "当前未勾选任何账号。",
      totals: {},
      by_model: [],
    };
    return {
      quota: emptyQ,
      local_client_usage: emptyU,
      commercial_shadow_eval: buildClientShadowEval(emptyQ, emptyU),
      paid_seat_count: 0,
      base_seat_commitment_usd: 0,
      overage_acr_usd: 0,
    };
  }

  const totEnt = views.reduce((s, v) => s + Number(v.quota?.entitlement || 0), 0);
  const totUsed = views.reduce((s, v) => s + Number(v.quota?.credits_used || 0), 0);
  const totRem = views.reduce((s, v) => s + Number(v.quota?.remaining || 0), 0);
  const totOver = views.reduce((s, v) => s + Number(v.quota?.overage_count || 0), 0);
  const orgs = Array.from(new Set(views.flatMap((v) => v.quota?.organizations || [])));
  const paidSeats = views.filter((v) => v.quota?.counts_toward_org_acr).length;
  const baseSeatUsd =
    Math.round(
      views
        .filter((v) => v.quota?.counts_toward_org_acr)
        .reduce((s, v) => s + Number(v.quota?.seat_price_usd || 0), 0) * 100
    ) / 100;
  const overageUsd = Math.round(totOver * 0.04 * 100) / 100;
  const rank: Record<string, number> = { enterprise: 4, business: 3, pro: 2, free: 1 };
  const topPlan = views
    .map((v) => String(v.quota?.copilot_plan || "free"))
    .sort((a, b) => (rank[b] || 0) - (rank[a] || 0))[0];
  const usedPct = totEnt > 0 ? Math.round((totUsed / totEnt) * 1000) / 10 : 0;

  const aggQuota: GitHubCopilotQuotaSnapshot = {
    login: views.length > 1 ? `全部已选 (${views.length})` : views[0].quota.login,
    copilot_plan: topPlan,
    organizations: orgs,
    seat_price_usd: baseSeatUsd,
    counts_toward_org_acr: paidSeats > 0,
    governance_channel: `已合并 ${views.length} 个勾选账号（含 ${paidSeats} 个企业/组织 ACR 席位）`,
    token_based_billing: views.some((v) => Boolean(v.quota?.token_based_billing)),
    quota_reset_date: views.find((v) => v.quota?.quota_reset_date)?.quota.quota_reset_date || "",
    entitlement: totEnt,
    credits_used: totUsed,
    remaining: totRem,
    used_pct: usedPct,
    remaining_pct: totEnt > 0 ? Math.round((100 - usedPct) * 10) / 10 : 0,
    unlimited_chat: views.some((v) => Boolean(v.quota?.unlimited_chat)),
    overage_count: totOver,
    overage_permitted: views.some((v) => Boolean(v.quota?.overage_permitted)),
    is_internal_mega_pool: totEnt >= 10000,
  };

  const mergedMap = new Map<
    string,
    GitHubCopilotLocalUsage["by_model"][number] & { _ttftW: number }
  >();
  let cycleLbl = "";
  for (const v of views) {
    const lu = v.local_client_usage;
    if (lu?.cycle_label && !cycleLbl) cycleLbl = lu.cycle_label;
    for (const m of lu?.by_model || []) {
      const k = `${m.model}::${m.reasoning_effort}`;
      const cur = mergedMap.get(k);
      if (!cur) {
        mergedMap.set(k, { ...m, _ttftW: m.avg_ttft_ms * m.calls });
      } else {
        cur.calls += m.calls;
        cur.uncached_input_tokens += m.uncached_input_tokens;
        cur.cache_read_tokens += m.cache_read_tokens;
        cur.cache_write_tokens += m.cache_write_tokens;
        cur.output_tokens += m.output_tokens;
        cur.ai_credits = Math.round((cur.ai_credits + m.ai_credits) * 100) / 100;
        cur.classic_pru = Math.round((cur.classic_pru + m.classic_pru) * 100) / 100;
        cur.equivalent_foundry_usd = Math.round((cur.equivalent_foundry_usd + m.equivalent_foundry_usd) * 100) / 100;
        cur._ttftW += m.avg_ttft_ms * m.calls;
        const pt = cur.uncached_input_tokens + cur.cache_read_tokens + cur.cache_write_tokens;
        cur.cache_hit_pct = pt > 0 ? Math.round((cur.cache_read_tokens / pt) * 1000) / 10 : 0;
      }
    }
  }
  const byModel = Array.from(mergedMap.values())
    .sort((a, b) => b.ai_credits - a.ai_credits || b.calls - a.calls)
    .slice(0, 15)
    .map(({ _ttftW, ...rest }) => ({
      ...rest,
      avg_ttft_ms: Math.round(_ttftW / Math.max(1, rest.calls)),
    }));
  const totIn = byModel.reduce((s, x) => s + x.uncached_input_tokens, 0);
  const totCr = byModel.reduce((s, x) => s + x.cache_read_tokens, 0);
  const totCw = byModel.reduce((s, x) => s + x.cache_write_tokens, 0);
  const totOut = byModel.reduce((s, x) => s + x.output_tokens, 0);
  const aggUsage: GitHubCopilotLocalUsage = {
    available: byModel.length > 0,
    cycle_label: cycleLbl,
    attribution_note: byModel.length > 0 ? "" : "已勾选账号在当前周期内暂无付费模型调用记录。",
    totals: {
      calls: byModel.reduce((s, x) => s + x.calls, 0),
      uncached_input_tokens: totIn,
      cache_read_tokens: totCr,
      cache_write_tokens: totCw,
      output_tokens: totOut,
      total_tokens: totIn + totCr + totCw + totOut,
      ai_credits: Math.round(byModel.reduce((s, x) => s + x.ai_credits, 0) * 100) / 100,
      classic_pru: Math.round(byModel.reduce((s, x) => s + x.classic_pru, 0) * 100) / 100,
      equivalent_foundry_usd: Math.round(byModel.reduce((s, x) => s + x.equivalent_foundry_usd, 0) * 100) / 100,
    },
    by_model: byModel,
  };

  return {
    quota: aggQuota,
    local_client_usage: aggUsage,
    commercial_shadow_eval: buildClientShadowEval(aggQuota, aggUsage),
    paid_seat_count: paidSeats,
    base_seat_commitment_usd: baseSeatUsd,
    overage_acr_usd: overageUsd,
  };
}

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
  const [showTierGuide, setShowTierGuide] = useState(false);
  const [copilotTableTab, setCopilotTableTab] = useState<"local_models" | "org_seats">("local_models");
  const [activeCopilotTab, setActiveCopilotTab] = useState<string>("");
  const [checkedLogins, setCheckedLogins] = useState<string[]>([]);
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
  const [copilotCmdOs, setCopilotCmdOs] = useState<"posix" | "windows">(() =>
    typeof navigator !== "undefined" && /win/i.test(navigator.userAgent) ? "windows" : "posix"
  );
  const [copilotHelperNotice, setCopilotHelperNotice] = useState<string | null>(null);
  const [pendingCopilotCopy, setPendingCopilotCopy] = useState<{ label: string; text: string } | null>(null);
  const [awaitingRemoteCopilotSync, setAwaitingRemoteCopilotSync] = useState(false);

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
    const ghRes = res.github_copilot;
    const cfg = ghRes?.config || {};
    setGhEnabled(Boolean(ghRes?.enabled));
    const detected = String(cfg.preferred_gh_user || ghRes?.detected_github_user || "");
    setGhPreferredUser(detected);
    setActiveCopilotTab((prev) => {
      if (prev === "__checked__") return "__checked__";
      const validLogins = (ghRes?.discovered_accounts || []).map((a) => a.login);
      if (prev && validLogins.includes(prev)) return prev;
      return detected || validLogins[0] || "__checked__";
    });
    if (Array.isArray(ghRes?.checked_logins)) {
      setCheckedLogins(ghRes.checked_logins);
    } else {
      const defChecked = (ghRes?.discovered_accounts || [])
        .filter((a) => a.checked ?? a.counts_toward_org_acr ?? a.selected)
        .map((a) => a.login);
      setCheckedLogins(defChecked);
    }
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
    if (!awaitingRemoteCopilotSync) return;
    let ticks = 0;
    const timer = window.setInterval(() => {
      ticks += 1;
      void apiFetch("/api/v1/github-copilot?refresh=true")
        .then(() => loadAnalytics())
        .catch(() => null);
      if (ticks >= 16) setAwaitingRemoteCopilotSync(false);
    }, 3500);
    return () => window.clearInterval(timer);
  }, [awaitingRemoteCopilotSync, loadAnalytics]);

  const copyCopilotCmdBlindly = async (rawCmd: string, okMsg: string, label: string) => {
    const ok = await copyTextSafely(rawCmd);
    if (ok) {
      setPendingCopilotCopy(null);
      setCopilotHelperNotice(okMsg);
    } else {
      setPendingCopilotCopy({ label, text: rawCmd });
      setCopilotHelperNotice("浏览器限制异步写入剪贴板，请点击右侧「确认写入剪贴板」。");
    }
  };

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

  const persistCopilotConfigSilently = (nextPreferred: string, nextChecked: string[]) => {
    void apiFetch("/api/v1/github-copilot", {
      method: "PUT",
      body: JSON.stringify({
        enabled: ghEnabled,
        preferred_gh_user: nextPreferred,
        selected_gh_accounts: nextChecked,
        gh_accounts_configured: true,
        org_or_enterprise: ghOrg.trim(),
        scope_type: ghScopeType,
        auth_mode: ghAuthMode,
        github_token: "",
        plan_tier: ghPlan,
        assigned_seats_override: Number(ghSeatsOverride) || 0,
        azure_acr_subscription_id: ghAcrSubId,
        monthly_overage_cap_usd: 500.0,
      }),
    }).catch(() => null);
  };

  const saveGitHubCopilotConfig = async () => {
    await apiFetch("/api/v1/github-copilot", {
      method: "PUT",
      body: JSON.stringify({
        enabled: ghEnabled,
        preferred_gh_user: ghPreferredUser,
        selected_gh_accounts: checkedLogins,
        gh_accounts_configured: true,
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

  // 0ms Apple Optimistic Switch: switches quota, shadow eval, and local 4D table instantaneously from pre-computed memory!
  const switchGhAccount = (loginOrAll: string) => {
    setActiveCopilotTab(loginOrAll);
    if (loginOrAll !== "__checked__") {
      setGhPreferredUser(loginOrAll);
      persistCopilotConfigSilently(loginOrAll, checkedLogins);
    }
  };

  const toggleGhAccountChecked = (login: string) => {
    setCheckedLogins((prev) => {
      const next = prev.includes(login) ? prev.filter((x) => x !== login) : [...prev, login];
      persistCopilotConfigSilently(ghPreferredUser, next);
      return next;
    });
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
      {/* 1. Dual-Track Enterprise AI Financial Summary (Rendered ONLY on Foundry 5D Ledger; Copilot & ACR has its own pure Seat+ACR header!) */}
      {viewScope !== "copilot" && (
        <>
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
                  ? `${gh.personal_seat_quota.login} · 独立席位与 ACR 专账`
                  : gh.enabled
                  ? `总 AI 账单 ${formatUsd(t.combined_enterprise_ai_usd)}`
                  : "进入 Copilot Credit 与 ACR 专账 →"}
              </div>
            </button>
          </div>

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
        </>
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
                [1, "1h"],
                [24, "24h"],
                [168, "7d"],
                [720, "30d"],
                [8760, "1y"],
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
                  <th className="px-3 py-2.5 text-right">
                    Cache Write
                    <HelpTip
                      term="为什么 GPT 系列 Cache Write 为 0？"
                      what="完全正常：OpenAI / Azure GPT 采用免费自动前缀缓存（无建库费，命中后直接省钱记入 Cache Read）；仅 Anthropic Claude 会产生显式 1.25x 缓存写入费 (CW)。"
                    />
                  </th>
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

      {/* Dedicated Zero-Config GitHub Copilot (Seat License + Over-Quota ACR + 0ms Multi-Account Switcher) Workspace */}
      {dim === "copilot" && (() => {
        const discAccts = gh.discovered_accounts || [];
        const accountViews = gh.account_views || {};
        const liveCheckedAgg =
          Object.keys(accountViews).length > 0
            ? aggregateCheckedAccountViews(accountViews, checkedLogins)
            : gh.checked_aggregate;
        const resolvedTab =
          activeCopilotTab === "__checked__"
            ? "__checked__"
            : activeCopilotTab && accountViews[activeCopilotTab]
            ? activeCopilotTab
            : gh.detected_github_user && accountViews[gh.detected_github_user]
            ? gh.detected_github_user
            : discAccts[0]?.login || "__checked__";

        const activeView =
          resolvedTab === "__checked__"
            ? liveCheckedAgg
            : accountViews[resolvedTab] || {
                quota: gh.personal_seat_quota || null,
                local_client_usage: gh.local_client_usage,
                commercial_shadow_eval: gh.commercial_shadow_eval,
              };

        const pq = activeView?.quota ?? gh.personal_seat_quota;
        const localU = activeView?.local_client_usage ?? gh.local_client_usage;
        const shadow = activeView?.commercial_shadow_eval ?? gh.commercial_shadow_eval;

        const checkedPaidSeats =
          gh.seats.length > 0
            ? gh.seats.length
            : Number(liveCheckedAgg?.paid_seat_count ?? gh.total_seats ?? 0);
        const baseSeatMonthlyUsd =
          gh.seats.length > 0
            ? gh.base_seat_commitment_usd
            : Number(liveCheckedAgg?.base_seat_commitment_usd ?? gh.base_seat_commitment_usd ?? 0);
        const overageAcrUsd =
          gh.overage_acr_usd > 0
            ? gh.overage_acr_usd
            : Number(liveCheckedAgg?.overage_acr_usd ?? 0);
        const totalCopilotAcrUsd = Math.round((baseSeatMonthlyUsd + overageAcrUsd) * 100) / 100;
        const aggQuota = liveCheckedAgg?.quota;

        const planLabel = (rawPlan: string) => {
          const p = (rawPlan || "").toLowerCase();
          if (p === "enterprise") return "Enterprise";
          if (p === "business") return "Business";
          if (p === "pro" || p === "individual") return "Pro";
          return "Free";
        };

        return (
          <div className="space-y-4">
            {/* Pure Copilot Seat + Over-Quota ACR 4-Card Summary (Strictly decoupled from Azure Foundry API spend!) */}
            <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
              <div className="apple-card p-4">
                <div className="text-[11px] font-medium text-[#86868B]">
                  已选组织席位月费基线
                  <HelpTip
                    term="Copilot 席位费 vs Foundry API 费用"
                    what="Copilot & ACR 专账仅核算 GitHub Copilot 席位月费 ($19 Business / $39 Enterprise) 与耗尽包内配额后的超额 PRU ($0.04/次)，不包含 Azure Foundry 模型 API 调用费用。"
                  />
                </div>
                <div className="mt-1 flex items-baseline justify-between font-mono-tabular">
                  <span className="text-2xl font-semibold text-[#1D1D1F]">{formatUsd(baseSeatMonthlyUsd)}</span>
                  <span className="text-[11px] font-medium text-indigo-700">{checkedPaidSeats} 付费席位/月</span>
                </div>
                <div className="mt-1 text-[11px] text-[#515154]">
                  已勾选 {checkedLogins.length} 个账号（个人 Free 席位记 $0）
                </div>
              </div>

              <div className="apple-card p-4">
                <div className="text-[11px] font-medium text-[#86868B]">已选账号包内额度水位</div>
                <div className="mt-1 flex items-baseline justify-between font-mono-tabular">
                  <span className="text-2xl font-semibold text-[#1D1D1F]">
                    {aggQuota && aggQuota.entitlement > 0 ? `${aggQuota.used_pct}%` : "0%"}
                  </span>
                  <span className="text-[11px] text-[#515154]">
                    {formatNumber(aggQuota?.credits_used || 0)} / {formatNumber(aggQuota?.entitlement || 0)}
                  </span>
                </div>
                <div className="mt-1 text-[11px] text-[#515154]">
                  包内配额未耗尽前，超额 ACR 为 $0.00
                </div>
              </div>

              <div className="apple-card p-4">
                <div className="text-[11px] font-medium text-[#86868B]">
                  超额溢出转 Azure ACR
                  <HelpTip
                    term="超额高级请求 ($0.04 / PRU)"
                    what="当组织席位当月超过包内额度（Business >300 PRU、Enterprise >1,000 PRU）且开启超额许可时，溢出部分按 $0.04/PRU 计入绑定的微软云订阅 ACR。"
                  />
                </div>
                <div className="mt-1 flex items-baseline justify-between font-mono-tabular">
                  <span className={`text-2xl font-semibold ${overageAcrUsd > 0 ? "text-amber-700" : "text-emerald-700"}`}>
                    {formatUsd(overageAcrUsd)}
                  </span>
                  <span className="text-[11px] text-[#515154]">{aggQuota?.overage_count || 0} 超额 PRU</span>
                </div>
                <div className="mt-1 text-[11px] text-[#515154]">单价 $0.04 / 超额 PRU</div>
              </div>

              <button
                type="button"
                onClick={() => setShowTierGuide((v) => !v)}
                className="apple-card p-4 text-left hover:border-indigo-500/40 transition"
              >
                <div className="flex items-center justify-between gap-2 text-[11px] font-medium text-[#86868B]">
                  <span>当月 Copilot 总 ACR 影响</span>
                  <span className="shrink-0 whitespace-nowrap rounded-full bg-indigo-50 px-2 py-0.5 text-[10px] font-semibold text-indigo-700">
                    {showTierGuide ? "收起规则 ▴" : "各版本纳管说明 ▾"}
                  </span>
                </div>
                <div className="mt-1 flex items-baseline justify-between font-mono-tabular">
                  <span className="text-2xl font-semibold text-[#1D1D1F]">{formatUsd(totalCopilotAcrUsd)}</span>
                  {gh.reclaimable_monthly_usd > 0 && (
                    <span className="text-[11px] text-amber-700">可回收 {formatUsd(gh.reclaimable_monthly_usd)}</span>
                  )}
                </div>
                <div className="mt-1 text-[11px] text-[#515154]">席位基线 + 超额 ACR · 点击查看 Free/Biz/Ent 规则</div>
              </button>
            </div>

            {/* Collapsible Tier Governance Matrix (Explains Basic/Free, Pro, Business, Enterprise & Org Inclusion) */}
            {showTierGuide && (
              <div className="apple-card p-4 border border-indigo-500/20 bg-indigo-50/25 space-y-2.5 text-[12px]">
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-[#1D1D1F]">
                    GitHub Copilot 各版本（Free / Basic / Business / Enterprise）如何被纳入企业治理与 ACR 对账
                  </span>
                  <button
                    type="button"
                    onClick={() => setShowTierGuide(false)}
                    className="rounded-full px-2 py-0.5 text-[11px] text-[#515154] hover:bg-black/5"
                  >
                    收起 ×
                  </button>
                </div>
                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
                  {(gh.tier_governance_guide || []).map((g) => (
                    <div key={g.tier} className="rounded-xl border border-black/[0.06] bg-white p-3 space-y-1">
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-[#1D1D1F]">{g.tier}</span>
                        <span className="font-mono-tabular text-[11px] font-semibold text-indigo-700">{g.seat_price}</span>
                      </div>
                      <div className="font-mono-tabular text-[11px] text-[#515154]">包内额度：{g.included_quota}</div>
                      <div className="text-[11px] text-[#86868B]">{g.acr_impact}</div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Compact Header Bar: Non-Truncating Checkbox Account Pills + 0ms Instant Switch + Refresh + Org Settings */}
            <div className="apple-card px-5 py-3.5 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex flex-wrap items-center gap-2">
                  <GitBranch className="h-4 w-4 text-indigo-600 shrink-0" />
                  <span className="text-[15px] font-semibold text-[#1D1D1F]">
                    GitHub Copilot 席位额度与 ACR 对账台
                  </span>
                  <HelpTip
                    term="0ms 秒切账号 vs 复选框并账"
                    what="点击任一账号名称可 0ms 即时切换下方三大面板（实时水位、商业折算、本机 4D 明细）；勾选左侧复选框决定哪些账号纳入「全部已选」与顶部企业 ACR 统计。"
                    basis={gh.boundary_explanation}
                  />
                </div>

                <div className="flex flex-wrap items-center gap-2 shrink-0">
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

              {discAccts.length > 0 && (
                <div className="flex flex-wrap items-center gap-2 pt-0.5">
                  {discAccts.length > 1 && (
                    <button
                      type="button"
                      onClick={() => switchGhAccount("__checked__")}
                      className={`shrink-0 whitespace-nowrap rounded-full border px-3 py-1 text-[11.5px] font-mono-tabular transition ${
                        resolvedTab === "__checked__"
                          ? "border-[#1D1D1F] bg-[#1D1D1F] text-white font-semibold shadow-2xs"
                          : "border-black/10 bg-[#F5F5F7] text-[#515154] hover:text-[#1D1D1F]"
                      }`}
                    >
                      Σ 全部已选 ({checkedLogins.length})
                    </button>
                  )}

                  {discAccts.map((ac) => {
                    const isChecked = checkedLogins.includes(ac.login);
                    const isViewing = resolvedTab === ac.login;
                    const pBadge = planLabel(ac.copilot_plan);
                    return (
                      <div
                        key={ac.login}
                        className={`inline-flex shrink-0 whitespace-nowrap items-center gap-1.5 rounded-full border pl-2.5 pr-3 py-1 text-[11.5px] font-mono-tabular transition ${
                          isViewing
                            ? "border-[#1D1D1F] bg-[#1D1D1F] text-white font-semibold shadow-2xs"
                            : "border-black/10 bg-[#F5F5F7]/85 text-[#1D1D1F] hover:border-black/25"
                        }`}
                      >
                        <input
                          type="checkbox"
                          checked={isChecked}
                          aria-label={`纳入 ${ac.login} 汇总`}
                          title="勾选后纳入顶部企业 ACR 与「全部已选」汇总"
                          onChange={() => toggleGhAccountChecked(ac.login)}
                          className="h-3.5 w-3.5 cursor-pointer accent-indigo-600"
                        />
                        <button
                          type="button"
                          onClick={() => switchGhAccount(ac.login)}
                          className="inline-flex items-center gap-1.5 whitespace-nowrap text-left"
                        >
                          <span>{ac.login}</span>
                          <span
                            className={`rounded-full px-1.5 py-0.2 text-[10px] font-sans font-semibold ${
                              isViewing
                                ? "bg-white/20 text-white"
                                : pBadge === "Enterprise" || pBadge === "Business"
                                ? "bg-indigo-500/12 text-indigo-800"
                                : "bg-black/[0.06] text-[#515154]"
                            }`}
                          >
                            {pBadge}
                          </span>
                        </button>
                      </div>
                    );
                  })}
                </div>
              )}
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

                {ghAuthMode === "pat_token" && (
                  <div className="rounded-2xl bg-[#F5F5F7] p-3.5 space-y-2 text-[11.5px]">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-medium text-[#1D1D1F]">
                        跨系统快速获取或同步当前开发机的 GitHub Copilot 凭证（自动识别 gh 登录态与 IDE 配置）
                      </span>
                      <div className="inline-flex rounded-xl bg-white p-0.5 text-[11px]">
                        <button
                          type="button"
                          onClick={() => setCopilotCmdOs("posix")}
                          className={`rounded-lg px-2.5 py-0.5 font-medium transition ${
                            copilotCmdOs === "posix" ? "bg-[#1D1D1F] text-white" : "text-[#515154]"
                          }`}
                        >
                          macOS / Linux
                        </button>
                        <button
                          type="button"
                          onClick={() => setCopilotCmdOs("windows")}
                          className={`rounded-lg px-2.5 py-0.5 font-medium transition ${
                            copilotCmdOs === "windows" ? "bg-[#1D1D1F] text-white" : "text-[#515154]"
                          }`}
                        >
                          Windows PS
                        </button>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <ActionButton
                        size="sm"
                        variant="blue"
                        icon={<Terminal className="h-3.5 w-3.5" />}
                        label="复制一键直连同步命令 (免手动粘贴)"
                        busyLabel="签发中..."
                        doneLabel="已盲复制"
                        onClick={async () => {
                          const ticketRes = await apiFetch<{
                            sync_command_macos_linux_once: string;
                            sync_command_windows_ps1_once: string;
                          }>("/api/v1/github-copilot/mint-sync-command", { method: "POST" });
                          const cmd =
                            copilotCmdOs === "windows"
                              ? ticketRes.sync_command_windows_ps1_once
                              : ticketRes.sync_command_macos_linux_once;
                          setAwaitingRemoteCopilotSync(true);
                          await copyCopilotCmdBlindly(
                            cmd,
                            `✓ 已复制 ${copilotCmdOs === "windows" ? "Windows PowerShell" : "macOS / Linux"} 一键直连同步命令（15m 单次有效）：在您的电脑终端执行后，将自动加密上报 Copilot Token 与当月脱敏 4D 模型明细并刷新本页！`,
                            "Copilot 一键直连同步命令"
                          );
                        }}
                      />

                      <button
                        type="button"
                        onClick={() => {
                          const helper = gh.pat_helper_commands;
                          const fallbackPosix = `gh auth token`;
                          const fallbackWin = `(gh auth token).Trim() | Set-Clipboard`;
                          const cmd =
                            copilotCmdOs === "windows"
                              ? helper?.windows_ps1_copy_pat_cmd || fallbackWin
                              : helper?.macos_linux_copy_pat_cmd || fallbackPosix;
                          void copyCopilotCmdBlindly(
                            cmd,
                            `✓ 已复制 ${copilotCmdOs === "windows" ? "Windows PowerShell" : "macOS / Linux"} 提取命令：在终端执行后会自动把当前 Copilot Token 写入剪贴板，回上方输入框粘贴保存即可。`,
                            "提取本机 Copilot Token 命令"
                          );
                        }}
                        className="inline-flex items-center gap-1.5 rounded-full border border-black/12 bg-white px-3 py-1 text-[11px] font-medium text-[#1D1D1F] hover:bg-black/[0.03]"
                      >
                        <Copy className="h-3 w-3 text-[#0071E3] shrink-0" />
                        <span>复制提取 Token 到剪贴板命令</span>
                      </button>
                    </div>

                    {copilotHelperNotice && (
                      <div className="rounded-xl bg-white px-3 py-1.5 text-[11px] text-emerald-900 flex flex-wrap items-center justify-between gap-2">
                        <span>{copilotHelperNotice}</span>
                        {pendingCopilotCopy && (
                          <button
                            type="button"
                            onClick={async () => {
                              await copyTextSafely(pendingCopilotCopy.text);
                              setPendingCopilotCopy(null);
                              setCopilotHelperNotice(`✓ 已写入剪贴板：${pendingCopilotCopy.label}`);
                            }}
                            className="rounded-full bg-[#1D1D1F] px-2.5 py-0.5 text-[10.5px] text-white"
                          >
                            确认写入剪贴板
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                )}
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
                    {pq?.governance_channel && (
                      <div className="mt-0.5 text-[11px] text-[#515154]">{pq.governance_channel}</div>
                    )}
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
                  <div className="rounded-2xl bg-[#F5F5F7]/70 p-4 text-[12px] text-[#515154] space-y-1">
                    <div className="font-semibold text-[#1D1D1F]">
                      {pq?.copilot_plan === "free"
                        ? `${pq.login} · 个人免费版 (Free / Basic · $0/月)`
                        : "当前视图未包含付费席位配额"}
                    </div>
                    <div>
                      {pq?.copilot_plan === "free"
                        ? "该个人账号无组织付费席位配额，所有对话与补全均不计入企业席位月费或绑定 Azure 订阅的 ACR 账单。"
                        : "请勾选或切换上方企业 EMEU 账号查看实时 AI Credit 水位。"}
                    </div>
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
                    {localU?.attribution_note ||
                      "尚未检测到当前选中账号在本机 `~/.copilot/session-store.db` 的付费模型调用统计。"}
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
