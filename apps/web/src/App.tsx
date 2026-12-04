import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  ChevronDown,
  ChevronRight,
  ListOrdered,
  Loader2,
  Lock,
  Monitor,
  Server,
  Shield,
  Smartphone,
  Tablet,
} from "lucide-react";
import { apiFetch, setConsoleSessionToken } from "./lib/api";
import { OmniVoiceCapsule } from "./components/OmniVoiceCapsule";
import { FoundryStudioView, PulseView } from "./components/PulseAndStudioView";
import { BenchmarkArenaView } from "./components/BenchmarkArenaView";
import { AccessAndKeysView, GatewaysBootstrapView } from "./components/GatewaysAndAccessView";
import { FleetAndGuardrailsView } from "./components/LedgerAndGuardrailsView";
import { LocalRadarAndVaultView, SettingsAndOnboardingView } from "./components/LocalAndSettingsView";
import { ArchitectureAndConsentView } from "./components/ArchitectureAndConsentView";
import { EcosystemHarnessesHubView, EmployeeSelfServicePortal } from "./components/EcosystemAndPersonalView";
import { CapabilityCompassStrip } from "./components/LiveTopologyDiagram";
import { SentinelDefenseView } from "./components/SentinelDefenseView";
import { UnifiedLedgerHubView } from "./components/UnifiedLedgerHubView";
import { MaskedSecretInput } from "./components/ActionPrimitives";
import { DeploymentStatusPill } from "./components/DeploymentStatusPill";
import type {
  AlertEventItem,
  AlertRetentionPolicy,
  AuthMigrationReceipt,
  CacheMeta,
  CloudAccount,
  DirectLedgerBucket,
  FoundryProject,
  FoundryResource,
  LedgerEntry,
  PathFilter,
  Principal,
  PulseSummary,
  QuotaCell,
  TabId,
  TimeWindowHours,
  WorkspaceMode,
} from "./types/api";

type CapabilityDomainId = "overview" | "connectivity" | "governance" | "finops";

const DOMAIN_TREE: Array<{
  id: CapabilityDomainId;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
  children: Array<{ id: TabId; label: string }>;
}> = [
  {
    id: "overview",
    label: "全景与拓扑",
    icon: Activity,
    children: [
      { id: "pulse", label: "实时态势与流向图" },
      { id: "local", label: "本机算力与配置体检" },
    ],
  },
  {
    id: "connectivity",
    label: "接入与网关",
    icon: Server,
    children: [
      { id: "settings", label: "云账号、订阅与语音" },
      { id: "gateways", label: "LiteLLM / NewAPI 代理" },
      { id: "harnesses", label: "全生态工具与一链入网" },
      { id: "codex", label: "Codex 终端参数" },
    ],
  },
  {
    id: "governance",
    label: "模型与安全护栏",
    icon: Shield,
    children: [
      { id: "studio", label: "模型目录与配额" },
      { id: "benchmark", label: "测速与月费沙盘" },
      { id: "access", label: "权限与密钥轮换" },
      { id: "guardrails", label: "防盗刷与告警归档" },
      { id: "sentinel", label: "AI 哨兵与蜜罐反制" },
    ],
  },
  {
    id: "finops",
    label: "全链路一本账",
    icon: ListOrdered,
    children: [
      { id: "ledger", label: "五维 4D 精算总账" },
      { id: "copilot_acr", label: "Copilot & ACR 专账" },
      { id: "architecture", label: "架构与计费授权" },
    ],
  },
];

