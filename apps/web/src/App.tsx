import React, { useCallback, useEffect, useState } from "react";
import { Activity, BellRing, Cpu, Gauge, KeyRound, Laptop, Layers, ListOrdered, Loader2, RefreshCw, Server, Settings, Shield } from "lucide-react";
import { apiFetch } from "./lib/api";
import { OmniVoiceCapsule } from "./components/OmniVoiceCapsule";
import { FoundryStudioView, PulseView } from "./components/PulseAndStudioView";
import { BenchmarkArenaView } from "./components/BenchmarkArenaView";
import { AccessAndKeysView, GatewaysBootstrapView } from "./components/GatewaysAndAccessView";
import { FleetAndGuardrailsView, LiveLedgerView } from "./components/LedgerAndGuardrailsView";
import { LocalRadarAndVaultView, SettingsAndOnboardingView } from "./components/LocalAndSettingsView";
import { ArchitectureAndConsentView } from "./components/ArchitectureAndConsentView";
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

const NAV_SECTIONS: Array<{
  group: string;
  items: Array<{ id: TabId; label: string; sub: string; icon: React.ComponentType<{ className?: string }> }>;
}> = [
  {
    group: "态势与对账 · Analytics",
    items: [
      { id: "pulse", label: "双域态势大盘", sub: "Cloud & Local Pulse", icon: Activity },
      { id: "ledger", label: "全链路账本", sub: "5W1H & Direct Ledger", icon: ListOrdered },
      { id: "benchmark", label: "测速与比价", sub: "TTFT & Cost Arena", icon: Gauge },
    ],
  },
  {
    group: "资产与网关 · Infrastructure",
    items: [
      { id: "studio", label: "模型与配额", sub: "Foundry Studio", icon: Cpu },
      { id: "gateways", label: "网关部署舱", sub: "LiteLLM / NewAPI", icon: Server },
      { id: "local", label: "本机体检与回滚", sub: "Local Radar & Vault", icon: Laptop },
    ],
  },
  {
    group: "安全与治理 · Governance",
    items: [
      { id: "access", label: "权限与密钥", sub: "2-Layer RBAC & Keys", icon: KeyRound },
      { id: "guardrails", label: "终端与告警", sub: "Codex & Alerts", icon: BellRing },
      { id: "architecture", label: "架构与授权", sub: "Tech, Cost & Consent", icon: Layers },
      { id: "settings", label: "连接与设置", sub: "Multi-Account & CLI", icon: Settings },
    ],
  },
];

