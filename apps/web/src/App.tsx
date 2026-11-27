import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  Cpu,
  KeyRound,
  Laptop,
  ListOrdered,
  Loader2,
  Lock,
  Monitor,
  Settings,
  Shield,
  Smartphone,
  Tablet,
} from "lucide-react";
import { apiFetch, setConsoleSessionToken } from "./lib/api";
import { OmniVoiceCapsule } from "./components/OmniVoiceCapsule";
import { FoundryStudioView, PulseView } from "./components/PulseAndStudioView";
import { BenchmarkArenaView } from "./components/BenchmarkArenaView";
import { AccessAndKeysView, GatewaysBootstrapView } from "./components/GatewaysAndAccessView";
import { FleetAndGuardrailsView, LiveLedgerView } from "./components/LedgerAndGuardrailsView";
import { LocalRadarAndVaultView, SettingsAndOnboardingView } from "./components/LocalAndSettingsView";
import { ArchitectureAndConsentView } from "./components/ArchitectureAndConsentView";
import { MaskedSecretInput } from "./components/ActionPrimitives";
import type {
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

type PrimaryModuleId = "pulse" | "ledger" | "models" | "access_gw" | "local_ops" | "settings_arch";

const PRIMARY_NAV: Array<{
  group: string;
  items: Array<{ id: PrimaryModuleId; label: string; icon: React.ComponentType<{ className?: string }> }>;
}> = [
  {
    group: "态势与对账",
    items: [
      { id: "pulse", label: "态势总览", icon: Activity },
      { id: "ledger", label: "全链路账本", icon: ListOrdered },
    ],
  },
  {
    group: "模型与网关",
    items: [
      { id: "models", label: "模型与测速", icon: Cpu },
      { id: "access_gw", label: "权限与网关", icon: KeyRound },
    ],
  },
  {
    group: "防线与底座",
    items: [
      { id: "local_ops", label: "本机与告警", icon: Laptop },
      { id: "settings_arch", label: "连接与授权", icon: Settings },
    ],
  },
];

export const App: React.FC = () => {
  const [primaryMod, setPrimaryMod] = useState<PrimaryModuleId>("pulse");
  const [modelsSubTab, setModelsSubTab] = useState<"studio" | "benchmark">("studio");
  const [accessSubTab, setAccessSubTab] = useState<"access" | "gateways">("access");
  const [localSubTab, setLocalSubTab] = useState<"local" | "guardrails">("local");
  const [settingsSubTab, setSettingsSubTab] = useState<"settings" | "architecture">("settings");

  const [pathFilter, setPathFilter] = useState<PathFilter>("all");
  const [windowHours, setWindowHours] = useState<TimeWindowHours>(24);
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
  } | null>(null);
  const [principals, setPrincipals] = useState<Principal[]>([]);
  const [ledger, setLedger] = useState<{
    items: LedgerEntry[];
    direct_buckets?: DirectLedgerBucket[];
    pricing: Record<string, { input_per_1m: number; cache_read_per_1m: number; cache_write_per_1m: number; output_per_1m: number }>;
  }>({ items: [], direct_buckets: [], pricing: {} });
  const [gateways, setGateways] = useState<never[]>([]);
  const [codexFleet, setCodexFleet] = useState<Record<string, unknown>>({});
  const [alertsData, setAlertsData] = useState<{
    rules: never[];
    events: never[];
    channels_config: { email_to: string; smtp_host: string; sms_to: string; sms_webhook_url: string; teams_webhook_url: string };
  }>({
    rules: [],
    events: [],
    channels_config: { email_to: "", smtp_host: "", sms_to: "", sms_webhook_url: "", teams_webhook_url: "" },
  });

  const handleNavigateTab = useCallback((tab: TabId) => {
    if (tab === "pulse") setPrimaryMod("pulse");
    else if (tab === "ledger") setPrimaryMod("ledger");
    else if (tab === "studio") {
      setPrimaryMod("models");
      setModelsSubTab("studio");
    } else if (tab === "benchmark") {
      setPrimaryMod("models");
      setModelsSubTab("benchmark");
    } else if (tab === "access") {
      setPrimaryMod("access_gw");
      setAccessSubTab("access");
    } else if (tab === "gateways") {
      setPrimaryMod("access_gw");
      setAccessSubTab("gateways");
    } else if (tab === "local") {
      setPrimaryMod("local_ops");
      setLocalSubTab("local");
    } else if (tab === "guardrails") {
      setPrimaryMod("local_ops");
      setLocalSubTab("guardrails");
    } else if (tab === "architecture") {
      setPrimaryMod("settings_arch");
      setSettingsSubTab("architecture");
    } else if (tab === "settings") {
      setPrimaryMod("settings_arch");
      setSettingsSubTab("settings");
    }
  }, []);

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

  const pulseKey = `${scopeKey}:${windowHours}:${pathFilter}`;

  const fetchPulseScoped = useCallback(
    async (bypassCache = false) => {
      const cached = !bypassCache ? pulseCacheRef.current.get(pulseKey) : undefined;
      if (cached) {
        setPulse(cached);
      } else if (pulse) {
        setPulseRevalidating(true);
      }
      try {
        const fresh = await apiFetch<PulseSummary>(
          `/api/v1/pulse${buildScopeQuery({ path_filter: pathFilter, window_hours: String(windowHours) })}`
        );
        pulseCacheRef.current.set(pulseKey, fresh);
        setPulse(fresh);
      } catch (err) {
        if (!cached) setError((err as Error).message);
      } finally {
        setPulseRevalidating(false);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [buildScopeQuery, pathFilter, pulseKey, windowHours]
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
          apiFetch<PulseSummary>(
            `/api/v1/pulse${buildScopeQuery({ path_filter: pathFilter, window_hours: String(windowHours) })}`
          ),
        ]);
        setInventory(inv);
        pulseCacheRef.current.set(pulseKey, p);
        setPulse(p);
      } finally {
        if (force) setBgActivity(null);
      }
    },
    [buildScopeQuery, pathFilter, pulseKey, windowHours]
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
      apiFetch<PulseSummary>(
        `/api/v1/pulse${buildScopeQuery({ path_filter: pathFilter, window_hours: String(windowHours) })}`
      ),
    ]);
    setLedger(lg);
    setPrincipals(pr.items);
    setAlertsData(al);
    pulseCacheRef.current.set(pulseKey, p);
    setPulse(p);
  }, [buildScopeQuery, pathFilter, pulseKey, windowHours]);

  const refreshGatewaysOnly = useCallback(async () => {
    const gw = await apiFetch<{ items: never[] }>("/api/v1/gateways");
    setGateways(gw.items);
  }, []);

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
        apiFetch<PulseSummary>(
          `/api/v1/pulse${buildScopeQuery({ path_filter: pathFilter, window_hours: String(windowHours) })}`
        ),
        apiFetch<typeof inventory>(`/api/v1/foundry/inventory${buildScopeQuery()}`),
        apiFetch<{ items: Principal[] }>("/api/v1/principals"),
        apiFetch<typeof ledger>("/api/v1/ledger?limit=90"),
        apiFetch<{ items: never[] }>("/api/v1/gateways"),
        apiFetch<Record<string, unknown>>("/api/v1/codex/fleet"),
        apiFetch<typeof alertsData>("/api/v1/alerts"),
      ]);
      pulseCacheRef.current.set(`${scopeKey}:${windowHours}:${pathFilter}`, p);
      setPulse(p);
      setInventory(inv);
      setPrincipals(pr.items);
      setLedger(lg);
      setGateways(gw.items);
      setCodexFleet(cf);
      setAlertsData(al);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [buildScopeQuery, scopeKey]);

  useEffect(() => {
    void refreshAll();
  }, [refreshAll]);

  // 0ms SWR effect ONLY for pathFilter & windowHours!
  const didInitRef = useRef(false);
  useEffect(() => {
    if (!didInitRef.current) {
      didInitRef.current = true;
      return;
    }
    if (!authLocked) {
      void fetchPulseScoped(false);
    }
  }, [authLocked, fetchPulseScoped, pathFilter, windowHours]);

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

  const isLocalDevHost =
    typeof window !== "undefined" &&
    (window.location.hostname === "127.0.0.1" ||
      window.location.hostname === "localhost" ||
      window.location.search.includes("dev=1"));

  const availableModels = Array.from(
    new Set([
      "gpt-6.2-sol",
      "gpt-6.2-astra",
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
              <div className="text-[10px] text-[#86868B] hidden sm:block">Azure Foundry Governance · v4.0</div>
            </div>
          </div>

          <div className="order-3 w-full md:order-2 md:w-auto md:flex-1 md:max-w-xl">
            <OmniVoiceCapsule onNavigateTab={handleNavigateTab} onRefreshAll={refreshAll} />
          </div>

          <div className="order-2 flex items-center gap-2 md:order-3 shrink-0">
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
                className="max-w-36 sm:max-w-44 rounded-full border border-black/10 bg-[#F5F5F7] px-2.5 py-1 text-[11px] font-medium text-[#1D1D1F]"
              >
                <option value="all">全部账号/订阅</option>
                {inventory.accounts.map((ac) => (
                  <optgroup key={ac.id} label={`账号: ${ac.alias}`}>
                    <option value={`acct:${ac.id}`}>账号: {ac.alias}</option>
                    {ac.discovered_subscriptions.slice(0, 12).map((s) => (
                      <option key={s.subscription_id} value={`sub:${s.subscription_id}`}>
                        └ {s.subscription_name}
                      </option>
                    ))}
                  </optgroup>
                ))}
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
                className={`h-1.5 w-1.5 rounded-full ${
                  inventory?.workspace_mode === "demo_sandbox" ? "bg-amber-500" : "bg-emerald-500"
                }`}
              />
              {inventory?.workspace_mode === "demo_sandbox" ? "Demo" : "Azure Live"}
            </button>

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

      {/* Main Layout: 6-Module Minimalist Sidebar + Fluid Content Canvas */}
      <div className="mx-auto flex w-full max-w-[1440px] flex-1 flex-col gap-5 px-4 py-5 sm:px-5 lg:flex-row">
        <aside className="w-full shrink-0 lg:w-48">
          <nav className="flex gap-2 overflow-x-auto snap-x pb-1 lg:flex-col lg:space-y-4 lg:pb-0">
            {PRIMARY_NAV.map((sec) => (
              <div key={sec.group} className="flex gap-1.5 lg:flex-col">
                <div className="hidden px-3 text-[11px] font-semibold text-[#86868B] lg:block mb-0.5">{sec.group}</div>
                {sec.items.map((item) => {
                  const Icon = item.icon;
                  const selected = primaryMod === item.id;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => setPrimaryMod(item.id)}
                      className={`snap-start flex items-center gap-2.5 rounded-2xl px-3.5 py-2 text-left transition shrink-0 ${
                        selected
                          ? "bg-white text-[#1D1D1F] shadow-xs border border-black/[0.06] font-semibold"
                          : "text-[#515154] hover:bg-white/60 font-medium"
                      }`}
                    >
                      <Icon className={`h-4 w-4 shrink-0 ${selected ? "text-[#0071E3]" : "text-[#86868B]"}`} />
                      <span className="text-[13px]">{item.label}</span>
                    </button>
                  );
                })}
              </div>
            ))}
          </nav>
        </aside>

        <main className="min-w-0 flex-1">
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
            <>
              {primaryMod === "pulse" && (
                <PulseView
                  pulse={pulse}
                  pathFilter={pathFilter}
                  windowHours={windowHours}
                  gatewaysCount={gateways.length}
                  isRevalidating={pulseRevalidating}
                  onChangePathFilter={setPathFilter}
                  onChangeWindowHours={setWindowHours}
                  onRefreshPulse={refreshPulseOnly}
                  onForceCloudSync={() => refreshInventoryOnly(true)}
                  onNavigateTab={handleNavigateTab}
                />
              )}

              {primaryMod === "ledger" && (
                <LiveLedgerView
                  entries={ledger.items}
                  directBuckets={ledger.direct_buckets || []}
                  pricing={ledger.pricing}
                  principals={principals}
                  onRefreshLedger={refreshLedgerAndAlerts}
                />
              )}

              {primaryMod === "models" && (
                <div className="space-y-4">
                  <div className="inline-flex rounded-2xl bg-white p-1 border border-black/[0.06] shadow-2xs text-[12px]">
                    <button
                      type="button"
                      onClick={() => setModelsSubTab("studio")}
                      className={`rounded-xl px-4 py-1.5 font-medium transition ${
                        modelsSubTab === "studio" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
                      }`}
                    >
                      模型目录与区域配额
                    </button>
                    <button
                      type="button"
                      onClick={() => setModelsSubTab("benchmark")}
                      className={`rounded-xl px-4 py-1.5 font-medium transition ${
                        modelsSubTab === "benchmark" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
                      }`}
                    >
                      TTFT 测速与月费比价
                    </button>
                  </div>
                  {modelsSubTab === "studio" ? (
                    <FoundryStudioView
                      quotas={inventory.quotas}
                      resources={inventory.resources}
                      accountSlots={inventory.account_slots}
                      cacheMeta={inventory.cache_meta}
                      deployments={pulse.watermarks}
                      onRefreshInventory={refreshInventoryOnly}
                    />
                  ) : (
                    <BenchmarkArenaView availableModels={availableModels} />
                  )}
                </div>
              )}

              {primaryMod === "access_gw" && (
                <div className="space-y-4">
                  <div className="inline-flex rounded-2xl bg-white p-1 border border-black/[0.06] shadow-2xs text-[12px]">
                    <button
                      type="button"
                      onClick={() => setAccessSubTab("access")}
                      className={`rounded-xl px-4 py-1.5 font-medium transition ${
                        accessSubTab === "access" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
                      }`}
                    >
                      两层权限与密钥治理
                    </button>
                    <button
                      type="button"
                      onClick={() => setAccessSubTab("gateways")}
                      className={`rounded-xl px-4 py-1.5 font-medium transition ${
                        accessSubTab === "gateways" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
                      }`}
                    >
                      LiteLLM / NewAPI 幂等部署舱 ({gateways.length})
                    </button>
                  </div>
                  {accessSubTab === "access" ? (
                    <AccessAndKeysView
                      resources={inventory.resources}
                      principals={principals}
                      rotations={inventory.recent_rotations}
                      availableModels={availableModels}
                      onRefreshInventory={() => refreshInventoryOnly(false)}
                      onRefreshPrincipals={refreshPrincipalsOnly}
                    />
                  ) : (
                    <GatewaysBootstrapView gateways={gateways} onRefreshGateways={refreshGatewaysOnly} />
                  )}
                </div>
              )}

              {primaryMod === "local_ops" && (
                <div className="space-y-4">
                  <div className="inline-flex rounded-2xl bg-white p-1 border border-black/[0.06] shadow-2xs text-[12px]">
                    <button
                      type="button"
                      onClick={() => setLocalSubTab("local")}
                      className={`rounded-xl px-4 py-1.5 font-medium transition ${
                        localSubTab === "local" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
                      }`}
                    >
                      本机安全体检与快照回滚
                    </button>
                    <button
                      type="button"
                      onClick={() => setLocalSubTab("guardrails")}
                      className={`rounded-xl px-4 py-1.5 font-medium transition ${
                        localSubTab === "guardrails" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
                      }`}
                    >
                      Codex 终端无损同步与告警策略
                    </button>
                  </div>
                  {localSubTab === "local" ? (
                    <LocalRadarAndVaultView />
                  ) : (
                    <FleetAndGuardrailsView
                      codexFleet={codexFleet}
                      alertsData={alertsData}
                      availableModels={availableModels}
                      onRefresh={refreshCodexAndAlertsOnly}
                    />
                  )}
                </div>
              )}

              {primaryMod === "settings_arch" && (
                <div className="space-y-4">
                  <div className="inline-flex rounded-2xl bg-white p-1 border border-black/[0.06] shadow-2xs text-[12px]">
                    <button
                      type="button"
                      onClick={() => setSettingsSubTab("settings")}
                      className={`rounded-xl px-4 py-1.5 font-medium transition ${
                        settingsSubTab === "settings" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
                      }`}
                    >
                      多账号连接池与守护进程
                    </button>
                    <button
                      type="button"
                      onClick={() => setSettingsSubTab("architecture")}
                      className={`rounded-xl px-4 py-1.5 font-medium transition ${
                        settingsSubTab === "architecture" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
                      }`}
                    >
                      技术栈架构、四层遥测与计费授权
                    </button>
                  </div>
                  {settingsSubTab === "settings" ? (
                    <SettingsAndOnboardingView
                      resources={inventory.resources}
                      projects={inventory.projects || []}
                      deployments={pulse.watermarks}
                      onRefreshAll={refreshAll}
                    />
                  ) : (
                    <ArchitectureAndConsentView />
                  )}
                </div>
              )}
            </>
          )}
        </main>
      </div>

      {/* HITL Dev Viewport Switcher Floating Pill (Only on localhost / ?dev=1) */}
      {isLocalDevHost && (
        <div className="fixed bottom-4 right-4 z-40 inline-flex items-center gap-1 rounded-full border border-black/10 bg-white/95 p-1 shadow-lg text-[11px]">
          <button
            type="button"
            onClick={() => setDevViewport("desktop")}
            title="桌面全宽视图"
            className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 ${
              devViewport === "desktop" ? "bg-[#1D1D1F] text-white" : "text-[#515154]"
            }`}
          >
            <Monitor className="h-3 w-3" /> Mac
          </button>
          <button
            type="button"
            onClick={() => setDevViewport("ipad")}
            title="iPad 820px 视图预览"
            className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 ${
              devViewport === "ipad" ? "bg-[#1D1D1F] text-white" : "text-[#515154]"
            }`}
          >
            <Tablet className="h-3 w-3" /> iPad
          </button>
          <button
            type="button"
            onClick={() => setDevViewport("mobile")}
            title="手机 390px 视图预览"
            className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 ${
              devViewport === "mobile" ? "bg-[#1D1D1F] text-white" : "text-[#515154]"
            }`}
          >
            <Smartphone className="h-3 w-3" /> 手机
          </button>
        </div>
      )}
    </div>
  );
};

export default App;