export const App: React.FC = () => {
  const [activeTab, setActiveTab] = useState<TabId>("pulse");
  const [expandedDomains, setExpandedDomains] = useState<Record<CapabilityDomainId, boolean>>({
    overview: true,
    connectivity: true,
    governance: true,
    finops: true,
  });

  const [pathFilter, setPathFilter] = useState<PathFilter>("all");
  const [windowHours, setWindowHours] = useState<TimeWindowHours>(24);
  const [stepMinutes, setStepMinutes] = useState<number | null>(null);
  const [scopeKey, setScopeKey] = useState<string>("all");
  const [fontScale, setFontScale] = useState<"std" | "lg" | "xl">("std");
  const [devViewport, setDevViewport] = useState<"desktop" | "ipad" | "mobile">("desktop");

  const [authLocked, setAuthLocked] = useState(false);
  const [loginPasscode, setLoginPasscode] = useState("");
  const [loginErr, setLoginErr] = useState<string | null>(null);

  const [loading, setLoading] = useState(true);
  const [pulseRevalidating, setPulseRevalidating] = useState(false);
  const [bgActivity, setBgActivity] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // 0ms In-Memory SWR Cache for instant path/window switching without re-fetching 7 endpoints!
  const pulseCacheRef = useRef<Map<string, PulseSummary>>(new Map());

  const [pulse, setPulse] = useState<PulseSummary | null>(null);
  const [inventory, setInventory] = useState<{
    workspace_mode?: WorkspaceMode;
    accounts?: CloudAccount[];
    cache_meta?: CacheMeta;
    account_slots?: Record<string, { used: number; limit: number; available: number }>;
    environment: { active_mode: string; user?: string; subscription_name?: string };
    resources: FoundryResource[];
    projects?: FoundryProject[];
    quotas: QuotaCell[];
    recent_rotations: Array<{
      id: string;
      resource_name: string;
      previous_slot: string;
      new_slot: string;
      created_at: string;
      steps: Array<{ step: number; name: string; detail: string }>;
    }>;
    recent_auth_migrations?: AuthMigrationReceipt[];
  } | null>(null);
  const [principals, setPrincipals] = useState<Principal[]>([]);
  const [ledger, setLedger] = useState<{
    items: LedgerEntry[];
    direct_buckets?: DirectLedgerBucket[];
    pricing: Record<string, { input_per_1m: number; cache_read_per_1m: number; cache_write_per_1m: number; output_per_1m: number }>;
  }>({ items: [], direct_buckets: [], pricing: {} });
  const [gateways, setGateways] = useState<never[]>([]);
  const [archivedGateways, setArchivedGateways] = useState<never[]>([]);
  const [codexFleet, setCodexFleet] = useState<Record<string, unknown>>({});
  const [alertsData, setAlertsData] = useState<{
    rules: never[];
    events: AlertEventItem[];
    archived_events?: AlertEventItem[];
    counts?: { active: number; archived: number };
    retention_policy?: Partial<AlertRetentionPolicy>;
    channels_config: { email_to: string; smtp_host: string; sms_to: string; sms_webhook_url: string; teams_webhook_url: string };
  }>({
    rules: [],
    events: [],
    archived_events: [],
    channels_config: { email_to: "", smtp_host: "", sms_to: "", sms_webhook_url: "", teams_webhook_url: "" },
  });

  const handleNavigateTab = useCallback((tab: TabId) => {
    setActiveTab(tab);
    const parent = DOMAIN_TREE.find((d) => d.children.some((c) => c.id === tab));
    if (parent) {
      setExpandedDomains((prev) => ({ ...prev, [parent.id]: true }));
    }
  }, []);

  const toggleDomain = (domainId: CapabilityDomainId) => {
    setExpandedDomains((prev) => ({ ...prev, [domainId]: !prev[domainId] }));
  };

  useEffect(() => {
    if (typeof document !== "undefined") {
      if (fontScale === "std") delete document.documentElement.dataset.fontScale;
      else document.documentElement.dataset.fontScale = fontScale;
    }
  }, [fontScale]);

  useEffect(() => {
    const onAuthReq = () => setAuthLocked(true);
    window.addEventListener("fg:auth-required", onAuthReq);
    return () => window.removeEventListener("fg:auth-required", onAuthReq);
  }, []);

  const buildScopeQuery = useCallback(
    (extraParams: Record<string, string> = {}) => {
      const sp = new URLSearchParams(extraParams);
      if (scopeKey.startsWith("acct:")) sp.set("account_id", scopeKey.slice(5));
      if (scopeKey.startsWith("sub:")) sp.set("subscription_id", scopeKey.slice(4));
      const qs = sp.toString();
      return qs ? `?${qs}` : "";
    },
    [scopeKey]
  );

  const pulseKey = `${scopeKey}:${windowHours}:${pathFilter}:${stepMinutes ?? "auto"}`;
  const activePulseKeyRef = useRef(pulseKey);
  activePulseKeyRef.current = pulseKey;
  const syncPollTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (syncPollTimerRef.current !== null) {
        window.clearTimeout(syncPollTimerRef.current);
        syncPollTimerRef.current = null;
      }
    };
  }, [pulseKey]);

  const buildPulseParams = useCallback((): Record<string, string> => {
    const p: Record<string, string> = { path_filter: pathFilter, window_hours: String(windowHours) };
    if (stepMinutes !== null) p.step_minutes = String(stepMinutes);
    return p;
  }, [pathFilter, stepMinutes, windowHours]);

  const fetchPulseScoped = useCallback(
    async (bypassCache = false, retryLeft = 3) => {
      const reqKey = pulseKey;
      const cached = !bypassCache ? pulseCacheRef.current.get(reqKey) : undefined;
      if (cached) {
        setPulse(cached);
      } else if (pulse) {
        setPulseRevalidating(true);
      }
      try {
        const fresh = await apiFetch<PulseSummary>(
          `/api/v1/pulse${buildScopeQuery(buildPulseParams())}`
        );
        if (activePulseKeyRef.current !== reqKey) return;
        pulseCacheRef.current.set(reqKey, fresh);
        setPulse(fresh);
        const needLookback = Math.min(168, Math.max(24, windowHours));
        if (
          retryLeft > 0 &&
          fresh.workspace_mode === "azure_live" &&
          (fresh.monitor_sync_in_progress || (fresh.monitor_synced_lookback_hours ?? 0) < needLookback)
        ) {
          if (syncPollTimerRef.current !== null) window.clearTimeout(syncPollTimerRef.current);
          syncPollTimerRef.current = window.setTimeout(() => {
            if (activePulseKeyRef.current !== reqKey) return;
            pulseCacheRef.current.delete(reqKey);
            void fetchPulseScoped(true, retryLeft - 1);
          }, 2400);
        }
      } catch (err) {
        if (!cached && activePulseKeyRef.current === reqKey) setError((err as Error).message);
      } finally {
        if (activePulseKeyRef.current === reqKey) setPulseRevalidating(false);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [buildPulseParams, buildScopeQuery, pathFilter, pulseKey, stepMinutes, windowHours]
  );

  const refreshPulseOnly = useCallback(async () => {
    pulseCacheRef.current.clear();
    await fetchPulseScoped(true);
  }, [fetchPulseScoped]);

  const refreshInventoryOnly = useCallback(
    async (force = false) => {
      if (force) setBgActivity("正在同步云端拓扑与监控遥测...");
      try {
        pulseCacheRef.current.clear();
        const [inv, p] = await Promise.all([
          apiFetch<typeof inventory>(`/api/v1/foundry/inventory${buildScopeQuery(force ? { refresh: "true" } : {})}`),
          apiFetch<PulseSummary>(`/api/v1/pulse${buildScopeQuery(buildPulseParams())}`),
        ]);
        setInventory(inv);
        pulseCacheRef.current.set(pulseKey, p);
        setPulse(p);
      } finally {
        if (force) setBgActivity(null);
      }
    },
    [buildPulseParams, buildScopeQuery, pulseKey]
  );

  const refreshPrincipalsOnly = useCallback(async () => {
    const pr = await apiFetch<{ items: Principal[] }>("/api/v1/principals");
    setPrincipals(pr.items);
  }, []);

  const refreshLedgerAndAlerts = useCallback(async () => {
    pulseCacheRef.current.clear();
    const [lg, pr, al, p] = await Promise.all([
      apiFetch<typeof ledger>("/api/v1/ledger?limit=90"),
      apiFetch<{ items: Principal[] }>("/api/v1/principals"),
      apiFetch<typeof alertsData>("/api/v1/alerts"),
      apiFetch<PulseSummary>(`/api/v1/pulse${buildScopeQuery(buildPulseParams())}`),
    ]);
    setLedger(lg);
    setPrincipals(pr.items);
    setAlertsData(al);
    pulseCacheRef.current.set(pulseKey, p);
    setPulse(p);
  }, [buildPulseParams, buildScopeQuery, pulseKey]);

  const refreshGatewaysOnly = useCallback(async () => {
    pulseCacheRef.current.clear();
    const [gw, p] = await Promise.all([
      apiFetch<{ items: never[]; archived_items?: never[] }>("/api/v1/gateways"),
      apiFetch<PulseSummary>(`/api/v1/pulse${buildScopeQuery(buildPulseParams())}`),
    ]);
    setGateways(gw.items);
    setArchivedGateways(gw.archived_items || []);
    pulseCacheRef.current.set(pulseKey, p);
    setPulse(p);
  }, [buildPulseParams, buildScopeQuery, pulseKey]);

  const refreshCodexAndAlertsOnly = useCallback(async () => {
    const [cf, al] = await Promise.all([
      apiFetch<Record<string, unknown>>("/api/v1/codex/fleet"),
      apiFetch<typeof alertsData>("/api/v1/alerts"),
    ]);
    setCodexFleet(cf);
    setAlertsData(al);
  }, []);

  // Initial & Scope-level bootstrap (Does NOT re-run when pathFilter or windowHours changes!)
  const refreshAll = useCallback(async () => {
    try {
      setError(null);
      const sess = await apiFetch<{ authenticated: boolean; require_login: boolean }>("/api/v1/auth/session");
      if (sess.require_login && !sess.authenticated) {
        setAuthLocked(true);
        setLoading(false);
        return;
      }
      setAuthLocked(false);
      pulseCacheRef.current.clear();
      const [p, inv, pr, lg, gw, cf, al] = await Promise.all([
        apiFetch<PulseSummary>(`/api/v1/pulse${buildScopeQuery(buildPulseParams())}`),
        apiFetch<typeof inventory>(`/api/v1/foundry/inventory${buildScopeQuery()}`),
        apiFetch<{ items: Principal[] }>("/api/v1/principals"),
        apiFetch<typeof ledger>("/api/v1/ledger?limit=90"),
        apiFetch<{ items: never[]; archived_items?: never[] }>("/api/v1/gateways"),
        apiFetch<Record<string, unknown>>("/api/v1/codex/fleet"),
        apiFetch<typeof alertsData>("/api/v1/alerts"),
      ]);
      pulseCacheRef.current.set(`${scopeKey}:${windowHours}:${pathFilter}:${stepMinutes ?? "auto"}`, p);
      setPulse(p);
      setInventory(inv);
      setPrincipals(pr.items);
      setLedger(lg);
      setGateways(gw.items);
      setArchivedGateways(gw.archived_items || []);
      setCodexFleet(cf);
      setAlertsData(al);
      if (scopeKey.startsWith("sub:") && inv?.accounts) {
        const subId = scopeKey.slice(4);
        const managedSet = new Set(
          inv.accounts
            .filter((a) => a.enabled !== 0)
            .flatMap((a) => (a.managed_subscriptions ?? a.discovered_subscriptions).map((s) => s.subscription_id))
        );
        if (!managedSet.has(subId)) {
          setScopeKey("all");
        }
      }
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [buildScopeQuery, scopeKey]);

  const urlParams = typeof window !== "undefined" ? new URLSearchParams(window.location.search) : null;
  const standaloneJoinToken = urlParams?.get("join") || "";
  const isStandaloneMePortal = Boolean(standaloneJoinToken) || urlParams?.get("portal") === "me";

  useEffect(() => {
    if (isStandaloneMePortal) {
      setLoading(false);
      return;
    }
    void refreshAll();
  }, [isStandaloneMePortal, refreshAll]);

  // 0ms SWR effect ONLY for pathFilter, windowHours & stepMinutes!
  const didInitRef = useRef(false);
  useEffect(() => {
    if (!didInitRef.current) {
      didInitRef.current = true;
      return;
    }
    if (!authLocked) {
      void fetchPulseScoped(false);
    }
  }, [authLocked, fetchPulseScoped, pathFilter, stepMinutes, windowHours]);

  const submitConsoleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoginErr(null);
    try {
      const res = await apiFetch<{ session_token: string }>("/api/v1/auth/login", {
        method: "POST",
        body: JSON.stringify({ email: "admin@local.foundry", passcode: loginPasscode, role: "admin" }),
      });
      setConsoleSessionToken(res.session_token);
      setLoginPasscode("");
      setAuthLocked(false);
      setLoading(true);
      await refreshAll();
    } catch (err) {
      setLoginErr((err as Error).message);
    }
  };

  const cycleFontScale = () => {
    setFontScale((cur) => (cur === "std" ? "lg" : cur === "lg" ? "xl" : "std"));
  };

  // Only display manual viewport simulator when `?dev=1` is explicitly passed in URL; responsive CSS adapts natively otherwise!
  const isDevViewportToggleEnabled =
    typeof window !== "undefined" && window.location.search.includes("dev=1");

  const availableModels = Array.from(
    new Set([
      "gpt-6.2-terra",
      "gpt-6.2-sol",
      "gpt-6.2-astra",
      "gpt-6.1-luna",
      "gpt-5.4",
      "gpt-5.4-mini",
      "gpt-4.1-mini",
      "claude-sonnet-4.5",
      "DeepSeek-V4-Pro",
      "gpt-realtime-2.1",
      ...(pulse?.watermarks.map((w) => w.deployment_name) || []),
    ])
  );

  const viewportWrapperCls =
    devViewport === "mobile"
      ? "mx-auto max-w-[390px] border-x border-black/15 shadow-2xl min-h-screen bg-[#F5F5F7]"
      : devViewport === "ipad"
      ? "mx-auto max-w-[820px] border-x border-black/15 shadow-2xl min-h-screen bg-[#F5F5F7]"
      : "min-h-screen flex flex-col";

  if (isStandaloneMePortal) {
    return <EmployeeSelfServicePortal initialJoinToken={standaloneJoinToken} />;
  }

  return (
    <div className={viewportWrapperCls}>
      {/* Apple Frosted Glass Header — Responsive 2-Row Mobile + Always-Visible Live/Demo Status Pill */}
      <header className="sticky top-0 z-40 apple-glass border-b border-black/[0.06]">
        <div className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-2.5 px-4 py-2.5 sm:px-5">
          <div className="flex items-center gap-2.5 shrink-0">
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-[#1D1D1F] text-white shadow-xs">
              <Shield className="h-4 w-4" />
            </div>
            <div>
              <div className="text-[14px] font-semibold tracking-tight text-[#1D1D1F]">Foundry Guard</div>
              <div className="text-[10px] text-[#86868B] hidden sm:block">Azure Foundry & Copilot Governance</div>
            </div>
          </div>

          <div className="order-3 w-full md:order-2 md:w-auto md:flex-1 md:max-w-xl">
            <OmniVoiceCapsule onNavigateTab={handleNavigateTab} onRefreshAll={refreshAll} />
          </div>

          <div className="order-2 flex items-center gap-1.5 sm:gap-2 md:order-3 shrink-0">
            {bgActivity && (
              <span className="hidden xl:inline-flex items-center gap-1.5 rounded-full bg-[#0071E3]/10 px-3 py-1 text-[11px] font-medium text-[#0071E3]">
                <Loader2 className="h-3 w-3 animate-spin" /> {bgActivity}
              </span>
            )}

            {inventory?.accounts && inventory.accounts.length > 0 && (
              <select
                value={scopeKey}
                onChange={(e) => setScopeKey(e.target.value)}
                aria-label="按账号或订阅全局筛选"
                className="hidden sm:block sm:max-w-48 rounded-full border border-black/10 bg-[#F5F5F7] px-2.5 py-1 text-[11px] font-medium text-[#1D1D1F]"
              >
                <option value="all">全部已勾选订阅</option>
                {inventory.accounts
                  .filter((ac) => ac.enabled !== 0)
                  .map((ac) => {
                    const visibleSubs = ac.managed_subscriptions ?? ac.discovered_subscriptions;
                    return (
                      <optgroup key={ac.id} label={`账号: ${ac.alias}`}>
                        <option value={`acct:${ac.id}`}>账号: {ac.alias}</option>
                        {visibleSubs.slice(0, 24).map((s) => (
                          <option key={s.subscription_id} value={`sub:${s.subscription_id}`}>
                            └ {s.subscription_name}
                          </option>
                        ))}
                      </optgroup>
                    );
                  })}
              </select>
            )}

            {/* Always visible on Desktop, iPad, AND Mobile so on-call operators always know Live vs Demo! */}
            <button
              type="button"
              onClick={() => handleNavigateTab("settings")}
              className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-medium font-mono-tabular transition ${
                inventory?.workspace_mode === "demo_sandbox"
                  ? "bg-amber-500/15 text-amber-900 hover:bg-amber-500/25"
                  : "bg-emerald-500/12 text-emerald-800 hover:bg-emerald-500/20"
              }`}
              title="点击切换真实 Azure 环境 / 演示沙箱"
            >
              <span
                className={`h-1.5 w-1.5 rounded-full shrink-0 ${
                  inventory?.workspace_mode === "demo_sandbox" ? "bg-amber-500" : "bg-emerald-500"
                }`}
              />
              {inventory?.workspace_mode === "demo_sandbox" ? (
                "Demo"
              ) : (
                <span className="whitespace-nowrap">
                  <span className="hidden sm:inline">Azure Live</span>
                  <span className="sm:hidden">Live</span>
                </span>
              )}
            </button>

            <DeploymentStatusPill />

            {/* Dev-Only Viewport Switcher (Shown strictly when ?dev=1 is present; normal UI auto-adapts responsively) */}
            {isDevViewportToggleEnabled && (
              <div className="hidden md:inline-flex items-center gap-0.5 rounded-full border border-black/10 bg-[#F5F5F7] p-0.5 text-[10.5px]">
                <button
                  type="button"
                  onClick={() => setDevViewport("desktop")}
                  title="桌面全宽视图"
                  className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 ${
                    devViewport === "desktop" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
                  }`}
                >
                  <Monitor className="h-3 w-3" /> Mac
                </button>
                <button
                  type="button"
                  onClick={() => setDevViewport("ipad")}
                  title="iPad 820px 视图预览"
                  className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 ${
                    devViewport === "ipad" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
                  }`}
                >
                  <Tablet className="h-3 w-3" /> iPad
                </button>
                <button
                  type="button"
                  onClick={() => setDevViewport("mobile")}
                  title="手机 390px 视图预览"
                  className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 ${
                    devViewport === "mobile" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
                  }`}
                >
                  <Smartphone className="h-3 w-3" /> 手机
                </button>
              </div>
            )}

            {/* Header-Anchored `?` Capability Compass Popover (Zero vertical banner noise!) */}
            <CapabilityCompassStrip onNavigateTab={handleNavigateTab} />

            <button
              type="button"
              onClick={cycleFontScale}
              title="切换全站字号档位（标准 / 大字 / 特大）"
              className="rounded-full border border-black/10 bg-white/80 px-2 py-1 text-[11px] font-semibold text-[#515154] hover:text-[#1D1D1F]"
            >
              Aa{fontScale === "lg" ? "+" : fontScale === "xl" ? "++" : ""}
            </button>
          </div>
        </div>
      </header>

      {/* Console Authentication Gate Modal (for 0.0.0.0 / Shared Linux Server Deployments) */}
      {authLocked && (
        <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 flex items-center justify-center bg-black/35 backdrop-blur-sm p-4">
          <form onSubmit={(e) => void submitConsoleLogin(e)} className="w-full max-w-sm rounded-3xl bg-white p-6 shadow-2xl space-y-4">
            <div className="flex items-center gap-2.5">
              <div className="flex h-9 w-9 items-center justify-center rounded-2xl bg-[#1D1D1F] text-white">
                <Lock className="h-4 w-4" />
              </div>
              <div>
                <h2 className="text-[16px] font-semibold text-[#1D1D1F]">Foundry Guard 控制台安全验证</h2>
                <p className="text-[11px] text-[#86868B]">请输入服务端配置的 `FG_ADMIN_PASSCODE`</p>
              </div>
            </div>
            <MaskedSecretInput
              value={loginPasscode}
              onChange={setLoginPasscode}
              placeholder="输入管理员访问口令..."
              ariaLabel="管理员访问口令"
              className="rounded-xl border border-black/15 bg-[#F5F5F7] px-3.5 py-2.5 text-[13px]"
            />
            {loginErr && <div className="text-[12px] text-red-600">{loginErr}</div>}
            <button
              type="submit"
              className="w-full rounded-full bg-[#1D1D1F] py-2.5 text-[13px] font-medium text-white hover:bg-black"
            >
              解锁管理控制台
            </button>
          </form>
        </div>
      )}

      {/* Main Layout: Unified 4-Domain Collapsible Tree Sidebar + Clean Single-Focus Canvas */}
      <div
        className={`mx-auto flex w-full max-w-[1440px] flex-1 flex-col gap-5 px-4 py-5 sm:px-5 ${
          devViewport === "desktop" ? "lg:flex-row" : ""
        }`}
      >
        <aside className={`w-full shrink-0 ${devViewport === "desktop" ? "lg:w-52" : ""}`}>
          {/* Mobile / Tablet Compact Horizontal Sub-Item Scroller */}
          <nav className={`flex gap-1.5 overflow-x-auto snap-x pb-1 ${devViewport === "desktop" ? "lg:hidden" : ""}`}>
            {DOMAIN_TREE.flatMap((d) => d.children).map((sub) => {
              const selected = activeTab === sub.id;
              return (
                <button
                  key={sub.id}
                  type="button"
                  onClick={() => handleNavigateTab(sub.id)}
                  className={`snap-start shrink-0 rounded-full px-3 py-1.5 text-[12px] transition ${
                    selected
                      ? "bg-[#1D1D1F] text-white font-semibold shadow-2xs"
                      : "bg-white/75 text-[#515154] border border-black/[0.05]"
                  }`}
                >
                  {sub.label}
                </button>
              );
            })}
          </nav>

          {/* Desktop 4-Domain Collapsible Hierarchy */}
          <nav className={devViewport === "desktop" ? "hidden lg:flex lg:flex-col lg:gap-2" : "hidden"}>
            {DOMAIN_TREE.map((domain) => {
              const Icon = domain.icon;
              const isExpanded = expandedDomains[domain.id];
              const hasActiveChild = domain.children.some((c) => c.id === activeTab);
              const activeAlertsCount = alertsData.events.length;

              return (
                <div key={domain.id} className="rounded-2xl bg-white/55 border border-black/[0.04] p-1.5">
                  <button
                    type="button"
                    onClick={() => toggleDomain(domain.id)}
                    className={`flex w-full items-center justify-between rounded-xl px-2.5 py-2 text-left transition ${
                      hasActiveChild ? "text-[#1D1D1F] font-semibold" : "text-[#515154] hover:text-[#1D1D1F] font-medium"
                    }`}
                  >
                    <span className="flex items-center gap-2 text-[12.5px]">
                      <Icon className={`h-4 w-4 shrink-0 ${hasActiveChild ? "text-[#0071E3]" : "text-[#86868B]"}`} />
                      <span>{domain.label}</span>
                    </span>
                    {isExpanded ? (
                      <ChevronDown className="h-3.5 w-3.5 text-[#86868B]" />
                    ) : (
                      <ChevronRight className="h-3.5 w-3.5 text-[#86868B]" />
                    )}
                  </button>

                  {isExpanded && (
                    <div className="mt-0.5 space-y-0.5 pl-4 pr-1 pb-0.5">
                      {domain.children.map((sub) => {
                        const selected = activeTab === sub.id;
                        return (
                          <button
                            key={sub.id}
                            type="button"
                            onClick={() => handleNavigateTab(sub.id)}
                            className={`flex w-full items-center justify-between rounded-xl px-3 py-1.5 text-left text-[12px] transition ${
                              selected
                                ? "bg-white text-[#1D1D1F] font-semibold shadow-2xs border border-black/[0.06]"
                                : "text-[#515154] hover:bg-white/70 hover:text-[#1D1D1F]"
                            }`}
                          >
                            <span className="truncate">{sub.label}</span>
                            {sub.id === "guardrails" && activeAlertsCount > 0 && (
                              <span className="ml-1 rounded-full bg-red-600 px-1.5 py-0.2 text-[9.5px] font-mono-tabular font-semibold text-white">
                                {activeAlertsCount}
                              </span>
                            )}
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}
          </nav>
        </aside>

        <main className="@container min-w-0 flex-1">
          {error && (
            <div className="mb-4 rounded-2xl border border-red-500/20 bg-red-50 p-4 text-[13px] text-red-700">
              连接控制面异常：{error}
            </div>
          )}

          {loading || !pulse || !inventory ? (
            /* Zero-CLS Skeleton Screen */
            <div className="space-y-4 animate-pulse">
              <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
                {[1, 2, 3, 4].map((i) => (
                  <div key={i} className="apple-card h-24 bg-white/80" />
                ))}
              </div>
              <div className="apple-card h-64 bg-white/80" />
              <div className="apple-card h-48 bg-white/80" />
            </div>
          ) : (
            <div className="space-y-5">
              {/* 1.1 Real-Time Posture & Animated SVG Flowchart */}
              {activeTab === "pulse" && (
                <PulseView
                  pulse={pulse}
                  pathFilter={pathFilter}
                  windowHours={windowHours}
                  stepMinutes={stepMinutes}
                  scopeKey={scopeKey}
                  gatewaysCount={gateways.length}
                  isRevalidating={pulseRevalidating}
                  onChangePathFilter={setPathFilter}
                  onChangeWindowHours={(wh) => {
                    setStepMinutes(null);
                    setWindowHours(wh);
                  }}
                  onChangeStepMinutes={setStepMinutes}
                  onRefreshPulse={refreshPulseOnly}
                  onForceCloudSync={() => refreshInventoryOnly(true)}
                  onNavigateTab={handleNavigateTab}
                />
              )}

              {/* 1.2 Local Edge AI Radar & Config Vault */}
              {activeTab === "local" && <LocalRadarAndVaultView />}

              {/* 2.1 Cloud Accounts, Subscriptions, Voice Brain & Daemon */}
              {activeTab === "settings" && (
                <SettingsAndOnboardingView
                  resources={inventory.resources}
                  projects={inventory.projects || []}
                  deployments={pulse.watermarks}
                  onRefreshAll={refreshAll}
                />
              )}

              {/* 2.2 Idempotent LiteLLM / NewAPI Gateway Bootstrapper */}
              {activeTab === "gateways" && (
                <GatewaysBootstrapView
                  gateways={gateways}
                  archivedGateways={archivedGateways}
                  resources={inventory.resources}
                  onRefreshGateways={refreshGatewaysOnly}
                />
              )}

              {/* 2.2B Universal Global & Domestic AI Harnesses + WeChat/URL 1-Link Onboarding + Personal /me */}
              {activeTab === "harnesses" && <EcosystemHarnessesHubView />}

              {/* 2.3 Dedicated Codex Fleet Parameter Center */}
              {activeTab === "codex" && (
                <FleetAndGuardrailsView
                  codexFleet={codexFleet}
                  alertsData={alertsData}
                  availableModels={availableModels}
                  sectionMode="codex"
                  onRefresh={refreshCodexAndAlertsOnly}
                />
              )}

              {/* 3.1 Azure Model Studio & Regional Quotas */}
              {activeTab === "studio" && (
                <FoundryStudioView
                  quotas={inventory.quotas}
                  resources={inventory.resources}
                  accountSlots={inventory.account_slots}
                  cacheMeta={inventory.cache_meta}
                  deployments={pulse.watermarks}
                  onRefreshInventory={refreshInventoryOnly}
                />
              )}

              {/* 3.2 Benchmark & What-If FinOps Arena */}
              {activeTab === "benchmark" && (
                <BenchmarkArenaView availableModels={availableModels} deployments={pulse.watermarks} />
              )}

              {/* 3.3 Three-Layer Unified Key Governance Hub */}
              {activeTab === "access" && (
                <AccessAndKeysView
                  resources={inventory.resources}
                  principals={principals}
                  gateways={gateways}
                  rotations={inventory.recent_rotations}
                  authMigrations={inventory.recent_auth_migrations || []}
                  availableModels={availableModels}
                  deployments={pulse.watermarks}
                  onRefreshInventory={() => refreshInventoryOnly(false)}
                  onRefreshPrincipals={refreshPrincipalsOnly}
                  onRefreshGateways={refreshGatewaysOnly}
                />
              )}

              {/* 3.4 Anti-Theft Guardrails & Auto-Archived Alert Inbox */}
              {activeTab === "guardrails" && (
                <FleetAndGuardrailsView
                  codexFleet={codexFleet}
                  alertsData={alertsData}
                  availableModels={availableModels}
                  sectionMode="alerts"
                  onRefresh={refreshCodexAndAlertsOnly}
                />
              )}

              {/* 3.5 Platform Self-Defense AI Sentinel & Honey-Stream Tarpit */}
              {activeTab === "sentinel" && <SentinelDefenseView availableModels={availableModels} />}

              {/* 4.1 & 4.2 Unified 5D 4D Ledger vs Dedicated Zero-Config GitHub Copilot & ACR Hub */}
              {(activeTab === "ledger" || activeTab === "copilot_acr") && (
                <UnifiedLedgerHubView
                  principals={principals}
                  scopeKey={scopeKey}
                  availableRegions={Array.from(new Set(inventory.resources.map((r) => r.region)))}
                  availableSubscriptions={
                    inventory.accounts?.flatMap((a) => a.discovered_subscriptions) || []
                  }
                  viewScope={activeTab === "copilot_acr" ? "copilot" : "foundry"}
                  initialDim={activeTab === "copilot_acr" ? "copilot" : "keys"}
                  onNavigateTab={handleNavigateTab}
                  onRefreshGlobal={refreshLedgerAndAlerts}
                />
              )}

              {/* 4.3 Architecture Blueprint & Billing Consent */}
              {activeTab === "architecture" && <ArchitectureAndConsentView />}
            </div>
          )}
        </main>
      </div>
    </div>
  );
};

export default App;