export const App: React.FC = () => {
  const [activeTab, setActiveTab] = useState<TabId>("pulse");
  const [pathFilter, setPathFilter] = useState<PathFilter>("all");
  const [windowHours, setWindowHours] = useState<TimeWindowHours>(24);
  const [scopeKey, setScopeKey] = useState<string>("all"); // "all" | "acct:<id>" | "sub:<id>"
  const [loading, setLoading] = useState(true);
  const [bgActivity, setBgActivity] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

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

  // Granular, ultra-fast (<15ms) domain refreshers so buttons never trigger 7-way full-page lag!
  const refreshPulseOnly = useCallback(async () => {
    const p = await apiFetch<PulseSummary>(
      `/api/v1/pulse${buildScopeQuery({ path_filter: pathFilter, window_hours: String(windowHours) })}`
    );
    setPulse(p);
  }, [buildScopeQuery, pathFilter, windowHours]);

  const refreshInventoryOnly = useCallback(
    async (force = false) => {
      if (force) setBgActivity("正在向 Azure ARM 强制拉取最新拓扑与配额...");
      try {
        const [inv, p] = await Promise.all([
          apiFetch<typeof inventory>(`/api/v1/foundry/inventory${buildScopeQuery(force ? { refresh: "true" } : {})}`),
          apiFetch<PulseSummary>(
            `/api/v1/pulse${buildScopeQuery({ path_filter: pathFilter, window_hours: String(windowHours) })}`
          ),
        ]);
        setInventory(inv);
        setPulse(p);
      } finally {
        if (force) setBgActivity(null);
      }
    },
    [buildScopeQuery, pathFilter, windowHours]
  );

  const refreshPrincipalsOnly = useCallback(async () => {
    const pr = await apiFetch<{ items: Principal[] }>("/api/v1/principals");
    setPrincipals(pr.items);
  }, []);

  const refreshLedgerAndAlerts = useCallback(async () => {
    const [lg, pr, al, p] = await Promise.all([
      apiFetch<typeof ledger>("/api/v1/ledger?limit=60"),
      apiFetch<{ items: Principal[] }>("/api/v1/principals"),
      apiFetch<typeof alertsData>("/api/v1/alerts"),
      apiFetch<PulseSummary>(
        `/api/v1/pulse${buildScopeQuery({ path_filter: pathFilter, window_hours: String(windowHours) })}`
      ),
    ]);
    setLedger(lg);
    setPrincipals(pr.items);
    setAlertsData(al);
    setPulse(p);
  }, [buildScopeQuery, pathFilter, windowHours]);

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

  const refreshAll = useCallback(async () => {
    try {
      setError(null);
      const [p, inv, pr, lg, gw, cf, al] = await Promise.all([
        apiFetch<PulseSummary>(
          `/api/v1/pulse${buildScopeQuery({ path_filter: pathFilter, window_hours: String(windowHours) })}`
        ),
        apiFetch<typeof inventory>(`/api/v1/foundry/inventory${buildScopeQuery()}`),
        apiFetch<{ items: Principal[] }>("/api/v1/principals"),
        apiFetch<typeof ledger>("/api/v1/ledger?limit=60"),
        apiFetch<{ items: never[] }>("/api/v1/gateways"),
        apiFetch<Record<string, unknown>>("/api/v1/codex/fleet"),
        apiFetch<typeof alertsData>("/api/v1/alerts"),
      ]);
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
  }, [buildScopeQuery, pathFilter, windowHours]);

  useEffect(() => {
    void refreshAll();
  }, [refreshAll]);

  const availableModels = Array.from(
    new Set([
      "gpt-6.2-sol",
      "gpt-6.2-astra",
      "gpt-5.4",
      "gpt-4.1-mini",
      "claude-sonnet-4.5",
      "DeepSeek-V4-Pro",
      "gpt-realtime-2.1",
      ...(pulse?.watermarks.map((w) => w.deployment_name) || []),
    ])
  );

  return (
    <div className="min-h-screen flex flex-col">
      {/* Apple Frosted Glass Header + Centered Omni-Command Voice Capsule */}
      <header className="sticky top-0 z-40 apple-glass border-b border-black/[0.06]">
        <div className="mx-auto flex max-w-[1440px] items-center justify-between gap-4 px-5 py-3">
          <div className="flex items-center gap-2.5 shrink-0">
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-[#1D1D1F] text-white shadow-xs">
              <Shield className="h-4 w-4" />
            </div>
            <div>
              <div className="text-[14px] font-semibold tracking-tight text-[#1D1D1F]">Foundry Guard</div>
              <div className="text-[10px] text-[#86868B]">Azure Foundry Security & AI Ops</div>
            </div>
          </div>

          <OmniVoiceCapsule onNavigateTab={setActiveTab} onRefreshAll={refreshAll} />

          <div className="hidden items-center gap-2 lg:flex shrink-0">
            {bgActivity && (
              <span className="inline-flex items-center gap-1.5 rounded-full bg-[#0071E3]/10 px-3 py-1 text-[11px] font-medium text-[#0071E3]">
                <Loader2 className="h-3 w-3 animate-spin" /> {bgActivity}
              </span>
            )}

            {/* Global Multi-Account & Multi-Subscription Context Filter */}
            {inventory?.accounts && inventory.accounts.length > 0 && (
              <select
                value={scopeKey}
                onChange={(e) => setScopeKey(e.target.value)}
                title="按 Azure 账号或订阅全局筛选成本与资产"
                className="max-w-44 rounded-full border border-black/10 bg-[#F5F5F7] px-3 py-1 text-[11px] font-medium text-[#1D1D1F]"
              >
                <option value="all">全局汇总 (全部账号/订阅)</option>
                {inventory.accounts.map((ac) => (
                  <optgroup key={ac.id} label={`账号: ${ac.alias}`}>
                    <option value={`acct:${ac.id}`}>仅账号: {ac.alias}</option>
                    {ac.discovered_subscriptions.slice(0, 12).map((s) => (
                      <option key={s.subscription_id} value={`sub:${s.subscription_id}`}>
                        └ 订阅: {s.subscription_name}
                      </option>
                    ))}
                  </optgroup>
                ))}
              </select>
            )}

            <button
              type="button"
              onClick={() => setActiveTab("settings")}
              className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[11px] font-medium font-mono-tabular transition ${
                inventory?.workspace_mode === "demo_sandbox"
                  ? "bg-amber-500/15 text-amber-800 hover:bg-amber-500/25"
                  : "bg-emerald-500/10 text-emerald-700 hover:bg-emerald-500/20"
              }`}
              title="点击切换真实 Azure 环境 / 演示沙箱，或配置订阅范围"
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  inventory?.workspace_mode === "demo_sandbox" ? "bg-amber-500" : "bg-emerald-500"
                }`}
              />
              {inventory?.workspace_mode === "demo_sandbox"
                ? "Demo Sandbox"
                : inventory?.environment.active_mode === "azure_cli_hybrid_live"
                ? "Azure CLI Live"
                : "Azure Live"}
            </button>
            <button
              type="button"
              onClick={() => void refreshInventoryOnly(true)}
              className="rounded-full p-2 text-[#515154] hover:bg-black/5"
              title="强制跳过 5m 缓存并从 Azure 云端同步"
            >
              <RefreshCw className={`h-4 w-4 ${bgActivity ? "animate-spin text-[#0071E3]" : ""}`} />
            </button>
          </div>
        </div>
      </header>

      {/* Main Layout: Minimalist Left Sidebar + Fluid Content Canvas */}
      <div className="mx-auto flex w-full max-w-[1440px] flex-1 flex-col gap-6 px-5 py-6 lg:flex-row">
        <aside className="w-full shrink-0 lg:w-56">
          <nav className="flex gap-2 overflow-x-auto lg:flex-col lg:space-y-4">
            {NAV_SECTIONS.map((sec) => (
              <div key={sec.group} className="flex gap-1.5 lg:flex-col">
                <div className="hidden px-3 text-[10px] font-semibold uppercase tracking-wider text-[#86868B] lg:block mb-0.5">
                  {sec.group}
                </div>
                {sec.items.map((item) => {
                  const Icon = item.icon;
                  const selected = activeTab === item.id;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => setActiveTab(item.id)}
                      className={`flex items-center gap-3 rounded-2xl px-3.5 py-2 text-left transition shrink-0 ${
                        selected
                          ? "bg-white text-[#1D1D1F] shadow-xs border border-black/[0.06]"
                          : "text-[#515154] hover:bg-white/60"
                      }`}
                    >
                      <Icon className={`h-4 w-4 shrink-0 ${selected ? "text-[#0071E3]" : "text-[#86868B]"}`} />
                      <div>
                        <div className="text-[13px] font-medium leading-tight">{item.label}</div>
                        <div className="text-[10px] text-[#86868B]">{item.sub}</div>
                      </div>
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
            <div className="apple-card p-12 text-center text-[13px] text-[#86868B]">
              正在同步 Azure Foundry 多区域资产与实时遥测流...
            </div>
          ) : (
            <>
              {activeTab === "pulse" && (
                <PulseView
                  pulse={pulse}
                  pathFilter={pathFilter}
                  windowHours={windowHours}
                  onChangePathFilter={setPathFilter}
                  onChangeWindowHours={setWindowHours}
                  onRefreshPulse={refreshPulseOnly}
                  onForceCloudSync={() => refreshInventoryOnly(true)}
                  onNavigateTab={setActiveTab}
                />
              )}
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
              {activeTab === "benchmark" && <BenchmarkArenaView availableModels={availableModels} />}
              {activeTab === "local" && <LocalRadarAndVaultView />}
              {activeTab === "gateways" && (
                <GatewaysBootstrapView gateways={gateways} onRefreshGateways={refreshGatewaysOnly} />
              )}
              {activeTab === "access" && (
                <AccessAndKeysView
                  resources={inventory.resources}
                  principals={principals}
                  rotations={inventory.recent_rotations}
                  availableModels={availableModels}
                  onRefreshInventory={() => refreshInventoryOnly(false)}
                  onRefreshPrincipals={refreshPrincipalsOnly}
                />
              )}
              {activeTab === "ledger" && (
                <LiveLedgerView
                  entries={ledger.items}
                  directBuckets={ledger.direct_buckets || []}
                  pricing={ledger.pricing}
                  principals={principals}
                  onRefreshLedger={refreshLedgerAndAlerts}
                />
              )}
              {activeTab === "guardrails" && (
                <FleetAndGuardrailsView
                  codexFleet={codexFleet}
                  alertsData={alertsData}
                  availableModels={availableModels}
                  onRefresh={refreshCodexAndAlertsOnly}
                />
              )}
              {activeTab === "architecture" && <ArchitectureAndConsentView />}
              {activeTab === "settings" && (
                <SettingsAndOnboardingView
                  resources={inventory.resources}
                  projects={inventory.projects || []}
                  deployments={pulse.watermarks}
                  onRefreshAll={refreshAll}
                />
              )}
            </>
          )}
        </main>
      </div>
    </div>
  );
};
export default App;
